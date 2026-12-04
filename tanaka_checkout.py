"""Validate and total Tanaka retail carts against the approved tariff."""

import re
import unicodedata

from pydantic import BaseModel, Field, ValidationError

from black_week import END, START


class RetailLine(BaseModel):
    product: str = Field(description="Nombre exacto de la referencia en la columna Producto / presentación.")
    packs: int = Field(ge=1, le=99, description="Cantidad de paquetes o presentaciones pedida, no unidades dentro del empaque.")
    evidence: str = Field(min_length=4, description="Fragmento textual del cliente que elige este producto en el pedido en curso.")


class RetailCheckout(BaseModel):
    items: list[RetailLine] = Field(min_length=1, max_length=20)
    destination: str = Field(description="Recogida o nombre exacto de la zona de la lista de domicilios.")
    delivery_on_receipt: bool = Field(default=False, description="Solo si el cliente elige pagar el domicilio al recibir.")
    black_week: bool = Field(default=False, description="Solo si corresponde la promoción vigente y las referencias son elegibles.")


MONEY = re.compile(r"\$\s*\d|\b\d[\d.,]*\s*(?:COP|pesos|mil)\b", re.I)
FINAL_TOTAL = re.compile(rf"\b(?:subtotal|total(?:es)?|a pagar)\b[^$\n]{{0,45}}(?:{MONEY.pattern})", re.I)
QUOTE_UNAVAILABLE = "Necesito revisar las referencias del catálogo para darte un total correcto."
PRESENTATION_EXPLANATION = (
    "Me expliqué mal. Me refiero al peso del producto o a cuántas unidades trae el paquete."
)
_UNEXPLAINED_PRESENTATION = re.compile(r"\bpresentacion(?:es)?\b")
_PRESENTATION_DETAILS = re.compile(r"\b(?:gramos?|g|gr|peso|tamano|porciones?|unidades?|paquetes?)\b")
_PRESENTATION_CONFUSION = re.compile(r"\b(?:no (?:entiendo|comprendo)|a que se refiere|que (?:quiere decir|significa))\b")
_PAYMENT_TERMS = re.compile(r"\b(?:pagar|pagaste|comprobante|transferencia|qr|llave bold)\b")
_PAYMENT_COORDINATES = re.compile(
    r"@bold\w*\b|\b(?:llave(?:\s+(?:bold|de pago))?|(?:numero\s+de\s+)?cuenta(?:\s+de\s+ahorros)?(?:\s+bancolombia)?)"
    r"\s*(?::|es\s+)?[\s*_]*(?:@[a-z0-9_][a-z0-9_.-]+|\d{6,})\b"
)
_PAYMENT_INSTRUCTION = re.compile(
    r"\b(?:transfiere|consigna|abona|paga|efectua|realiza)\s+(?:por favor\s+)?"
    r"(?:a\s+la\s+llave|a\s+la\s+cuenta|(?:el\s+)?pago|(?:la\s+)?transferencia|(?:el\s+)?abono|\$?[\d])|"
    r"\b(?:envia\w*|comparte\w*|manda\w*|adjunta\w*)\s+(?:el\s+|tu\s+|un\s+)?"
    r"(?:comprobante|recibo bancario)\b"
)
_KEY_ONLY_REQUEST = re.compile(
    r"(?:(?:por favor|puedes|podrias|me)\s+)*(?:envi\w*|mand\w*|pas\w*|da(?:me|s|r)|regal\w*|compart\w*|cual es)"
    r"\s+(?:la\s+)?llave(?:\s+(?:bold|de pago|para transferir))?(?:\s+por favor)?"
)
_DELIVERY_QUESTION = re.compile(
    r"(?:(?:hola|buenas)[, ]+)?(?:que|cuanto)\s+(?:vale|cuesta|sale)\s+(?:el\s+)?(?:domicilio|envio)"
    r"(?:\s+(?:a|en|para|hasta)\s+([a-z0-9 .-]{2,55}))?"
)


def _normalize(value):
    return " ".join(unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower().split())


def _cop(value):
    return f"${value:,}".replace(",", ".")


def contains_payment_coordinates(reply):
    return bool(_PAYMENT_COORDINATES.search(_normalize(reply)))


def asks_what_presentation_means(text):
    normalized = _normalize(text)
    return bool(_UNEXPLAINED_PRESENTATION.search(normalized) and _PRESENTATION_CONFUSION.search(normalized))


def requests_verified_payment(reply, customer_message):
    """Separate payable totals and collection instructions from payment information."""
    normalized = _normalize(reply)
    if FINAL_TOTAL.search(reply) or _PAYMENT_INSTRUCTION.search(normalized):
        return True
    # A directly requested key can be shared as information on its own.
    key_only = _KEY_ONLY_REQUEST.fullmatch(_normalize(customer_message).strip(" ¿?¡!.,")) and not MONEY.search(reply)
    return not key_only and contains_payment_coordinates(reply)


def _delivery_rates(instruction):
    shipping = instruction.partition("**Valor del domicilio en Cali:**")[2].split("\n\n", 1)[0]
    return dict(re.findall(r"\* \*\*([^*\n]+):\*\* \$([\d.]+)", shipping))


def delivery_only_reply(text, instruction):
    """Give the shipping tariff independently of a cart or payment."""
    question = _DELIVERY_QUESTION.fullmatch(_normalize(text).strip(" ¿?¡!.,"))
    if not question:
        return ""
    rates = _delivery_rates(instruction)
    zone = (question[1] or "").strip()
    city_rate = rates.get("Cali ciudad")
    if zone == "ciudad melendez" and city_rate:
        return f"La tarifa general de Cali es ${city_rate}. ¿Me confirmas el conjunto o sector de la dirección en Ciudad Meléndez para decirte si aplica?"
    if zone in {"cali", "santiago de cali"} and city_rate:
        return f"El domicilio en Cali ciudad vale ${city_rate}. ¿En qué barrio sería?"
    for name, rate in rates.items():
        if zone and zone in re.split(r" / | y ", _normalize(name)):
            return f"El domicilio para esa zona vale ${rate} COP."
    return "¿En qué ciudad y barrio necesitas el domicilio?" if not zone else ""


def validated_quote(draft, instruction, customer_text, now):
    """Return a verified itemized quote, or no result when evidence is incomplete."""
    return quote_and_clarification(draft, instruction, customer_text, now)[0]


def order_customer_text(history, current_text):
    """Use the already loaded order history without reusing evidence from a closed case."""
    start = max(
        (i + 1 for i, row in enumerate(history)
         if row.get("role") == "system" and str(row.get("content") or "").startswith("RESOLVED:")),
        default=0,
    )
    messages = [str(row.get("content") or "") for row in history[start:] if row.get("role") == "user"]
    return "\n".join([*messages, current_text])


def safe_quote_clarification(suggestion, fallback, history):
    """Allow an explanation while keeping all unverified payment details out of the reply."""
    suggestion = suggestion.strip() if isinstance(suggestion, str) else ""
    normalized = _normalize(suggestion)
    if (not suggestion or len(suggestion) > 360 or MONEY.search(suggestion)
            or _PAYMENT_TERMS.search(normalized) or requests_verified_payment(suggestion, "")
            or (_UNEXPLAINED_PRESENTATION.search(normalized) and not _PRESENTATION_DETAILS.search(normalized))):
        suggestion = fallback
    last_reply = next((str(row.get("content") or "") for row in reversed(history)
                       if row.get("role") == "model" and not str(row.get("content") or "").startswith("[Archivo")), "")
    if _normalize(suggestion).strip(" ¿?¡!.,") == _normalize(last_reply).strip(" ¿?¡!.,"):
        return PRESENTATION_EXPLANATION
    return suggestion


def quote_and_clarification(draft, instruction, customer_text, now):
    """Build the approved quote or identify the next detail needed to do so."""
    try:
        checkout = RetailCheckout.model_validate(draft)
    except ValidationError as error:
        if any(item["loc"] == ("destination",) for item in error.errors()):
            return None, "¿Me confirmas la zona de entrega o si prefieres recoger en la sede?"
        return None, QUOTE_UNAVAILABLE
    tariff = {name: (category, price) for category, name, price in re.findall(
        r"^\|\s*([^|\n]+?)\s*\|\s*([^|\n]+?)\s*\|\s*\$([\d.]+)\s*\|[^|\n]+\|",
        instruction.split("### Maquila por mayor", 1)[0],
        re.M,
    )}
    rates = _delivery_rates(instruction)
    delivery = 0 if checkout.destination == "Recogida" else rates.get(checkout.destination)
    if delivery is None:
        return None, "¿Me confirmas la zona de entrega para calcular el domicilio?"
    delivery = int(str(delivery).replace(".", ""))
    evidence_text = _normalize(customer_text)
    lines, selected, subtotal = [], set(), 0
    eligible_for_discount = checkout.black_week and START <= now < END
    for item in checkout.items:
        row = tariff.get(item.product)
        marker = _normalize(item.product).split(maxsplit=1)[0].rstrip(":")
        evidence = _normalize(item.evidence)
        if (not row or not evidence or evidence not in evidence_text or item.product in selected
                or marker not in evidence and not (marker == "fitbono" and "pandebono" in evidence)):
            return None, QUOTE_UNAVAILABLE
        selected.add(item.product)
        category, price = row
        eligible_for_discount = eligible_for_discount and category != "COMBOS" and "combo" not in item.product.lower()
        line_total = item.packs * int(price.replace(".", ""))
        subtotal += line_total
        lines.append(f"• {item.packs} × {item.product} — {_cop(line_total)}")
    discount = 0
    if eligible_for_discount:
        percentage = 25 if subtotal >= 180000 else 20 if subtotal >= 120000 else 15 if subtotal >= 70000 else 0
        discount = subtotal * percentage // 100
    lines.append(f"Subtotal de productos: {_cop(subtotal)}")
    if discount:
        lines.append(f"Descuento Black Week — −{_cop(discount)}")
    if delivery:
        lines.append(f"Domicilio — {_cop(delivery)}")
    lines.append(f"Total: {_cop(subtotal - discount + delivery)} COP")
    if delivery and checkout.delivery_on_receipt:
        lines.append(f"Productos — {_cop(subtotal - discount)} a pagar ahora. Domicilio al recibir.")
    return "\n".join(lines), ""
