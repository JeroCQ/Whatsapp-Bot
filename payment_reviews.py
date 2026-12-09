"""Manual receipt decisions and one guarded customer acknowledgement per receipt."""

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone

from human_support import uses_crm

logger = logging.getLogger(__name__)
FIELDS = "id,phone_number,role,content,created_at,event_key,metadata"
NOTICE = "Ya verificamos el abono de tu comprobante. El equipo revisará los productos y registrará la orden."
REVIEW_SOURCE = "payment_review"
NOTICE_SOURCE = "payment_review_notice"
NOTICE_STATUS = {"accepted": "sent", "sent": "sent", "delivered": "sent", "read": "sent", "failed": "failed"}
SEPARATE_ORDER = re.compile(r"\b(?:quiero|voy a|quisiera|necesito)\s+(?:hacer\s+)?(?:otro pedido|un nuevo pedido)\b", re.I)


class PaymentReviewError(ValueError):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.status_code = status


def parallel_payment_review_enabled(config):
    return bool(getattr(config, "CRM_PAYMENT_REVIEW_ENABLED", False) and config.CRM_CONTROL_ENABLED and uses_crm(config))


def _key(business, phone, source_id):
    return hashlib.sha256(f"{business}:{phone}:{source_id}".encode()).hexdigest()


def _event(storage, phone, key):
    rows = storage.table("message_logs").select(FIELDS).eq("phone_number", phone).eq("event_key", key).limit(1).execute().data
    return rows[0] if rows else None


def _write(storage, business, phone, source_id, key, source, data):
    value = {"source_message_id": source_id, **data}
    text = "Revisión de comprobante registrada." if source == REVIEW_SOURCE else "Estado del aviso de pago actualizado."
    rows = storage.table("message_logs").upsert({"phone_number": phone, "role": "system", "content": text,
        "event_key": key, "metadata": {"business_id": business, "source": source, "payment_review": value}},
        on_conflict="event_key", ignore_duplicates=True).execute().data
    return (rows[0], True) if rows else (_event(storage, phone, key), False)


def _notice(storage, business, phone, source_id, status):
    key = f"payment-notice:{_key(business, phone, source_id)}:{status}"
    row, _ = _write(storage, business, phone, source_id, key, NOTICE_SOURCE,
                    {"status": "verified", "notice_status": status})
    return row


def _latest_notice(storage, phone, source_id):
    rows = (storage.table("message_logs").select(FIELDS).eq("phone_number", phone)
            .eq("metadata->>source", NOTICE_SOURCE).eq("metadata->payment_review->>source_message_id", str(source_id))
            .order("id", desc=True).limit(1).execute().data)
    return rows[0] if rows else None


def mark_review(storage, business, phone, source_id, decision, actor, *, amount_cop=None, checkout_revision=None):
    rows = storage.table("message_logs").select("metadata,role").eq("phone_number", phone).eq("id", source_id).limit(1).execute().data
    receipt = rows[0] if rows else {}
    metadata = receipt.get("metadata") or {}
    attachments = metadata.get("attachments") or []
    image = any(isinstance(asset, dict) and asset.get("kind") == "image" and asset.get("availability") == "ready"
                and asset.get("business_id") == business and asset.get("phone_number") == phone and asset.get("id")
                for asset in attachments)
    if (receipt.get("role") != "user" or metadata.get("business_id") != business
            or not image
            or metadata.get("payment_review_required") is not True
            or (metadata.get("photo_triage") or {}).get("kind") != "possible_receipt"):
        raise PaymentReviewError("payment_receipt_not_available", 404)

    key = f"payment-review:{_key(business, phone, source_id)}"
    data = {"status": decision, "actor": actor}
    if decision == "verified":
        data["notice_status"] = "queued"
        if amount_cop is not None:
            if type(amount_cop) is not int or not 0 < amount_cop <= 2_000_000_000:
                raise PaymentReviewError("invalid_payment_amount", 422)
            data["amount_cop"] = amount_cop
        if checkout_revision is not None:
            states = storage.table("conversation_states").select("customer_data").eq("phone_number", phone).limit(1).execute().data
            quote = (((states[0] if states else {}).get("customer_data") or {}).get("_chatty_checkout") or {})
            if (not checkout_revision or quote.get("accepted") is not True or quote.get("method") == "cash"
                    or quote.get("revision") != checkout_revision or quote.get("total_cop") != amount_cop):
                raise PaymentReviewError("payment_amount_or_checkout_changed", 409)
            data["checkout_revision"] = checkout_revision
        else:
            data["order_registration_required"] = True
    review, created = _write(storage, business, phone, source_id, key, REVIEW_SOURCE, data)
    if not review:
        raise PaymentReviewError("payment_review_not_saved", 503)
    saved = review["metadata"]["payment_review"]
    if (saved["status"] != decision or (checkout_revision and saved.get("checkout_revision") != checkout_revision)
            or (decision == "verified" and amount_cop is not None and saved.get("amount_cop") != amount_cop)):
        raise PaymentReviewError("payment_review_already_decided")
    notice = None
    if decision == "verified":
        if created and not queue_notice(business, phone, source_id, "review"):
            _notice(storage, business, phone, source_id, "deferred")
        notice = _latest_notice(storage, phone, source_id)
    public = {key: saved[key] for key in ("source_message_id", "status", "notice_status", "amount_cop", "checkout_revision") if key in saved}
    if notice:
        public["notice_status"] = notice["metadata"]["payment_review"]["notice_status"]
    return {"business_id": business, "phone_number": phone, "payment_review": public,
            "review_message": review, **({"notice_message": notice} if notice else {})}


def queue_notice(business, phone, source_id, trigger):
    from queue_client import enqueue
    try:
        enqueue(deliver_notice, business, phone, source_id, job_id="payment-" + _key(business, phone, f"{source_id}:{trigger}"))
    except Exception:
        logger.warning("payment_notice_queue_unavailable business=%s", business)
        return False
    return True


def payment_review_context(phone, history):
    """Use only the current thread's recent receipt, with the reviewed proof isolated."""
    from config import config
    from database import supabase
    from follow_up_policy import parse_timestamp

    if not parallel_payment_review_enabled(config):
        return None
    latest = next((row for row in reversed(history) if (row.get("metadata") or {}).get("payment_review_required")
                   or (row.get("metadata") or {}).get("source") == "crm_reset"
                   or (row.get("role") == "user" and SEPARATE_ORDER.search(str(row.get("content") or "")))), None)
    if not latest or not (latest.get("metadata") or {}).get("payment_review_required"):
        return None
    receipt_at = parse_timestamp(latest.get("created_at"))
    if not receipt_at or receipt_at < datetime.now(timezone.utc) - timedelta(days=7):
        return None
    source_id = latest["id"]
    try:
        review = _event(supabase, phone, f"payment-review:{_key(config.BUSINESS_ID, phone, source_id)}")
        if review:
            saved = review["metadata"]["payment_review"]
            notice = _latest_notice(supabase, phone, source_id) if saved["status"] == "verified" else None
            return {"source_message_id": source_id, "status": saved["status"],
                    "notice_status": (notice or review)["metadata"]["payment_review"].get("notice_status")}
    except Exception:
        logger.warning("payment_review_context_unavailable business=%s", config.BUSINESS_ID)
    return {"source_message_id": source_id, "status": "pending"}


def resume_notice(config, phone, trigger):
    from database import get_message_logs

    if parallel_payment_review_enabled(config):
        try:
            context = payment_review_context(phone, get_message_logs(phone, limit=50))
            if context and context["status"] == "verified" and context.get("notice_status") in {"queued", "deferred"}:
                queue_notice(config.BUSINESS_ID, phone, context["source_message_id"], trigger)
        except Exception:
            logger.warning("payment_notice_resume_unavailable business=%s", config.BUSINESS_ID)


def deliver_notice(business, phone, source_id):
    from config import config
    from database import save_message_log, supabase
    from human_control_store import ControlError
    from main import get_control_store, send_whatsapp_message
    from observability import current_trace, message_trace
    from processing_lock import phone_lock
    from provider_errors import ProviderError
    from queue_client import meta_window_is_open

    if business != config.BUSINESS_ID or not config.CRM_CONTROL_ENABLED or not uses_crm(config):
        return
    identity = _key(business, phone, source_id)
    attempt_id = "payment-notice-" + identity
    with phone_lock(phone):
        review = _event(supabase, phone, f"payment-review:{identity}")
        if not review or review["metadata"]["payment_review"]["status"] != "verified":
            return
        actor = review["metadata"]["payment_review"]["actor"]
        store = get_control_store()
        try:
            previous = store.get_command(phone, attempt_id)
        except ControlError as error:
            if error.status_code != 404:
                _notice(supabase, business, phone, source_id, "deferred")
                return
        else:
            _notice(supabase, business, phone, source_id, NOTICE_STATUS.get(previous.get("status"), "unknown"))
            return
        control = store.get_control(phone)
        is_ai = control["phase"] == "ai" and not control["is_paused"]
        owns_chat = control["phase"] == "human" and control.get("owner") == actor
        expiry = control.get("window_expires_at")
        if (not is_ai and not owns_chat) or not meta_window_is_open(expiry):
            _notice(supabase, business, phone, source_id, "deferred")
            return
        try:
            reservation = store.begin_send(phone, attempt_id, "auto" if is_ai else "human",
                "" if is_ai else actor, control["version"], hashlib.sha256(NOTICE.encode()).hexdigest(),
                NOTICE, control.get("inbound_message_ids") or [])
        except ControlError:
            _notice(supabase, business, phone, source_id, "deferred")
            return
        if reservation.get("status") != "reserved":
            _notice(supabase, business, phone, source_id, NOTICE_STATUS.get(reservation.get("status"), "unknown"))
            return
        with message_trace(source="payment_notice", source_event_id=attempt_id, crm_reserved_attempt=attempt_id,
                           meta_window_expires_at=expiry, provider_message_id=""):
            outcome = "unknown"
            try:
                send_whatsapp_message(phone, NOTICE)
            except ProviderError as error:
                if error.confirmed_not_sent or (error.status is not None and 400 <= error.status < 500):
                    outcome = "failed"
            except Exception:
                logger.warning("payment_notice_transport_unknown business=%s", business)
            provider_id = current_trace().get("provider_message_id") or ""
            if provider_id:
                outcome = "accepted"
            try:
                finished = store.finish_send(attempt_id, outcome, provider_id, phone=phone)
            except Exception:
                finished = {"status": "unknown"}
            status = NOTICE_STATUS.get(finished.get("status"), "unknown")
            if is_ai and provider_id:
                save_message_log(phone, "model", NOTICE)
            _notice(supabase, business, phone, source_id, status)
