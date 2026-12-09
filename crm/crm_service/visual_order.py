"""Recover a draft selection from a customer's caption and a catalog match."""

import re
import unicodedata


_QUANTITIES = dict(zip("un una uno dos tres cuatro cinco seis siete ocho nueve diez".split(),
                       (1, 1, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10)))
_COUNT = r"(?P<count>[1-9][0-9]{0,2}|" + "|".join(_QUANTITIES) + r")"
_CHOOSE = r"(?:quiero|me llevo|dame|mandame|enviame|ponme|agregame)"
_REFERENCE = r"(?:\s+(?:paquetes?|cajas?|unidades?))?\s+de\s+(?:estos?|estas?|esos?|esas?|los de la foto|las de la foto)"
_SELECTION = re.compile(rf"(?:(?:{_CHOOSE})\s+)?{_COUNT}{_REFERENCE}|(?:{_CHOOSE})\s+(?P<direct>[1-9][0-9]{{0,2}})")


def visual_order_line(message: dict) -> str:
    """Use positive, explicit quantity evidence. A photo alone is not an order."""
    if message.get("role") != "user":
        return ""
    photo = (message.get("metadata") or {}).get("photo_triage") or {}
    product = photo.get("product_name")
    if photo.get("kind") != "known_product" or not isinstance(product, str):
        return ""
    if not re.fullmatch(r"[\w][\w .,/×%()'’\-]{1,119}", product):
        return ""
    caption = str(message.get("content") or "").removeprefix("[Archivo/image]").strip()
    caption = unicodedata.normalize("NFKD", caption.lower()).encode("ascii", "ignore").decode()
    if "?" in caption:
        return ""
    match = _SELECTION.fullmatch(caption.strip(" .!").removesuffix(", por favor").removesuffix(" por favor"))
    if not match:
        return ""
    count = match["count"] or match["direct"]
    quantity = int(count) if count.isdigit() else _QUANTITIES[count]
    return f"{quantity} × {product}"
