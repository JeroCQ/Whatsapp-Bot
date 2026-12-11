"""Project the bot's payment evidence without changing conversation control."""

from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import DateTime, String, and_, cast, func, or_, select, true, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from crm_service.classification import EPOCH, timestamp
from crm_service.models import AuditEvent, CRMConversation, SourceConversation, SourceMessage

DECISIONS = ("verified", "dismissed")
NOTICE_STATUSES = ("queued", "sent", "deferred", "failed", "unknown")
REVIEW_SOURCES = ("payment_review", "payment_review_notice")
BIGINT_MAX = 9223372036854775807
ORDER_REGISTRATION = "crm.order_registered"


def candidate_clause(message):
    return (
        message.role == "user",
        message.message_metadata["payment_review_required"].as_string() == "true",
        message.message_metadata["photo_triage"]["kind"].as_string() == "possible_receipt",
    )


def candidate(message: SourceMessage) -> bool:
    return message.role == "user" and receipt_metadata_candidate(message.message_metadata, message.business_id, message.phone_number)


def receipt_metadata_candidate(data, business, phone) -> bool:
    photo = data.get("photo_triage") if isinstance(data, dict) else None
    attachments = data.get("attachments") if isinstance(data, dict) else None
    return bool(
        isinstance(photo, dict) and photo.get("kind") == "possible_receipt"
        and data.get("payment_review_required") is True and isinstance(attachments, list)
        and any(
            isinstance(asset, dict) and asset.get("kind") == "image" and asset.get("availability") == "ready"
            and asset.get("business_id") == business and asset.get("phone_number") == phone
            and isinstance(asset.get("id"), str) and bool(asset["id"])
            for asset in attachments
        )
    )


def linked_decision(decision, receipt):
    evidence = decision.message_metadata["payment_review"]
    return (
        decision.business_id == receipt.business_id,
        decision.phone_number == receipt.phone_number,
        decision.source_id > receipt.source_id,
        decision.role == "system",
        decision.message_metadata["source"].as_string().in_(REVIEW_SOURCES),
        evidence["source_message_id"].as_string() == cast(receipt.source_id, String),
        evidence["status"].as_string().in_(DECISIONS),
    )


def pending_payment_clause():
    receipt, decision = aliased(SourceMessage), aliased(SourceMessage)
    resolved = select(1).where(*linked_decision(decision, receipt)).correlate(receipt).exists()
    return select(1).where(
        receipt.business_id == CRMConversation.business_id,
        receipt.phone_number == CRMConversation.phone_number,
        *candidate_clause(receipt),
        ~resolved,
    ).correlate(CRMConversation).exists()


def payment_review_pending(session: Session, business: str, phone: str, source_id: int) -> bool:
    receipt = session.get(SourceMessage, (business, source_id))
    if receipt is None or receipt.phone_number != phone or not candidate(receipt):
        return False
    linked = select(SourceMessage.source_id).where(
        SourceMessage.business_id == business, SourceMessage.phone_number == phone, SourceMessage.source_id > source_id,
        SourceMessage.role == "system", SourceMessage.message_metadata["source"].as_string().in_(REVIEW_SOURCES),
        SourceMessage.message_metadata["payment_review"]["source_message_id"].as_string() == str(source_id),
        SourceMessage.message_metadata["payment_review"]["status"].as_string().in_(DECISIONS),
    ).limit(1)
    return session.scalar(linked) is None


def registered_order_details(receipt):
    return select(AuditEvent.details).where(
        AuditEvent.business_id == receipt.business_id, AuditEvent.phone_number == receipt.phone_number,
        AuditEvent.action == ORDER_REGISTRATION,
        AuditEvent.details["source_message_id"].as_string() == cast(receipt.source_id, String),
    ).correlate(receipt).limit(1).scalar_subquery()


def register_payment_order(session: Session, business: str, phone: str, source_id: int, actor: str, reference: str | None = None):
    receipt = session.get(SourceMessage, (business, source_id))
    if receipt is None or receipt.phone_number != phone or not candidate(receipt):
        raise ValueError("payment_review_receipt_not_found")
    verified = session.scalar(select(SourceMessage).where(
        *linked_decision(SourceMessage, receipt), SourceMessage.message_metadata["source"].as_string() == "payment_review",
        SourceMessage.message_metadata["payment_review"]["status"].as_string() == "verified",
    ).limit(1))
    if verified is None:
        raise ValueError("order_requires_verified_payment")
    if verified.message_metadata["payment_review"].get("checkout_revision"):
        raise ValueError("structured_order_registration_required")
    key = str(uuid5(NAMESPACE_URL, f"chatty:payment-order:{business}:{phone}:{source_id}"))
    details = {"source_message_id": source_id}
    if reference is not None:
        details["order_reference"] = reference
    session.execute(insert(AuditEvent.__table__).values(
        id=key, business_id=business, phone_number=phone, profile=actor, action=ORDER_REGISTRATION,
        details=details,
    ).on_conflict_do_nothing())
    record = session.get(AuditEvent, key)
    if record is None or (reference is not None and record.details.get("order_reference") != reference):
        raise ValueError("order_already_registered")
    return {"source_message_id": source_id, "order_registered": True, "order_reference": record.details.get("order_reference")}


def dispatch_payment_clause():
    """A recorded payment remains actionable until the human work is released."""
    receipt, decision, close = aliased(SourceMessage), aliased(SourceMessage), aliased(SourceMessage)
    release_at = cast(CRMConversation.classification["inbox_release"]["at"].as_string(), DateTime(timezone=True))
    closed = select(1).where(
        close.business_id == decision.business_id, close.phone_number == decision.phone_number,
        close.source_id > decision.source_id, close.role == "system",
        close.message_metadata["source"].as_string().in_(("crm_close", "crm_reset")),
    ).correlate(decision).exists()
    return select(1).select_from(receipt).join(decision, and_(*linked_decision(decision, receipt))).where(
        receipt.business_id == CRMConversation.business_id, receipt.phone_number == CRMConversation.phone_number,
        *candidate_clause(receipt), decision.message_metadata["source"].as_string() == "payment_review",
        decision.message_metadata["payment_review"]["status"].as_string() == "verified",
        decision.message_metadata["payment_review"]["checkout_revision"].as_string().is_(None),
        registered_order_details(receipt).is_(None),
        or_(decision.message_metadata["payment_review"]["order_registration_required"].as_boolean().is_(True),
            and_(or_(release_at.is_(None), decision.created_at > release_at), ~closed)),
    ).correlate(CRMConversation).exists()


def payment_reviews(session: Session, keys: list[tuple[str, str]]) -> dict[tuple[str, str], dict[str, Any]]:
    if not keys:
        return {}
    receipt, decision = aliased(SourceMessage), aliased(SourceMessage)
    evidence = decision.message_metadata["payment_review"]
    notice = aliased(SourceMessage)
    last_notice = (
        select(notice.message_metadata["payment_review"]["notice_status"].as_string())
        .where(*linked_decision(notice, receipt), notice.message_metadata["source"].as_string() == "payment_review_notice")
        .order_by(notice.source_id.desc()).limit(1).correlate(receipt).scalar_subquery()
    )
    latest = (
        select(evidence["status"].as_string().label("status"),
               func.coalesce(last_notice, evidence["notice_status"].as_string()).label("notice"),
               evidence["checkout_revision"].as_string().label("checkout_revision"),
               evidence["amount_cop"].as_integer().label("amount_cop"),
               decision.created_at.label("decision_at"))
        .where(*linked_decision(decision, receipt), decision.message_metadata["source"].as_string() == "payment_review")
        .order_by(decision.source_id.desc()).limit(1).correlate(receipt).lateral()
    )
    partition = (receipt.business_id, receipt.phone_number)
    pending = latest.c.status.is_(None)
    registration = registered_order_details(receipt)
    ranked = (
        select(*partition, receipt.source_id,
               func.coalesce(latest.c.status, "pending").label("status"), latest.c.notice, registration.label("registration"),
               latest.c.checkout_revision, latest.c.amount_cop,
               receipt.message_metadata["photo_triage"]["receipt_amount_cop"].label("suggested_amount_cop"),
               func.count().filter(pending).over(partition_by=partition).label("pending_count"),
               func.row_number().over(partition_by=partition, order_by=(pending.desc(),
                   and_(latest.c.status == "verified", registration.is_(None)).desc().nulls_last(),
                   func.coalesce(latest.c.decision_at, receipt.created_at).desc(), receipt.source_id.desc())).label("rank"))
        .select_from(receipt).outerjoin(latest, true())
        .where(tuple_(*partition).in_(keys), *candidate_clause(receipt)).subquery()
    )
    return {
        (row.business_id, row.phone_number): {
            "source_message_id": row.source_id, "status": row.status, "pending_count": row.pending_count,
            "notice_status": row.notice if row.notice in NOTICE_STATUSES else None,
            "order_registered": row.registration is not None,
            "order_reference": row.registration.get("order_reference") if row.registration else None,
            "checkout_revision": row.checkout_revision, "amount_cop": row.amount_cop,
            "suggested_amount_cop": row.suggested_amount_cop if row.status == "pending"
            and type(row.suggested_amount_cop) is int and 0 < row.suggested_amount_cop <= 2_000_000_000 else None,
        }
        for row in session.execute(select(ranked).where(ranked.c.rank == 1))
    }


def confirmed_evidence(value: Any, receipt_id: int, decision: str) -> dict[str, Any]:
    if (not isinstance(value, dict) or type(value.get("source_message_id")) is not int
            or value["source_message_id"] != receipt_id or value.get("status") != decision):
        raise ValueError("payment_review_identity_mismatch")
    notice = value.get("notice_status")
    if notice is not None and notice not in NOTICE_STATUSES:
        raise ValueError("payment_review_notice_invalid")
    evidence = {"source_message_id": receipt_id, "status": decision, "notice_status": notice}
    revision, amount = value.get("checkout_revision"), value.get("amount_cop")
    if amount is not None:
        if decision != "verified" or type(amount) is not int or not 0 < amount <= 2_000_000_000:
            raise ValueError("payment_review_amount_invalid")
        evidence["amount_cop"] = amount
    if revision is not None:
        if not isinstance(revision, str) or not revision or amount is None:
            raise ValueError("payment_review_checkout_evidence_invalid")
        evidence["checkout_revision"] = revision
    return evidence


def project_confirmed_review(session: Session, business: str, phone: str, receipt_id: int,
                             decision: str, response: dict[str, Any]) -> dict[str, Any]:
    """Save only exact, tenant-bound source logs so the list changes before the next sync."""
    if response.get("business_id") != business or response.get("phone_number") != phone:
        raise ValueError("payment_review_scope_mismatch")
    evidence = confirmed_evidence(response.get("payment_review"), receipt_id, decision)
    for field, source in (("review_message", "payment_review"), ("notice_message", "payment_review_notice")):
        value = response.get(field)
        if field == "notice_message" and value is None:
            continue
        if not isinstance(value, dict) or value.get("role") != "system" or value.get("phone_number") != phone:
            raise ValueError("payment_review_log_scope_mismatch")
        source_id, key, content = value.get("id"), value.get("event_key"), value.get("content")
        at = timestamp(value.get("created_at"))
        data = value.get("metadata")
        if (type(source_id) is not int or not receipt_id < source_id <= BIGINT_MAX
                or not isinstance(key, str) or not 0 < len(key) <= 300 or at <= EPOCH
                or not isinstance(content, str) or len(content) > 1000
                or not isinstance(data, dict) or data.get("source") != source or data.get("business_id") != business):
            raise ValueError("payment_review_log_invalid")
        log_evidence = confirmed_evidence(data.get("payment_review"), receipt_id, decision)
        if field == "review_message" and any(log_evidence.get(key) != evidence.get(key)
                                             for key in ("checkout_revision", "amount_cop")):
            raise ValueError("payment_review_log_amount_mismatch")
        session.execute(insert(SourceMessage.__table__).values(
            business_id=business, phone_number=phone, source_id=source_id, event_key=key,
            role="system", content=content, created_at=at, metadata=data,
        ).on_conflict_do_nothing())
        persisted = session.get(SourceMessage, (business, source_id))
        if (persisted is None or persisted.phone_number != phone or persisted.event_key != key
                or persisted.role != "system" or persisted.message_metadata.get("source") != source):
            raise ValueError("payment_review_log_conflict")
        confirmed_evidence(persisted.message_metadata.get("payment_review"), receipt_id, decision)
    source_row = session.get(SourceConversation, (business, phone))
    if source_row is not None:
        # The next sync may see the same log already stored by this endpoint.
        source_row.dirty = True
    current = payment_reviews(session, [(business, phone)]).get((business, phone))
    return {**evidence, "pending_count": current["pending_count"] if current else 0}
