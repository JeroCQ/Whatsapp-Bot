"""Operational handoff after receipt collection, independent of brand and model."""

import re

DELIVERY_LABELS = {
    "Nombre": "tu nombre completo",
    "Teléfono": "el teléfono de contacto",
    "Ciudad": "la ciudad",
    "Barrio": "el barrio",
    "Dirección": "la dirección exacta",
}
ACKNOWLEDGEMENT = "Recibí el comprobante. El equipo debe revisar el abono."
COLLECTION = re.compile(r"Para completar los datos del pedido, ¿me compartes ([^?]+)\?")


def remaining_delivery_fields(fields, known, phone):
    if not isinstance(fields, (list, tuple)):
        return ()
    return tuple(field for field in DELIVERY_LABELS if field in fields and not known.get(field)
                 and (field != "Teléfono" or not re.fullmatch(r"\+?\d{8,15}", str(phone))))


def last_receipt_collection(history, receipt_id):
    if type(receipt_id) is not int:
        return ()
    for row in reversed(history):
        identity = row.get("id")
        if type(identity) is int and identity <= receipt_id:
            break
        role, meta = row.get("role"), row.get("metadata") or {}
        if role == "asesor" or (role == "system" and meta.get("source") in {"crm_handoff", "crm_close", "crm_reset"}):
            return ()
        if role != "model" or str(meta.get("source_event_id") or "").startswith("payment-notice-"):
            continue
        match = COLLECTION.search(str(row.get("content") or ""))
        if match:
            return tuple(field for field, label in DELIVERY_LABELS.items() if label in match[1])
        return ()
    return ()
