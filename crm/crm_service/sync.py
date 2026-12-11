import hashlib
import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlencode

from sqlalchemy import or_, select, text, true, update
from sqlalchemy.orm import Session, sessionmaker

from crm_service.budget import BudgetExhausted, ReadBudget
from crm_service.checkout_facts import contextual_checkout_facts
from crm_service.classification import CLASSIFICATION_VERSION, EPOCH, classify, timestamp
from crm_service.delivery import project_message, visible_message_clause
from crm_service.local_targets import require_disposable_source
from crm_service.models import (
    Agent,
    CRMConversation,
    NotificationEvent,
    SourceConversation,
    SourceMessage,
    SyncCursor,
    SyncStatus,
    now,
)
from crm_service.routing import QUEUE_ROUTING_VERSION, project_queue
from crm_service.notifications import NOTICE_MAX_AGE, notice_snapshot
from crm_service.payment_reviews import DECISIONS, REVIEW_SOURCES, receipt_metadata_candidate
from crm_service.order_tasks import ORDER_TASK_KIND, project_order_task
from crm_service.settings import Business, Settings
from crm_service.source import SourceFailure

logger = logging.getLogger(__name__)
_NOTICE_HISTORY_LIMIT = 128


def project_notification_events(source, previous, result, messages, transition, moment, *, emit):
    """Snapshot each relevant event for the current observed human attention cycle."""
    state = source.state
    crm = state.get("human_support_provider") == "crm"
    on_hold = (state.get("is_paused") is True and bool(result.get("in_human_inbox"))
               and (not crm or state.get("crm_control_phase") in {"waiting", "pausing", "human"}))
    previous_hold = previous.get("notification_on_hold", previous.get("in_human_inbox", False))
    previous_source_id = previous.get("last_message_id") or 0
    previous_handoff = previous.get("notification_handoff_id", previous_source_id)
    previous_incoming = previous.get("notification_incoming_id", previous_source_id)
    cutoff = moment - NOTICE_MAX_AGE
    incoming = sorted((row for row in messages if row["role"] == "user"), key=lambda row: row["id"])
    handoffs = [row for row in messages if row["role"] == "system"
                and row["metadata"].get("source") == "crm_handoff"
                and row["metadata"].get("business_id") == source.business_id]
    marker = max(handoffs, key=lambda row: row["id"], default=None)
    newest_handoff = marker["id"] if marker else 0
    release_id = max((row["id"] for row in messages if row["id"] > previous_source_id and row["role"] == "system"
                      and row["metadata"].get("source") == "crm_close"), default=0)
    if release_id and release_id > newest_handoff:
        on_hold = False
    new_handoff = bool(on_hold and marker and newest_handoff > previous_handoff
                       and cutoff <= timestamp(marker["created_at"]))
    entering = on_hold and (not previous_hold or new_handoff)
    queue_changed = source.business_id == "memos" and previous.get("attention_queue") != result.get("attention_queue")

    result["notification_on_hold"] = on_hold
    result["notification_handoff_id"] = max(previous_handoff, newest_handoff)
    result["notification_incoming_id"] = max(previous_incoming, incoming[-1]["id"] if incoming else 0)
    if previous.get("notification"):
        result["notification"] = previous["notification"]
    reviewed = {str(evidence.get("source_message_id")) for row in messages if row["role"] == "system"
                and row["metadata"].get("source") in REVIEW_SOURCES
                and isinstance(evidence := row["metadata"].get("payment_review"), dict)
                and evidence.get("status") in DECISIONS}
    open_revisions = {task["revision"] for task in result.get("order_tasks", []) if task["status"] == "pending"}
    snapshots = {key: snapshot for key, snapshot in (previous.get("notification_events") or {}).items()
                 if cutoff <= timestamp(snapshot.get("created_at")) and not queue_changed and (
                     str(snapshot.get("message_id")) not in reviewed if snapshot.get("kind") == "payment_review"
                     else snapshot.get("checkout_revision") in open_revisions if snapshot.get("kind") == ORDER_TASK_KIND
                     else on_hold and not entering)}

    pending = []
    if emit and on_hold:
        floor = previous_incoming
        if entering:
            # The inbound that caused the handoff is already represented by its
            # handoff notice. Later turns in this batch retain their own events.
            if new_handoff:
                preview = [row for row in incoming if row["id"] < newest_handoff][-1:]
                floor = max(floor, newest_handoff)
            else:
                preview = incoming[-1:]
                if preview:
                    floor = max(floor, preview[0]["id"])
            pending.append(("handoff", preview))
        pending.extend(("message", [row]) for row in incoming if row["id"] > floor
                       and cutoff <= timestamp(row["created_at"]))

    emitted: list[tuple[int, datetime]] = []
    if emit:
        payments = [row for row in incoming if row["id"] > previous_incoming
                    and cutoff <= timestamp(row["created_at"]) and str(row["id"]) not in reviewed
                    and receipt_metadata_candidate(row["metadata"], source.business_id, source.phone_number)]
        payment_ids = {row["id"] for row in payments}
        pending = [(kind, preview) for kind, preview in pending if kind != "message" or preview[0]["id"] not in payment_ids]
        pending.extend(("payment_review", [row]) for row in payments)

    for kind, preview in pending:
        transition += 1
        event_time = moment + timedelta(microseconds=len(emitted))
        snapshot = {**notice_snapshot(source, preview, kind), "created_at": event_time.isoformat()}
        snapshots[str(transition)] = snapshot
        result["notification"] = snapshot
        emitted.append((transition, event_time))
    previous_revisions = {task["revision"] for task in previous.get("order_tasks", [])}
    if emit:
        for revision in sorted(open_revisions - previous_revisions):
            transition += 1
            event_time = moment + timedelta(microseconds=len(emitted))
            snapshots[str(transition)] = {"kind": ORDER_TASK_KIND, "checkout_revision": revision,
                                          "reason": "Orden por registrar", "preview": "El pedido está listo para que el equipo lo registre.",
                                          "created_at": event_time.isoformat()}
            result["notification"] = snapshots[str(transition)]
            emitted.append((transition, event_time))
    if len(snapshots) > _NOTICE_HISTORY_LIMIT:
        # Keep the genuine handoff even when a busy conversation fills its map.
        newest = sorted(snapshots, key=lambda key: (snapshots[key].get("kind") == "handoff", int(key)), reverse=True)
        snapshots = {key: snapshots[key] for key in newest[:_NOTICE_HISTORY_LIMIT]}
    result["notification_events"] = snapshots
    return emitted


class Reader(Protocol):
    warnings: set[str]

    def page(self, table: str, *, after: str | int | None, limit: int) -> list[dict[str, Any]]: ...
    def close(self) -> None: ...


def lock_id(business_id: str) -> int:
    return int.from_bytes(hashlib.sha256(f"crm-sync:{business_id}".encode()).digest()[:8], "big", signed=True)


class Synchronizer:
    def __init__(
        self,
        settings: Settings,
        sessions: sessionmaker[Session],
        factory: Callable[[Business], Reader] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.settings, self.sessions, self.factory = settings, sessions, factory
        self.clock = clock

    def run(self, business_id: str | None = None, *, force: bool = False) -> dict[str, str]:
        if business_id is not None and business_id not in self.settings.businesses:
            raise ValueError("Unknown business")
        results = {}
        for business in self.settings.businesses.values():
            if business_id is not None and business.id != business_id:
                continue
            with self.sessions() as session:
                prior = session.get(SyncStatus, business.id)
                if prior and prior.next_retry_at and timestamp(prior.next_retry_at) > now() and not force:
                    results[business.id] = "backoff"
                    continue
            budget = ReadBudget(self.settings, self.clock)
            live_committed = False
            try:
                if prior and prior.baseline_complete and self.settings.source_mode == "bot_api":
                    try:
                        live = self.live_business(business, budget)
                        live_committed = live == "ok"
                    except SourceFailure as error:
                        if str(error) != "bot_source_phone_filter_unavailable":
                            raise
                        live = "ok"  # Compatible periodic reconciliation for older exporters.
                    if live != "ok":
                        results[business.id] = live
                        continue
                    # Mutable tables still get a resumable full reconciliation,
                    # but never in front of the committed incremental live pass.
                    with self.sessions() as session:
                        sweep = session.get(SyncCursor, (business.id, "mutable_refresh"))
                        due = not sweep or timestamp(sweep.value.get("next_at")) <= now()
                    if not due:
                        results[business.id] = live
                        continue
                    try:
                        budget.check()
                    except BudgetExhausted:
                        results[business.id] = "partial"
                        continue
                results[business.id] = self.business(business, budget)
                if results[business.id] == "ok":
                    with self.sessions.begin() as session:
                        sweep = self.cursor(session, business.id, "mutable_refresh")
                        sweep.value = {"next_at": (now() + timedelta(seconds=60)).isoformat()}
            except Exception as error:
                safe = str(error) if isinstance(error, SourceFailure) else type(error).__name__
                # Never log exception bodies, URLs, phone numbers, message text or credentials.
                logger.warning("sync_failed business=%s code=%s", business.id, safe)
                with self.sessions.begin() as session:
                    status = session.get(SyncStatus, business.id)
                    if status is None:
                        status = SyncStatus(business_id=business.id)
                        session.add(status)
                    status.last_attempt, status.last_error = now(), safe
                    status.failures = (status.failures or 0) + 1
                    delay = min(
                        self.settings.backoff_max_seconds,
                        self.settings.backoff_base_seconds * 2 ** min(status.failures - 1, 12),
                    )
                    if live_committed:
                        # Historical reconciliation failed after current messages
                        # were committed. Back off that sweep, not live traffic.
                        sweep = self.cursor(session, business.id, "mutable_refresh")
                        sweep.value = {"next_at": (now() + timedelta(seconds=delay)).isoformat()}
                        status.next_retry_at = None
                        status.run_state = "partial"
                    else:
                        status.next_retry_at = now() + timedelta(seconds=delay)
                        status.run_state = "failed"
                    status.metrics = budget.metrics()
                results[business.id] = "partial" if live_committed else "failed"
        return results

    def reader(self, business: Business, budget: ReadBudget) -> Reader:
        if self.factory:
            return self.factory(business)
        if self.settings.source_mode == "disabled":
            raise SourceFailure("source_access_disabled")
        if self.settings.source_mode == "bot_api":
            from crm_service.bot_source import BotSourceAdapter

            return BotSourceAdapter(business, budget=budget, test_mode=self.settings.bot_test_mode)
        require_disposable_source(business.readonly_database_url)
        from crm_service.source_postgres import PostgresSourceAdapter

        return PostgresSourceAdapter(business, budget=budget)

    def live_business(self, business: Business, budget: ReadBudget) -> str:
        """Commit new messages + their own fresh contact/state before broad scans."""
        adapter = self.reader(business, budget)
        try:
            with self.sessions.begin() as session:
                self.local_timeout(session, budget)
                if not session.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock_id(business.id)}
                ):
                    return "already_running"
                status = session.get(SyncStatus, business.id)
                if status is None or not status.baseline_complete:
                    return "partial"
                try:
                    live = self.cursor(session, business.id, "live_cycle")
                    if not live.value.get("phase"):
                        self.messages(session, business, adapter, budget)
                        live.value = {"phase": 1}
                    refresh = self.cursor(session, business.id, "provisional_attention_refresh")
                    if refresh.value.get("classification_version") != CLASSIFICATION_VERSION:
                        self.queue_provisional_attention(session, business.id)
                        refresh.value = {"classification_version": CLASSIFICATION_VERSION}
                        refresh.updated_at = now()
                    pending = session.scalars(
                        select(SourceConversation)
                        .where(
                            SourceConversation.business_id == business.id,
                            SourceConversation.dirty.is_(True),
                        )
                        .order_by(SourceConversation.phone_number)
                        .limit(self.settings.sync_max_projections)
                    ).all()
                    for source in pending:
                        start = (
                            int(live.value.get("table", 0))
                            if live.value.get("phone") == source.phone_number
                            else 0
                        )
                        tables = ("customers", "handoff_deliveries", "conversation_states")
                        for index in range(start, len(tables)):
                            table = tables[index]
                            budget.before_page()
                            read = getattr(adapter, "conversation", None)
                            if not callable(read):
                                raise SourceFailure("bot_source_phone_filter_unavailable")
                            if self.factory:
                                with budget.request():
                                    rows = read(table, source.phone_number)
                                    budget.record_rows(len(rows))
                            else:
                                rows = read(table, source.phone_number)
                            for item in rows:
                                if item.get("phone_number") != source.phone_number:
                                    raise SourceFailure("source_conversation_mismatch")
                                if table == "customers":
                                    source.customer, source.name = item, str(item.get("name") or "")
                                elif table == "conversation_states":
                                    source.state = item
                                else:
                                    if item.get("business_id") != business.id:
                                        raise SourceFailure("source_business_mismatch")
                                    source.handoff = item
                            live.value = {"phase": 1, "phone": source.phone_number, "table": index + 1}
                        self.project(
                            session, business, sorted(adapter.warnings), True, budget, [source.phone_number]
                        )
                        live.value = {"phase": 1}
                    live.value = {"phase": 0}
                    status.run_state = "ok"
                except BudgetExhausted:
                    status.run_state = "partial"
                status.last_attempt = now()
                if status.run_state == "ok":
                    status.last_success = now()
                status.last_error, status.failures, status.next_retry_at = None, 0, None
                status.metrics, status.warnings = budget.metrics(), sorted(adapter.warnings)
            return status.run_state
        finally:
            adapter.close()

    def business(self, business: Business, budget: ReadBudget | None = None) -> str:
        budget = budget or ReadBudget(self.settings, self.clock)
        adapter = None
        try:
            with self.sessions.begin() as session:
                locked = session.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock_id(business.id)}
                )
                if not locked:
                    return "already_running"
                self.local_timeout(session, budget)
                status = session.get(SyncStatus, business.id)
                if status is None:
                    status = SyncStatus(business_id=business.id, baseline_complete=False)
                    session.add(status)
                cycle = self.cursor(session, business.id, "cycle")
                phase = int(cycle.value.get("phase", 0))
                try:
                    adapter = self.reader(business, budget)
                    stages = ("customers", "conversation_states", "handoff_deliveries", "message_logs")
                    while phase < 4:
                        self.local_timeout(session, budget)
                        if phase < 3:
                            self.sweep(session, business, adapter, stages[phase], budget)
                        else:
                            self.messages(session, business, adapter, budget)
                        phase += 1
                        cycle.value = {"phase": phase}
                    if phase == 4:
                        if status.baseline_complete:
                            self.reconcile_messages(session, business, adapter, budget)
                        phase = 5
                        cycle.value = {"phase": phase}
                    self.project(
                        session, business, sorted(adapter.warnings), status.baseline_complete, budget
                    )
                    budget.check()
                    status.baseline_complete = True
                    cycle.value = {"phase": 0}
                    status.run_state = "ok"
                except BudgetExhausted:
                    status.run_state = "partial"
                status.last_attempt = now()
                if status.run_state == "ok":
                    status.last_success = now()
                status.last_error = None
                status.failures, status.next_retry_at = 0, None
                status.metrics = budget.metrics()
                status.warnings = sorted(adapter.warnings) if adapter else []
            return status.run_state
        finally:
            if adapter:
                adapter.close()

    def cursor(self, session: Session, business: str, resource: str) -> SyncCursor:
        row = session.get(SyncCursor, (business, resource))
        if row is None:
            row = SyncCursor(business_id=business, resource=resource, value={})
            session.add(row)
            session.flush()
        return row

    def queue_provisional_attention(self, session: Session, business: str) -> None:
        # Refresh old inbox entries that contradict an untouched AI control state.
        # The live sync rereads the contact before classifying it again.
        source = SourceConversation
        conversation = CRMConversation
        session.execute(
            update(source)
            .where(
                source.business_id == business,
                conversation.business_id == source.business_id,
                conversation.phone_number == source.phone_number,
                conversation.classification["classification_version"].as_integer() == 3,
                conversation.bucket == "awaiting_human",
                conversation.assigned_to.is_(None),
                conversation.classification["priority_reason"].as_string() == "no_human_attention_required",
                source.state["human_support_provider"].as_string() == "crm",
                source.state["crm_control_phase"].as_string() == "ai",
                source.state["is_paused"].as_boolean().is_(False),
                source.state["crm_control_version"].as_string() == "0",
            )
            .values(dirty=True)
        )

    def local_timeout(self, session: Session, budget: ReadBudget) -> None:
        milliseconds = max(1, int(budget.timeout_seconds() * 1000))
        session.execute(
            text(
                "SELECT set_config('statement_timeout', :ms, true), "
                "set_config('lock_timeout', :lock_ms, true)"
            ),
            {"ms": str(milliseconds), "lock_ms": str(min(milliseconds, 1000))},
        )

    def conversation(self, session: Session, business: str, phone: Any) -> SourceConversation:
        if not isinstance(phone, str) or not phone or len(phone) > 200:
            raise SourceFailure("invalid_source_identity")
        row = session.get(SourceConversation, (business, phone))
        if row is None:
            row = SourceConversation(business_id=business, phone_number=phone)
            session.add(row)
            session.flush()
        return row

    def page(
        self, adapter: Reader, table: str, after: str | int | None, budget: ReadBudget
    ) -> list[dict[str, Any]]:
        budget.before_page()
        if self.factory:
            with budget.request():
                rows = adapter.page(table, after=after, limit=self.settings.page_size)
                budget.record_rows(len(rows))
            return rows
        return adapter.page(table, after=after, limit=self.settings.page_size)

    def sweep(
        self, session: Session, business: Business, adapter: Reader, table: str, budget: ReadBudget
    ) -> None:
        cursor = self.cursor(session, business.id, table)
        after = cursor.value.get("after") if not cursor.value.get("complete") else None
        # Mutable tables have no trustworthy update cursor in older deployments.
        # Reconcile these by keyset each poll; never rely on last_interaction for updates.
        while True:
            self.local_timeout(session, budget)
            rows = self.page(adapter, table, after, budget)
            if not rows:
                cursor.value = {"complete": True, "after": after}
                cursor.updated_at = now()
                return
            budget.check()
            phones = [
                phone for item in rows
                if isinstance((phone := item.get("phone_number")), str) and 0 < len(phone) <= 200
            ]
            existing = {row.phone_number: row for row in session.scalars(
                select(SourceConversation).where(
                    SourceConversation.business_id == business.id,
                    SourceConversation.phone_number.in_(phones),
                )
            )}
            page_start = after
            try:
                for item in rows:
                    budget.check()
                    if table == "handoff_deliveries" and item.get("business_id") != business.id:
                        raise SourceFailure("source_business_mismatch")
                    phone = item.get("phone_number")
                    if after is not None and (not isinstance(phone, str) or phone <= after):
                        raise SourceFailure("source_non_monotonic_page")
                    conv = existing.get(phone) if isinstance(phone, str) else None
                    if conv is None:
                        conv = self.conversation(session, business.id, phone)
                    if table == "customers":
                        if conv.customer != item:
                            conv.customer, conv.name, conv.dirty = item, str(item.get("name") or ""), True
                    elif table == "conversation_states":
                        if conv.state != item:
                            conv.state, conv.dirty = item, True
                    elif conv.handoff != item:
                        conv.handoff, conv.dirty = item, True
                    after = phone
            finally:
                # An exhausted budget commits the already processed part of the
                # page. Saving inside the loop flushes once per contact lookup.
                if after != page_start:
                    cursor.value, cursor.updated_at = {"after": after, "complete": False}, now()

    def upsert_message(self, session: Session, business: str, item: dict[str, Any]) -> None:
        conversation = self.conversation(session, business, item.get("phone_number"))
        metadata = item.get("metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}
        if metadata.get("business_id") and metadata["business_id"] != business:
            raise SourceFailure("message_business_mismatch")
        key = item.get("event_key") or None
        row = session.get(SourceMessage, (business, int(item["id"])))
        if row is None and key:
            row = session.scalar(
                select(SourceMessage).where(
                    SourceMessage.business_id == business, SourceMessage.event_key == key
                )
            )
        if row is not None and row.phone_number != item["phone_number"]:
            raise SourceFailure("source_message_identity_changed")
        if row is None:
            row = SourceMessage(business_id=business, source_id=int(item["id"]))
            session.add(row)
        changed = (
            row.content != str(item.get("content") or "")
            or row.role != str(item["role"])
            or row.message_metadata != metadata
            or timestamp(row.created_at) != timestamp(item.get("created_at"))
            or row.event_key != key
        )
        if changed:
            conversation.dirty = True
        row.phone_number, row.role = item["phone_number"], str(item["role"])
        row.content = str(item.get("content") or "")
        row.created_at = timestamp(item.get("created_at"))
        if row.created_at == EPOCH:
            raise SourceFailure("invalid_message_timestamp")
        row.message_metadata, row.event_key = metadata, key
        session.flush()
        project_message(session, row)
        source = metadata.get("source")
        if source in {"promotion_permission", "human"} or (
            row.role == "model" and source == "follow_up" and metadata.get("follow_up_action") == "promotion_question"
        ):
            from crm_service.promotion_permissions import QUESTION, project_permission_message
            if source == "promotion_permission" or row.content == QUESTION:
                project_permission_message(session, row)

    def messages(self, session: Session, business: Business, adapter: Reader, budget: ReadBudget) -> None:
        cursor = self.cursor(session, business.id, "message_logs")
        after = int(cursor.value.get("id", 0))
        while True:
            self.local_timeout(session, budget)
            rows = self.page(adapter, "message_logs", after, budget)
            if not rows:
                cursor.value, cursor.updated_at = {"id": after}, now()
                return
            prefetched = self.prefetch_page(session, business.id, rows)
            for item in rows:
                budget.check()
                if int(item["id"]) <= after:
                    raise SourceFailure("source_non_monotonic_messages")
                self.upsert_message(session, business.id, item)
                after = int(item["id"])
                cursor.value, cursor.updated_at = {"id": after}, now()
            del prefetched
            cursor.value, cursor.updated_at = {"id": after}, now()

    def prefetch_page(
        self, session: Session, business: str, rows: list[dict[str, Any]]
    ) -> list[Any]:
        if not rows:
            return []
        # Keep strong references for SQLAlchemy's identity map until the page
        # finishes. Existing upsert/receipt validation is unchanged; historical
        # rows no longer need two individual SELECTs each over the network.
        return [
            *session.scalars(select(SourceMessage).where(
                SourceMessage.business_id == business,
                SourceMessage.source_id.in_([int(item["id"]) for item in rows]),
            )),
            *session.scalars(select(SourceConversation).where(
                SourceConversation.business_id == business,
                SourceConversation.phone_number.in_([item["phone_number"] for item in rows]),
            )),
        ]

    def reconcile_messages(
        self, session: Session, business: Business, adapter: Reader, budget: ReadBudget
    ) -> None:
        # Bounded rolling sweep picks up edits (e.g. transcriptions) to old IDs.
        cursor = self.cursor(session, business.id, "message_reconciliation")
        if cursor.value.get("next_at") and timestamp(cursor.value["next_at"]) > now():
            return
        after = int(cursor.value.get("id", 0))
        rows = self.page(adapter, "message_logs", after, budget)
        prefetched = self.prefetch_page(session, business.id, rows)
        previous = after
        for item in rows:
            budget.check()
            current = int(item["id"])
            if current <= previous:
                raise SourceFailure("source_non_monotonic_reconciliation")
            self.upsert_message(session, business.id, item)
            previous = current
            cursor.value, cursor.updated_at = {"id": previous}, now()
        del prefetched
        cursor.value = {
            "id": previous if rows else 0,
            "next_at": (now() + timedelta(seconds=self.settings.reconcile_interval)).isoformat(),
        }
        cursor.updated_at = now()

    def project(
        self,
        session: Session,
        business: Business,
        warnings: list[str],
        baseline: bool,
        budget: ReadBudget,
        phones: list[str] | None = None,
    ) -> None:
        count = 0
        version = CRMConversation.classification["classification_version"].as_integer()
        for source in session.scalars(
            select(SourceConversation)
            .outerjoin(
                CRMConversation,
                (CRMConversation.business_id == SourceConversation.business_id)
                & (CRMConversation.phone_number == SourceConversation.phone_number),
            )
            .where(
                SourceConversation.business_id == business.id,
                SourceConversation.phone_number.in_(phones) if phones is not None else true(),
                or_(
                    SourceConversation.dirty.is_(True),
                    version.is_(None),
                    version.not_in((3, CLASSIFICATION_VERSION)),
                    (SourceConversation.business_id == "memos") & CRMConversation.classification["queue_routing_version"].as_integer().is_distinct_from(QUEUE_ROUTING_VERSION),
                ),
            )
            .order_by(SourceConversation.dirty.desc(), SourceConversation.phone_number)
            .limit(self.settings.sync_max_projections + 1)
        ):
            budget.check()
            self.local_timeout(session, budget)
            if count >= self.settings.sync_max_projections:
                raise BudgetExhausted("projection_budget")
            rows = session.scalars(
                select(SourceMessage)
                .where(
                    SourceMessage.business_id == business.id,
                    SourceMessage.phone_number == source.phone_number,
                    visible_message_clause(),
                )
                .limit(self.settings.sync_max_history_messages + 1)
            ).all()
            if len(rows) > self.settings.sync_max_history_messages:
                raise SourceFailure("conversation_history_limit_requires_review")
            messages = [
                {
                    "id": m.source_id,
                    "role": m.role,
                    "content": m.content,
                    "created_at": m.created_at,
                    "metadata": {
                        **m.message_metadata,
                        **({"delivery_status": m.delivery_status} if m.delivery_status else {}),
                    },
                }
                for m in rows
            ]
            # Reload under the per-conversation row lock: a confirmed control
            # command may have updated assignment/release markers since this
            # sync started. Never overwrite those with an older identity-map copy.
            row = session.get(CRMConversation, (business.id, source.phone_number),
                              with_for_update=True, populate_existing=True)
            result = classify(source.state, messages, source.handoff, now(), warnings,
                              previous=row.classification if row else None)
            previous_facts = row.classification.get("checkout_customer_facts", {}) if row else {}
            reset_id = max((m["id"] for m in messages if m["role"] == "system"
                            and m["metadata"].get("source") == "crm_reset"), default=0)
            facts = {name: fact for name, fact in previous_facts.items() if (fact.get("message_id") or 0) > reset_id}
            for name, fact in contextual_checkout_facts(messages).items():
                if (fact.get("message_id") or 0) >= (facts.get(name, {}).get("message_id") or 0):
                    facts[name] = fact
            if facts:
                result["checkout_customer_facts"] = facts
            if business.id in self.settings.customer_insights_businesses:
                from crm_service.customer_analysis import queue_human_analysis
                previous_id = (row.classification.get("live_analysis_message_id", 0) if row else 0) or 0
                moment = now()
                contact_details = {fact["message_id"] for name, fact in facts.items() if name != "Pago"}
                latest_id = max((int(message["id"]) for message in messages
                                 if message["created_at"] >= moment - timedelta(minutes=10) and message["id"] not in contact_details
                                 and (message["role"] == "user" or (
                                     message["role"] == "asesor" and
                                     message["metadata"].get("delivery_status") in {"accepted", "sent", "delivered", "read"}
                                 ))), default=0)
                if (row and baseline and latest_id > previous_id and result.get("in_human_inbox")
                        and source.state.get("crm_control_phase") == "human"
                        and source.state.get("crm_control_owner")
                        and source.state.get("is_paused") is True):
                    queue_human_analysis(session, business.id, source.phone_number, latest_id, moment)
                    previous_id = latest_id
                result["live_analysis_message_id"] = previous_id
            prior_human = bool(row and row.bucket in {"awaiting_human", "human_active"} and row.classification.get("in_human_inbox") is not False)
            entering = result["bucket"] == "awaiting_human" and result.get("in_human_inbox", True) and not prior_human
            if business.id == "memos":
                routing = project_queue(source.state, row.classification if row else {}, entering)
                queue = routing["attention_queue"]
                result.update(routing)
                if row and row.classification.get("attention_queue") != queue:
                    row.version += 1
                    row.assigned_to = None
                if row and entering:
                    row.assigned_to = None
                if row and not row.assigned_to:
                    for agent in session.scalars(select(Agent).order_by(Agent.profile)):
                        routing = agent.preferences.get("_crm_operator", {})
                        if business.id in agent.allowed_businesses and routing.get("role") == "operator" and routing.get("queue") == queue:
                            row.assigned_to = agent.profile
                            break
            source.warnings = result["data_quality_warnings"]
            source.dirty = False
            count += 1
            previous = row.classification if row else {}
            checkout_state = {**source.state, "customer_data": {
                **{key: fact.get("value") for key, fact in facts.items()},
                **(source.state.get("customer_data") or {}),
            }}
            checkout_state["customer_data"].setdefault("Teléfono", source.phone_number)
            tasks, _ = project_order_task(checkout_state, messages, previous)
            result["order_tasks"] = tasks
            result["operational_order_pending"] = any(task["status"] == "pending" for task in tasks)
            if row is None:
                row = CRMConversation(
                    business_id=business.id, phone_number=source.phone_number, transition=0, version=1
                )
                session.add(row)
            notices = project_notification_events(
                source, previous, result, messages, row.transition, now(),
                emit=baseline and self.settings.notifications_enabled,
            )
            if notices:
                row.transition = notices[-1][0]
            row.bucket, row.classification, row.sort_key = result["bucket"], result, result["sort_key"]
            session.flush()
            if notices:
                link = "/chats?" + urlencode({"chat": f"{business.id}:{source.phone_number}", "bucket": "needs_reply"})
                session.add_all(
                    NotificationEvent(
                        business_id=business.id,
                        phone_number=source.phone_number,
                        transition=transition,
                        created_at=created_at,
                        link=link,
                    )
                    for transition, created_at in notices
                )
            budget.check()

