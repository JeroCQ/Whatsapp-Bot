"""One-shot reply recovery for explicitly selected CRM incident cases."""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from chatty_context import processing_scope, resolve_context
from commercial_intents import is_terminal_customer_message
from conversation_quality import requests_human_support
from follow_up_policy import parse_timestamp
from follow_up_store import keys
from gemini_errors import gemini_handoff_reason
from observability import current_trace, message_trace
from payment_reviews import payment_review_context
from processing_lock import phone_lock
from promotion_permission import choice_from_message
from webhook_utils import is_restart_command, valid_whatsapp_sender

SOURCE = "technical_reply_recovery"
BOGOTA = ZoneInfo("America/Bogota")
START = datetime(2026, 12, 8, tzinfo=BOGOTA)
END = START + timedelta(hours=13, minutes=4)
INTERNAL_FAILURE = "Fallo interno del bot al procesar la respuesta. Requiere revisión técnica"
PROVIDER_FAILURES = {
    gemini_handoff_reason("invalid_structured_response"),
    gemini_handoff_reason("provider_timeout", 504),
}
REASONS = {"memos": {INTERNAL_FAILURE}, "tanaka": PROVIDER_FAILURES, "velvet": PROVIDER_FAILURES}
TECHNICAL_ACKS = {
    "No pude procesar tu solicitud automáticamente. Ya la remití a un asesor para que pueda ayudarte.",
    "Tuve un problema técnico y tu solicitud necesita revisión del equipo. La atención humana puede seguir pendiente.",
}
BILLING_REASON = gemini_handoff_reason("provider_billing", 402)
PREPAID_REASON = "Gemini no respondió: no hay créditos prepagados"


@dataclass(frozen=True)
class Incident:
    key: str
    start: datetime
    end: datetime
    reasons: dict[str, set[str]]


DEC_8 = Incident("20261208", START, END, REASONS)
DEC_11 = Incident("20261211", datetime(2026, 12, 11, 10, 20, tzinfo=BOGOTA),
                  datetime(2026, 12, 11, 11, 55, tzinfo=BOGOTA),
                  {business: {BILLING_REASON} for business in ("memos", "tanaka")})

MESSAGE_FIELDS = "id,phone_number,role,content,created_at,metadata"
UNSETTLED = ["sending", "unknown"]
ACCEPTED = ["accepted", "delivered", "read"]


def parse_ids(value: str) -> tuple[int, ...]:
    if not value.strip():
        return ()
    parts = value.split(",")
    if len(parts) > 50 or any(not re.fullmatch(r"[1-9][0-9]{0,18}", part.strip()) for part in parts):
        raise ValueError("invalid_recovery_selection")
    ids = tuple(dict.fromkeys(int(part) for part in parts))
    if max(ids) > 2**63 - 1:
        raise ValueError("invalid_recovery_selection")
    return ids


def _first(query):
    rows = query.limit(1).execute().data
    return rows[0] if rows else None


def _metadata(row):
    return row.get("metadata") or {}


def _text(row, business):
    details = _metadata(row)
    body = row.get("content")
    return (row.get("role") == "user" and isinstance(body, str) and bool(body.strip())
            and details.get("source") == "incoming" and details.get("business_id") == business
            and details.get("input_type") == "text" and not details.get("attachments")
            and not details.get("payment_review_required")
            and isinstance(details.get("source_event_id"), str)
            and details["source_event_id"].startswith("wamid."))


def _waiting(control, business):
    return (control.get("business_id") == business and control.get("phase") == "waiting"
            and control.get("is_paused") is True and control.get("owner") is None
            and type(control.get("version")) is int and control["version"] > 0)


def _latest(storage, phone):
    return _first(storage.table("message_logs").select(MESSAGE_FIELDS).eq("phone_number", phone)
                  .eq("role", "user").order("created_at", desc=True).order("id", desc=True))


def _watermark(phone):
    from queue_client import get_queue

    queue = get_queue()
    if queue is None:
        return None
    value = queue.connection.hget(keys(phone)[1], "event")
    return value.decode("utf-8") if isinstance(value, bytes) else value


def _stop_text(row):
    if (is_restart_command(row["content"]) or is_terminal_customer_message(row["content"])
            or requests_human_support(row["content"])):
        return True
    answer = choice_from_message({"type": "text", "text": {"body": row["content"]}})
    if answer and answer[0] in {"revoked", "denied"}:
        return True
    return row["content"].strip().casefold() in {"prefiero perder promos", "prefiero perder las promociones"}


def _settled_ack(attempt, handoff_id):
    request = (attempt.get("request") or {}).get("payload") or {}
    return (request.get("purpose") == "handoff_ack" and request.get("handoff_request_id") == handoff_id
            and request.get("text") in TECHNICAL_ACKS and bool(attempt.get("provider_message_id")))


def _preflight(settings, storage, store, phone, anchor, *, incident=DEC_8):
    business = settings.BUSINESS_ID
    now = datetime.now(timezone.utc)
    control = store.get_control(phone)
    if not _waiting(control, business):
        return "control_changed", None
    state = _first(storage.table("conversation_states").select("handoff_reason").eq("phone_number", phone))
    reason = (state or {}).get("handoff_reason")
    if reason not in incident.reasons.get(business, set()):
        return "outside_incident", None
    anchor_at = parse_timestamp(anchor["created_at"])
    anchor_event = _metadata(anchor)["source_event_id"]
    handoff_id = f"handoff:{anchor_event}"
    marker = _first(storage.table("message_logs").select(MESSAGE_FIELDS).eq("phone_number", phone)
                    .eq("role", "system").eq("metadata->>source", "crm_handoff")
                    .order("created_at", desc=True).order("id", desc=True))
    marker_at = parse_timestamp((marker or {}).get("created_at"))
    if (not marker or not anchor_at or not marker_at or not anchor_at <= marker_at < incident.end
            or _metadata(marker).get("business_id") != business
            or _metadata(marker).get("source_event_id") != handoff_id or marker["content"] != f"HANDOFF: {reason}"):
        return "handoff_changed", None
    latest = _latest(storage, phone)
    if not latest or not _text(latest, business):
        return "latest_not_text", None
    latest_at = parse_timestamp(_metadata(latest).get("received_at"))
    expiry = parse_timestamp(control.get("window_expires_at"))
    if ((incident is DEC_8 and now.astimezone(BOGOTA).date() != incident.start.date()) or not latest_at
            or not incident.start <= latest_at <= now < latest_at + timedelta(hours=24)
            or expiry != latest_at + timedelta(hours=24)):
        return "window_unverified", None
    if _watermark(phone) != _metadata(latest)["source_event_id"]:
        return "new_inbound_or_watermark_unavailable", None

    recent = (storage.table("message_logs").select(MESSAGE_FIELDS).eq("phone_number", phone)
              .gte("created_at", anchor_at.isoformat()).order("created_at").order("id").limit(100).execute().data)
    if not recent or len(recent) >= 100:
        return "history_unverified", None
    continuation = [row for row in recent if row["role"] == "user"]
    if (not continuation or continuation[0]["id"] != anchor["id"] or continuation[-1]["id"] != latest["id"]
            or any(not _text(row, business) or _stop_text(row) for row in continuation)):
        return "protected_inbound", None
    if any(row["role"] == "asesor" or (
        row["role"] == "model" and (row["content"] not in TECHNICAL_ACKS
                                    or not _metadata(row).get("provider_message_id"))
    ) for row in recent):
        return "already_replied", None
    if any(_metadata(row).get("source") in {"crm_close", "crm_reset", "crm_transfer"} for row in recent):
        return "control_history_changed", None

    attempts = storage.table("crm_send_attempts").select("status,request,provider_message_id").eq(
        "business_id", business).eq("phone_number", phone)
    if _first(attempts.in_("status", UNSETTLED)):
        return "unsettled_send", None
    attempts = (storage.table("crm_send_attempts").select("status,request,provider_message_id")
                .eq("business_id", business).eq("phone_number", phone).in_("status", ACCEPTED)
                .gte("created_at", anchor_at.isoformat()).limit(100).execute().data)
    if len(attempts) >= 100 or any(not _settled_ack(attempt, handoff_id) for attempt in attempts):
        return "accepted_reply", None

    review_history = (storage.table("message_logs").select(MESSAGE_FIELDS).eq("phone_number", phone)
                      .gte("created_at", (now - timedelta(days=7)).isoformat())
                      .in_("role", ["user", "system"]).order("created_at", desc=True).order("id", desc=True)
                      .limit(200).execute().data)
    if len(review_history) >= 200:
        return "review_unverified", None
    review = payment_review_context(phone, list(reversed(review_history)))
    if review and review.get("status") != "verified":
        return "receipt_review", None
    return "eligible", (control, latest, latest_at, expiry, reason)


def _claim(storage, phone, incident_id):
    result = storage.table("processed_webhook_events").upsert(
        {"source": SOURCE, "event_id": incident_id, "phone_number": phone, "status": "received"},
        on_conflict="source,event_id", ignore_duplicates=True,
    ).execute()
    return bool(result.data)


def _finish(storage, incident_id, status):
    try:
        storage.table("processed_webhook_events").update({
            "status": "processed" if status in {"sent", "no_reply_required", "new_handoff"} else "failed",
            "processed_at": datetime.now(timezone.utc).isoformat(),
            "error": None if status == "sent" else status,
        }).eq("source", SOURCE).eq("event_id", incident_id).execute()
    except Exception as exc:
        print(f"[TECHNICAL REPLY RECOVERY] audit={type(exc).__name__}", flush=True)


def _same_active_turn(storage, store, phone, latest, version):
    still_latest = _latest(storage, phone)
    control = store.get_control(phone)
    return (still_latest and still_latest["id"] == latest["id"] and control.get("phase") == "ai"
            and control.get("version") == version and control.get("owner") is None
            and _watermark(phone) == _metadata(latest)["source_event_id"])


def _send_recovered(main, storage, store, phone, latest, received, expiry, version, incident_id, context):
    event_id = _metadata(latest)["source_event_id"]
    with message_trace(source="bot_response", source_event_id=incident_id, inbound_message_ids=[event_id],
                       received_at=received.isoformat(), meta_window_expires_at=expiry.isoformat(),
                       crm_control_version=version, provider_message_id="", recovery_source_event_id=event_id):
        turn = main.process_message_logic(phone, latest["content"], log_inbound=False, business_context=context)
        if turn and turn.handoff_reason in {BILLING_REASON, PREPAID_REASON}:
            return "billing_rejected"
        if not _same_active_turn(storage, store, phone, latest, version):
            return "new_handoff" if store.get_control(phone).get("phase") == "waiting" else "state_changed"
        if not turn:
            return "no_reply_required"

        # Safe existing allowlisted catalog delivery. Never send a second
        # attachment after a failure with an uncertain provider outcome.
        files = turn.requested_files
        response = turn.response
        delivered_files = []
        if turn.send_files_before_response:
            for file_id in files:
                if not _same_active_turn(storage, store, phone, latest, version):
                    return "state_changed"
                delivered, _ = main.deliver_presaved_file(phone, file_id)
                if not delivered:
                    return "catalog_review"
                delivered_files.append(file_id)
                main.save_message_log(phone, "model", f"[Archivo enviado: {file_id}]")
        if response:
            if not _same_active_turn(storage, store, phone, latest, version):
                return "state_changed"
            main.send_whatsapp_message(phone, response)
            if not current_trace().get("provider_message_id"):
                return "send_unconfirmed"
            details = {}
            if turn.reply_quality:
                details["reply_quality_v1"] = list(turn.reply_quality)
            if turn.payment_readiness:
                details["payment_readiness"] = turn.payment_readiness
            main.save_message_log(phone, "model", response, metadata=details)
        if not turn.send_files_before_response:
            for file_id in files:
                if not _same_active_turn(storage, store, phone, latest, version):
                    return "state_changed"
                delivered, _ = main.deliver_presaved_file(phone, file_id)
                if not delivered:
                    return "catalog_review"
                delivered_files.append(file_id)
                main.save_message_log(phone, "model", f"[Archivo enviado: {file_id}]")
        if delivered_files:
            main.save_message_log(phone, "system", f"Archivos enviados: {', '.join(delivered_files)}")
        return "sent" if response or delivered_files else "no_reply_required"


def _recover_one(main, source_id, *, incident=DEC_8, dry_run=False):
    settings = main.config
    storage = main.supabase
    business = settings.BUSINESS_ID
    anchor = _first(storage.table("message_logs").select(MESSAGE_FIELDS).eq("id", source_id))
    if not anchor or not _text(anchor, business):
        return "source_not_verified_text"
    received_at = parse_timestamp(_metadata(anchor).get("received_at"))
    phone = anchor["phone_number"]
    if not received_at or not incident.start <= received_at < incident.end or not valid_whatsapp_sender(phone):
        return "outside_incident"
    digest = hashlib.sha256(f"{business}:{source_id}:{_metadata(anchor)['source_event_id']}".encode()).hexdigest()
    incident_id = f"incident-{incident.key}-{digest}"
    if dry_run:
        # The normal dispatcher's "read" also reconciles control. Preview uses
        # the read-only projection and cannot advance that state.
        store = SimpleNamespace(get_control=lambda number: storage.rpc("crm_control_view", {
            "p_business_id": business, "p_phone": number,
        }).execute().data or {})
        status, _ = _preflight(settings, storage, store, phone, anchor, incident=incident)
        return status
    context = resolve_context(settings, business, settings.WA_PHONE_NUMBER_ID, phone, incident_id, storage.legacy)
    with phone_lock(phone), processing_scope(context):
        store = main.get_control_store()
        status, verified = _preflight(settings, storage, store, phone, anchor, incident=incident)
        if not verified:
            return status
        control, latest, received, expiry, reason = verified
        if not _claim(storage, phone, incident_id):
            return "already_claimed"
        status = "interrupted_after_claim"
        version = None
        try:
            released = store.apply_control(phone, "close", f"{incident_id}-close", actor=SOURCE,
                                           expected_version=control["version"])
            next_control = released.get("control") or {}
            version = next_control.get("version")
            if released.get("status") != "confirmed" or version != control["version"] + 1:
                status = "control_changed"
                return status
            if not _same_active_turn(storage, store, phone, latest, version):
                status = "state_changed"
                return status
            status = _send_recovered(main, storage, store, phone, latest, received, expiry, version, incident_id, context)
            return status
        except Exception as exc:
            status = "recovery_error"
            print(f"[TECHNICAL REPLY RECOVERY] id={source_id} error={type(exc).__name__}", flush=True)
            return status
        finally:
            try:
                if (version == control["version"] + 1 and status in {"recovery_error", "catalog_review", "send_unconfirmed"}
                        and _same_active_turn(storage, store, phone, latest, version)):
                    store.apply_control(phone, "handoff", f"{incident_id}-review", actor="bot",
                                        expected_version=version, payload={"reason": reason})
            finally:
                _finish(storage, incident_id, status)


def run_selected(main, ids, *, incident=DEC_8, dry_run=False):
    """Process only the explicitly selected incident anchors. Never retry."""
    counts = Counter()
    for source_id in ids:
        try:
            result = _recover_one(main, source_id, incident=incident, dry_run=dry_run)
        except Exception as exc:
            result = "preflight_failed"
            print(f"[TECHNICAL REPLY RECOVERY] id={source_id} error={type(exc).__name__}", flush=True)
        counts[result] += 1
        print(f"[TECHNICAL REPLY RECOVERY] business={main.config.BUSINESS_ID} id={source_id} result={result}", flush=True)
        if result == "billing_rejected":
            counts["stopped_for_billing"] += 1
            break
    return dict(counts)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Preview or recover selected December 11 message IDs.")
    parser.add_argument("ids", type=parse_ids)
    parser.add_argument("--apply", action="store_true", help="Send replies after preflight. The default is read-only.")
    args = parser.parse_args()
    if not args.ids:
        parser.error("Provide at least one explicit inbound source ID.")
    import main

    if not main.uses_crm(main.config) or main.config.BUSINESS_ID not in DEC_11.reasons:
        parser.error("Use the affected business's CRM bot service.")
    run_selected(main, args.ids, incident=DEC_11, dry_run=not args.apply)
