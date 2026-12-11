"""Project an order from itemized conversation evidence without another model call."""

import re
import unicodedata
from datetime import timedelta
from typing import Any

from crm_service.classification import order, timestamp
from crm_service.visual_order import visual_order_line


ACCEPTED = {"accepted", "sent", "delivered", "read"}
ORDER_STATES = {"in_progress", "awaiting_payment", "needs_review", "closed"}
AMOUNT = r"[0-9]{1,3}(?:[.,][0-9]{3}){1,3}|[0-9]{1,9}"
ITEM = re.compile(rf"(?P<label>.+?)\s*[:=—\- ]*\$\s*(?P<amount>{AMOUNT})(?:\s*COP)?", re.I)
CHARGE = re.compile(
    rf"(?P<label>subtotal(?: de productos)?|descuento(?: black week)?|domicil(?:io|o)|envio|"
    rf"total(?: a pagar| a transferir| del pedido| de la compra)?)\s*[:=—\- ]*"
    rf"(?:[−-]\s*)?\$?\s*(?P<amount>{AMOUNT})(?:\s*cop)?"
)
DELIVERY_ESTIMATE = re.compile(
    rf"domicilio(?: en [a-z ]{{1,30}})?\s*:\s*estimado entre \$(?P<minimum>{AMOUNT})\s+y\s+"
    rf"\$(?P<maximum>{AMOUNT})(?:\s+cop)?\s*\(se paga (?:directamente )?al repartidor al recibir\)"
)
ORDER_INTRO = re.compile(
    r"\b(?:resumen (?:de )?(?:(?:tu|el|la) )?(?:pedido|orden)|"
    r"ya tengo claro que quieres|tengo anotado (?:tu pedido(?: con)?|que llevas)|"
    r"(?:tu|el) pedido (?:incluye|queda con)|confirmo que llevas)\b[ :—-]*",
    re.I,
)
QUANTITY = r"(?:[0-9]{1,3}|un(?:a)?|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)"
ITEM_QUANTITY = re.compile(rf"^{QUANTITY}(?:\s*[x×]\s*|\s+)|\s+{QUANTITY}$", re.I)
ITEM_SEPARATOR = re.compile(rf"\s*[,;\n]\s*|\s+y\s+(?={QUANTITY}\s)", re.I)
ITEM_LABEL = re.compile(r"[\w][\w .,/×%()'’\-]{1,119}")
SENSITIVE_LINE = re.compile(
    r"[@#]|https?\b|\b\d{6,}\b|\b(?:nombre|telefono|celular|whatsapp|correo|direccion|barrio|"
    r"cedula|documento|nit|cuenta|llave|bold|bancolombia|nequi|daviplata|pago|transferencia|"
    r"comprobante|receptor|recibe|factura|facturacion|carrera|calle|avenida|apartamento)\b"
)
PACK_SIZE = re.compile(r"\b(?P<pack>paquete|caja)\s+de\s+(?P<count>[0-9]{1,3})\b")
ITEM_WORDS = {"un", "una", "dos", "tres", "cuatro", "cinco", "seis", "paquete", "caja", "unidad", "de", "con", "x", "saludable"}
CUSTOMER_CLOSE = re.compile(
    r"^\W*(?:cancela(?:r|me)? (?:el|mi) pedido|(?:ya )?no (?:voy a pedir|voy a comprar|"
    r"quiero (?:hacer )?(?:el|mi) pedido)|pedido (?:recibido|entregado|cancelado)|(?:ya )?recibi (?:el|mi) pedido)\b"
)
ADVISOR_CLOSE = re.compile(r"^\W*(?:(?:tu|el) )?pedido (?:ya )?(?:fue )?(?:entregado|recogido|cancelado|anulado)\b")
NEW_ORDER = re.compile(r"^\W*(?:quiero|quisiera|voy a) (?:hacer|armar) (?:otro|un nuevo) pedido\b")
LEGACY_PAYMENT_REVIEW = re.compile(r"^handoff:.*\bcomprobante pendiente de (?:validacion|verificacion)\b")
PAYMENT_PENDING = "Comprobante pendiente de verificación"


def _normalized(value: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKD", value.lower()) if not unicodedata.combining(char))


def _line(value: str) -> str:
    return " ".join(value.replace("**", "").strip().lstrip("-•* ").split())


def _item_label(value: str) -> bool:
    return (bool(ITEM_LABEL.fullmatch(value)) and bool(ITEM_QUANTITY.search(value))
            and not SENSITIVE_LINE.search(_normalized(value)))


def _accepted_message(message: dict[str, Any]) -> bool:
    metadata = message.get("metadata") or {}
    delivery = message.get("delivery_status") or metadata.get("delivery_status")
    return not message.get("is_delivery_event") and (
        message.get("role") == "asesor" and delivery in ACCEPTED
        or message.get("role") == "model" and (not delivery or delivery in ACCEPTED)
    )


def _boundary(message: dict[str, Any]) -> str | None:
    content = _normalized(message.get("content") or "")
    if message.get("role") == "system" and (
        (message.get("metadata") or {}).get("source") == "crm_reset" or content.startswith("reset:")
    ):
        return "reset"
    if message.get("role") == "user" and NEW_ORDER.search(content):
        return "reset"
    if ((message.get("role") == "user" and CUSTOMER_CLOSE.search(content))
            or (message.get("role") == "asesor" and _accepted_message(message) and ADVISOR_CLOSE.search(content))):
        return "closed"
    return None


def _unpriced_cart(content: str) -> list[str]:
    heading = ORDER_INTRO.search(content.replace("**", "").strip())
    if not heading:
        return []
    # Capture only the first explicit cart block. Subsequent questions and
    # delivery/payment information do not describe its products.
    block = re.split(r"\n\n|\.(?=\s+[A-ZÁÉÍÓÚ]|$)", heading.string[heading.end():].strip(), maxsplit=1)[0]
    items = [_line(item).rstrip(".") for item in ITEM_SEPARATOR.split(block)]
    return [item for item in items if _item_label(item)]


def _quote(content: str) -> tuple[list[tuple[str, str]], dict[str, str], str]:
    lines = [_line(line) for line in content.splitlines() if line.strip()]
    charge_lines = [CHARGE.fullmatch(_normalized(line)) for line in lines]
    end = next((i for i, charge in enumerate(charge_lines) if charge and charge["label"].startswith("total")), len(lines))
    charges = {charge["label"]: charge["amount"] for charge in charge_lines[:end + 1] if charge}
    if not charges:
        return [], {}, ""
    items = [match.groups() for i, line in enumerate(lines[:end]) if not charge_lines[i]
             and (match := ITEM.fullmatch(line)) and _item_label(match["label"])]
    delivery = next((match for line in lines[:end] if (match := DELIVERY_ESTIMATE.fullmatch(_normalized(line)))), None)
    shipping = (f"Domicilio estimado — {_money(delivery['minimum'])}–{_money(delivery['maximum'])}, al repartidor al recibir"
                if delivery else "")
    return items, charges, shipping


def _product_words(label: str) -> frozenset[str]:
    words = (word.removesuffix("s") for word in re.findall(r"[^\W\d_]+", _normalized(label)))
    return frozenset(word for word in words if word not in ITEM_WORDS)


def _quantity(label: str) -> str:
    match = ITEM_QUANTITY.search(label)
    quantity = _normalized(match[0]).strip(" x×") if match else ""
    return {"un": "1", "una": "1", "dos": "2", "tres": "3", "cuatro": "4", "cinco": "5", "seis": "6"}.get(quantity, quantity)


def _with_pack_size(label: str, cart: list[str]) -> str:
    if PACK_SIZE.search(_normalized(label)):
        return label
    matches = [item for item in cart if _product_words(label) == _product_words(item)
               and _quantity(label) == _quantity(item)]
    detail = PACK_SIZE.search(_normalized(matches[0])) if len(matches) == 1 else None
    return f"{label} ({detail['count']} unidades por {detail['pack']})" if detail else label


def _money(value: str) -> str:
    return "$" + f"{int(re.sub('[.,]', '', value)):,}".replace(",", ".")


def _from_message(message: dict[str, Any], status: str, summary: str, *earlier_ids: int) -> dict[str, Any]:
    return {"status": status, "summary": summary[:700], "evidence_ids": [*earlier_ids, message["id"]],
            "updated_at": timestamp(message.get("created_at")).isoformat()}


def _saved_is_newer(saved: dict[str, Any], message: dict[str, Any]) -> bool:
    ids = saved.get("evidence_ids") or []
    return max(ids) > message["id"] if ids else timestamp(saved.get("updated_at")) > order(message)[0]


def project_current_order(messages, saved, payment_review):
    """Return the latest grounded order, retaining compatible stored analyses."""
    if (isinstance(saved, dict) and saved.get("status") in ORDER_STATES
            and isinstance(saved.get("summary"), str) and (saved["summary"] or saved["status"] == "closed")):
        saved = {**saved, "evidence_ids": [value for value in (saved.get("evidence_ids") or []) if type(value) is int]}
    else:
        saved = None
    boundary = max((index for index, row in enumerate(messages) if _boundary(row)), default=-1)
    if boundary >= 0 and (not saved or not _saved_is_newer(saved, messages[boundary])):
        last = messages[boundary]
        saved = _from_message(last, "closed", "") if _boundary(last) == "closed" else None

    candidates = [(row, *_quote(row["content"]), _unpriced_cart(row["content"]))
                  for row in messages[boundary + 1:] if _accepted_message(row) and row.get("content")]
    current = next((candidate for candidate in reversed(candidates) if candidate[1] or candidate[-1]), None)
    visual = next(((row, line) for row in reversed(messages[boundary + 1:]) if (line := visual_order_line(row))), None)
    if visual and (not current or order(visual[0]) > order(current[0])) and (
        not saved or not _saved_is_newer(saved, visual[0])
    ):
        row, label = visual
        saved = _from_message(row, "in_progress", label)
        saved["next_step"] = "Confirmar modalidad de entrega y liquidar el pedido."
    elif current and (not saved or not _saved_is_newer(saved, current[0])):
        row, items, charges, shipping, cart = current
        if items:
            prior = next(((older, earlier_cart) for older, _, _, _, earlier_cart in reversed(candidates)
                          if earlier_cart and order(older) < order(row)
                          and order(row)[0] - order(older)[0] < timedelta(days=1)), None)
            original_labels = [label for label, _ in items]
            cart_labels = [_with_pack_size(label, prior[1]) for label in original_labels] if prior else original_labels
            labels = [f"{label} — {_money(amount)}" for label, (_, amount) in zip(cart_labels, items)]
            if shipping:
                labels.append(shipping)
            for label, amount in charges.items():
                name = "Total cotizado" if label.startswith("total") else label.capitalize().replace("Domicilo", "Domicilio")
                labels.append(f"{name} — {'−' if label.startswith('descuento') else ''}{_money(amount)}")
            state = "awaiting_payment" if {"total a pagar", "total a transferir"} & charges.keys() else "in_progress"
            earlier_ids = (prior[0]["id"],) if prior and cart_labels != original_labels else ()
            saved = _from_message(row, state, "\n".join(labels), *earlier_ids)
            total = next((amount for label, amount in charges.items() if label.startswith("total")), None)
            if total is not None:
                saved["total_cop"] = int(re.sub(r"[.,]", "", total))
        else:
            saved = _from_message(row, "in_progress", "\n".join(cart))

    review = payment_review or {}
    if saved and saved["status"] != "closed":
        first_order_id = min(saved.get("evidence_ids") or [0])
        receipt = next((row for row in reversed(messages[boundary + 1:]) if row["id"] >= first_order_id and (
            row.get("role") == "user" and review.get("status") in {"pending", "verified"} and row["id"] == review.get("source_message_id")
            or not review and row.get("role") == "system" and (row.get("metadata") or {}).get("source") == "crm_handoff"
            and LEGACY_PAYMENT_REVIEW.search(_normalized(row.get("content") or ""))
        )), None)
        if receipt:
            verified = review.get("status") == "verified"
            note = "Comprobante verificado por el equipo" if verified else PAYMENT_PENDING
            return {**saved, "status": "in_progress" if verified else "needs_review",
                    "summary": f"{saved['summary']}\n{note}"[:700],
                    "evidence_ids": sorted(set(saved["evidence_ids"]) | {receipt["id"]}),
                    "updated_at": max(timestamp(saved.get("updated_at")), order(receipt)[0]).isoformat()}
    return saved
