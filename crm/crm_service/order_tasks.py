"""Durable order registration in the CRM projection; bot control stays separate."""

import re
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.orm import Session

from crm_service.models import AuditEvent, CRMConversation

REVISION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
MAX_AMOUNT_COP = 2_000_000_000
ORDER_TASK_KIND = "order_registration"


def checkout_quote(state: dict) -> dict | None:
    data = state.get("customer_data")
    quote = data.get("_chatty_checkout") if isinstance(data, dict) else None
    if not isinstance(quote, dict) or quote.get("accepted") is not True:
        return None
    amount, revision = quote.get("total_cop"), quote.get("revision")
    if type(amount) is not int or not 0 < amount <= MAX_AMOUNT_COP:
        return None
    if not isinstance(revision, str) or not re.fullmatch(REVISION_PATTERN, revision):
        return None
    return quote


def project_order_task(state: dict, messages: list[dict], previous: dict) -> tuple[list[dict], dict | None]:
    tasks = list(previous.get("order_tasks") or [])
    quote = checkout_quote(state)
    if quote is None or any(task["revision"] == quote["revision"] for task in tasks):
        return tasks, None
    method, fulfillment = quote.get("method"), quote.get("fulfillment")
    items, required_fields = quote.get("items"), quote.get("required_fields")
    if (not isinstance(method, str) or not method.strip() or fulfillment not in {"delivery", "pickup"}
            or not isinstance(items, list) or not items
            or not isinstance(required_fields, list)
            or not all(isinstance(item, dict) and isinstance(item.get("product"), str)
                       and item["product"].strip() and type(item.get("packs")) is int and item["packs"] > 0
                       for item in items)):
        return tasks, None
    data = state["customer_data"]
    if not all(isinstance(field, str) and field and not field.startswith("_")
               and isinstance(data.get(field), (str, int)) and str(data[field]).strip()
               for field in required_fields):
        return tasks, None

    receipt_id = None
    if method == "cash":
        if fulfillment != "delivery" or quote.get("cash_on_delivery_allowed") is not True:
            return tasks, None
    else:
        for message in reversed(messages):
            metadata = message.get("metadata") or {}
            review = metadata.get("payment_review")
            if (message.get("role") == "system" and metadata.get("source") == "payment_review"
                    and isinstance(review, dict) and review.get("status") == "verified"
                    and review.get("checkout_revision") == quote["revision"]
                    and review.get("amount_cop") == quote["total_cop"]
                    and type(review.get("source_message_id")) is int):
                receipt_id = review["source_message_id"]
                break
        if receipt_id is None:
            return tasks, None

    task = {
        "revision": quote["revision"], "status": "pending", "method": "cash_on_delivery" if method == "cash" else "transfer",
        "fulfillment": fulfillment, "total_cop": quote["total_cop"], "source_message_id": receipt_id,
        "order_reference": None,
    }
    return [*tasks, task], task


def register_ready_order(session: Session, crm: CRMConversation, actor: str, revision: str, reference: str | None = None) -> dict:
    tasks = crm.classification.get("order_tasks") or []
    current = next((task for task in tasks if task["revision"] == revision), None)
    if current is None:
        raise ValueError("order_registration_not_found")
    if current["status"] in {"registered", "closed"}:
        if reference is not None and current.get("order_reference") != reference:
            raise ValueError("order_already_registered")
        return current
    registered = {**current, "status": "registered", "order_reference": reference}
    tasks = [registered if task["revision"] == revision else task for task in tasks]
    event_id = str(uuid5(NAMESPACE_URL, f"chatty:ready-order:{crm.business_id}:{crm.phone_number}:{revision}"))
    session.add(AuditEvent(id=event_id, business_id=crm.business_id, phone_number=crm.phone_number, profile=actor,
                           action="crm.checkout_order_registered", details=registered))
    crm.classification = {**crm.classification, "order_tasks": tasks,
                          "operational_order_pending": any(task["status"] == "pending" for task in tasks)}
    return registered


def close_registered_order(session: Session, crm: CRMConversation, actor: str, revision: str, outcome: str) -> dict:
    tasks = crm.classification.get("order_tasks") or []
    current = next((task for task in tasks if task["revision"] == revision), None)
    if current is None:
        raise ValueError("order_registration_not_found")
    if current["status"] == "closed" and current.get("outcome") == outcome:
        return current
    if current["status"] != "registered":
        raise ValueError("order_must_be_registered_before_closing")
    closed = {**current, "status": "closed", "outcome": outcome}
    session.add(AuditEvent(
        id=str(uuid5(NAMESPACE_URL, f"chatty:closed-order:{crm.business_id}:{crm.phone_number}:{revision}")),
        business_id=crm.business_id, phone_number=crm.phone_number, profile=actor,
        action="crm.checkout_order_closed", details=closed,
    ))
    crm.classification = {**crm.classification, "order_tasks": [closed if task["revision"] == revision else task for task in tasks]}
    return closed
