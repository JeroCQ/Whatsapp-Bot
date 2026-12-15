"""Reserve each actual send in the bot's durable authority before touching Meta."""

import hashlib
import json
import re
import uuid
from contextlib import contextmanager

import requests

from human_support import uses_crm
from observability import current_trace, operational_event, update_trace
from provider_errors import ProviderError


def project_automatic_receipt(business_id, provider_id, outcome, save_log):
    """Append an idempotent fact only for a settled, known automatic attempt."""
    if not isinstance(outcome, dict):
        return
    command = outcome.get("command_id")
    control = outcome.get("control") or {}
    status = outcome.get("status")
    phone = control.get("phone_number")
    if (not isinstance(command, str) or not re.fullmatch(r"(?:auto-[0-9a-f]{32}|handoff-ack-[0-9a-f]{64})", command)
            or control.get("business_id") != business_id or not phone or not provider_id
            or outcome.get("provider_message_id") != provider_id or status not in {"accepted", "delivered", "read", "failed"}):
        return
    # Automatic logs use the inbound event ID as command_id. Match the receipt
    # by Meta's outbound ID so attachments from the same turn stay distinct.
    save_log(phone, "system", f"DELIVERY_STATUS: {status}", metadata={
        "business_id": business_id, "source": "crm_delivery", "source_event_id": "", "command_id": "",
        "delivery_status": status, "provider_message_id": provider_id,
    }, event_key=f"crm-auto-delivery:{business_id}:{command}:{status}")


@contextmanager
def automatic_send_gate(settings, store_factory, phone, payload):
    if not uses_crm(settings):
        yield
        return
    trace = current_trace()
    if trace.get("crm_reserved_attempt"):
        # Human endpoint already made the authoritative reservation. Automatic
        # callers never receive this marker except inside this context.
        yield
        return
    version = trace.get("crm_control_version")
    if version is None:
        raise ProviderError(
            "meta",
            "control_validation",
            409,
            message="missing_control_epoch",
            confirmed_not_sent=True,
        )
    handoff_id = str(trace.get("crm_handoff_ack_request_id") or "")
    if handoff_id and payload.get("type") != "text":
        raise ProviderError("meta", "control_validation", 409,
                            message="handoff_notice_text_only", confirmed_not_sent=True)
    attempt_id = (
        "handoff-ack-" + hashlib.sha256(
            json.dumps([settings.BUSINESS_ID, phone, handoff_id]).encode()
        ).hexdigest()
        if handoff_id else "auto-" + uuid.uuid4().hex
    )
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    store = store_factory()
    reservation = (
        {"actor": "bot", "handoff_request_id": handoff_id, "text": payload.get("text", {}).get("body", "")}
        if handoff_id else {}
    )
    if trace.get("source") == "follow_up" and trace.get("follow_up_action") == "promotion_question":
        from promotion_permission import QUESTION
        if payload.get("interactive", {}).get("body", {}).get("text") == QUESTION:
            reservation["text"] = QUESTION
    result = store.begin_send(
        phone, attempt_id, "auto", expected_version=int(version), request_digest=digest,
        **reservation,
    )
    if result.get("status") != "reserved":
        raise ProviderError(
            "meta",
            "control_validation",
            409,
            message="human_control_fenced_auto_send",
            confirmed_not_sent=True,
        )
    update_trace(crm_reserved_attempt=attempt_id)
    try:
        yield
    except Exception as error:
        confirmed = isinstance(error, requests.exceptions.ConnectTimeout) or (
            isinstance(error, ProviderError)
            and (
                error.confirmed_not_sent
                or (error.status is not None and 400 <= error.status < 500)
            )
        )
        try:
            store.finish_send(
                attempt_id,
                "failed" if confirmed else "unknown",
                detail=type(error).__name__,
            )
        except Exception as projection_error:
            operational_event("SEND_PROJECTION_FAILED", phone=phone, stage="DIRECT_RESPONSE",
                              reason=type(projection_error).__name__, result="send_failure_preserved")
        raise
    else:
        provider_id = current_trace().get("provider_message_id") or ""
        try:
            store.finish_send(
                attempt_id,
                "accepted" if provider_id else "unknown",
                provider_message_id=provider_id,
            )
        except Exception as error:
            # A POST already ran. Treat local persistence failure as a send
            # incident so recovery cannot send a second customer-facing reply.
            raise ProviderError(
                "meta", "send_text", None,
                message="provider_acceptance_projection_unavailable" if provider_id else "provider_acceptance_id_missing",
            ) from error
        if not provider_id:
            raise ProviderError(
                "meta", "send_text", None, message="provider_acceptance_id_missing"
            )
    finally:
        update_trace(crm_reserved_attempt="")
