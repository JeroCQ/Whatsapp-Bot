"""Extract customer-supplied checkout facts from verified conversation turns."""

import re
import unicodedata


_REQUEST = re.compile(r"\b(?:me (?:regalas|compartes|envias|pasas|das|confirmas|indicas)|"
                      r"(?:comparteme|enviame|confirma|regalame|necesito)|cual(?:es)? (?:es|son))\b")
_FIELDS = {"Nombre": r"\bnombre\b", "Dirección": r"\bdireccion\b", "Teléfono": r"\b(?:telefono|celular|numero de contacto)\b"}
_ADDRESS = re.compile(r"^(?:(?:cra|cr|carrera|calle|cl|avenida|av|transversal|tv|diagonal|dg)\.?\s+\d|"
                      r"(?:manzana|mz|lote)\s+[a-z0-9]).*\d", re.I)
_PHONE = re.compile(r"^\+?\d[\d .()-]{7,17}\d$")
_NAME = re.compile(r"^[^\W\d_]+(?:[ '-][^\W\d_]+){0,3}$", re.UNICODE)
_NOT_NAME = re.compile(r"\b(?:hola|si|no|listo|vale|gracias|pago|efectivo|transfiero|pedido|luego|"
                       r"buenas|buenos|dias|tardes|noches|porfa|correcto|mejor|perdon|ok|claro|"
                       r"direccion|nombre|barrio|recogida|conjunto|casa|apartamento)\b")
_PAYMENT_CHOICE = re.compile(r"\b(?:medio|metodo|forma) de pago\b|\btransferencia\b.*\befectivo\b|"
                             r"\befectivo\b.*\btransferencia\b")
_CASH = re.compile(r"(?:en )?efectivo(?: contra ?entrega)?|contra ?entrega")


def _fold(text):
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().strip(" ¿?¡!.,")


def contextual_checkout_facts(messages: list[dict]) -> dict[str, dict]:
    """Tie plain replies to the advisor or bot's most recent data request."""
    pending, facts = set(), {}
    asking_payment = cash_at_delivery = False
    for row in sorted(messages, key=lambda item: item.get("id") or 0):
        raw, role = str(row.get("content") or "").strip(), row.get("role")
        metadata = row.get("metadata") or {}
        if role == "system" and metadata.get("source") == "crm_reset":
            pending, facts, asking_payment, cash_at_delivery = set(), {}, False, False
        elif role in {"asesor", "model"} and raw:
            if role == "asesor" and metadata.get("delivery_status") not in {"accepted", "sent", "delivered", "read"}:
                continue
            normalized = _fold(raw)
            pending = {field for field, pattern in _FIELDS.items() if re.search(pattern, normalized)} if _REQUEST.search(normalized) else set()
            asking_payment = bool(_PAYMENT_CHOICE.search(normalized))
            cash_at_delivery = bool(re.search(r"\bcontra ?entrega\b", normalized))
        elif role == "user" and raw:
            at = row.get("created_at")
            evidence = {"message_id": row.get("id"), "at": at.isoformat() if hasattr(at, "isoformat") else at}
            for line in raw.splitlines():
                value = line.strip(" .,")
                field = None
                if asking_payment and _CASH.fullmatch(_fold(value)):
                    at_delivery = cash_at_delivery or "contra" in _fold(value)
                    facts["Pago"] = {"value": "efectivo contraentrega" if at_delivery else "efectivo",
                                     **evidence}
                    asking_payment = False
                elif "Dirección" in pending and _ADDRESS.match(value) and len(value) <= 100:
                    field = "Dirección"
                elif "Teléfono" in pending and _PHONE.fullmatch(value) and 8 <= len(re.sub(r"\D", "", value)) <= 15:
                    field = "Teléfono"
                elif "Nombre" in pending and len(value) <= 65 and value[:1].isupper() and _NAME.fullmatch(value) and not _NOT_NAME.search(_fold(value)):
                    field = "Nombre"
                if field:
                    facts[field] = {"value": value, **evidence}
                    pending.remove(field)
    return facts


def checkout_data_with_facts(data: dict, facts: dict) -> dict:
    if not facts:
        return data
    merged = dict(data)
    evidence = dict(data.get("_checkout_evidence") or {})
    for field, fact in facts.items():
        old_id = (evidence.get(field) or {}).get("message_id") or 0
        if (fact.get("message_id") or 0) >= old_id:
            merged[field] = fact["value"]
            evidence[field] = {key: fact[key] for key in ("message_id", "at")}
    merged["_checkout_evidence"] = evidence
    return merged
