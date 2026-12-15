"""Validate and total Tanaka retail carts against the approved tariff."""

from datetime import timedelta
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from black_week import END, START
from crm.crm_service.visual_order import visual_order_line
from follow_up_policy import parse_timestamp
from webhook_utils import is_simple_greeting


class RetailLine(BaseModel):
    product: str = Field(description="Nombre exacto de la referencia en la columna Producto / presentación.")
    packs: int = Field(ge=1, le=99, description="Cantidad de paquetes o presentaciones pedida, no unidades dentro del empaque.")
    evidence: str = Field(min_length=4, description="Fragmento textual del cliente que elige este producto en el pedido en curso.")


class RetailCheckout(BaseModel):
    items: list[RetailLine] = Field(min_length=1, max_length=20)
    destination: str = Field(description="Recogida o nombre exacto de la zona de la lista de domicilios.")
    delivery_on_receipt: bool = Field(default=False, description="Solo si el cliente elige pagar el domicilio al recibir.")
    black_week: bool = Field(default=False, description="Solo si corresponde la promoción vigente y las referencias son elegibles.")


class _SnapshotItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    product: str = Field(min_length=1, max_length=300)
    packs: int = Field(ge=1, le=99)


class _CheckoutSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    selection_confidence: Literal["verified"]
    anchor_id: int = Field(gt=0)
    anchor_at: str
    items: list[_SnapshotItem] = Field(min_length=1, max_length=20)
    destination: str = Field(min_length=1, max_length=120)
    delivery_on_receipt: bool
    black_week: bool


MONEY = re.compile(r"\$\s*\d|\b\d[\d.,]*\s*(?:COP|pesos|mil)\b", re.I)
FINAL_TOTAL = re.compile(rf"\b(?:subtotal|total(?:es)?|a pagar)\b[^$\n]{{0,45}}(?:{MONEY.pattern})", re.I)
QUOTE_UNAVAILABLE = "¿Qué productos quieres incluir en el pedido para darte el total?"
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
    r"(?:(?:hola|buenas)[, ]+)?(?:(?:que|cuanto|a como)\s+(?:valen?|cuestan?|salen?|es|son)\s+|"
    r"cual es (?:el costo|el valor|el precio) (?:del |de los )?)(?:(?:el|los)\s+)?(?:domicilios?|envios?)"
    r"(?:\s+(?:a|en|para|hasta)\s+([a-z0-9 .-]{2,55}))?"
)
_DELIVERY_LOCATION_QUESTION = re.compile(r"\b(?:en que|que|cual es (?:tu|el)|confirmas (?:tu|el))\s+(?:barrio|ciudad|zona)\b")
_DELIVERY_CONTEXT = re.compile(r"\b(?:domicilio|envio|entrega)\b")
_STREET_ADDRESS = re.compile(r"^(?:calle|cl|carrera|cra|cr|diagonal|dg|transversal|tv|avenida|av)\.?\s+\d")
_ORDER_TOTAL_QUESTION = re.compile(
    r"(?:(?:por favor|oye)[ ,]+)?(?:cuanto(?:\s+(?:es|e|seria|queda|pago|debo|te pago|"
    r"debo pagar|tengo que pagar|te transfiero|me sale))*\s*(?:todo|en total|el total)?|"
    r"(?:cual es )?(?:el )?total(?: (?:a pagar|de mi pedido|del pedido))?|"
    r"(?:el )?domicilio (?:viene |esta |va )?incluido)(?:[ ,]+por favor)?"
)
_FITBONOS = re.compile(r"\b(?:fit\s*bonos?|pandebonos?)\b")
_RED_VELVET = re.compile(r"\bred velvet\b")
_FIT_LABEL = re.compile(r"(?:(?:el|los|un|1)\s+)?(?:paquete de\s+)?(?:fit\s*bonos?|pandebonos?)\s*(?:por |de |x\s*)?(?:10|20)\s*(?:und\w*|unidades?)?")
_VELVET_LABEL = re.compile(r"(?:(?:la|una|1)\s+)?(?:torta (?:de )?)?red velvet(?: (?:personal|individual|de 150\s*(?:g|gr|gramos)))?")
_FIT_SIZE = re.compile(r"(?:\bx\s*|\bpor\s+|\bde\s+|\b)(10|20)\s*(?:(?:und\w*|unidades?)\b|$)")
_FIT_UNITS = re.compile(r"\b(10|20)\s+(?:fit\s*bonos?|pandebonos?)\b")
_SIZE_ANSWER = re.compile(r"(?:(?:por|el de|la de|de)\s+)?(10|20)(?:\s+unidades?)?(?:\s+(?:s|porfa|por favor|gracias|prefiero\b.*))?")
_SELECTION = re.compile(r"\b(?:quiero|quisiera|llevo|agrega\w*|incluye\w*|quiero pedir|me gustaria pedir|envia\w*)\b")
_NOT_SELECTED = re.compile(r"\b(?:no (?:quiero|incluyas)|quita\w*|cancela\w*|en vez de|en lugar de)\b|^\s*sin\b")
_CUSTOM_ORDER = re.compile(r"\b(?:grande|personaliz\w*|\d+\s*(?:personas|porciones))\b")
_FIT_PACK_COUNT = re.compile(r"\b(\d{1,2}|un|una|dos|tres)\s+(?:paquetes?|cajas?)\s+de\s+(?:fit\s*bonos?|pandebonos?)\b")
_VELVET_COUNT = re.compile(r"\b(\d{1,2}|un|una|dos|tres)\s+(?:tortas?\s+(?:de\s+)?)?red velvet\b")
_RECAP = re.compile(
    r"\b(?:ya (?:quedaron elegidos|tengo anotad[oa]s?|tenemos anotad[oa]s?)|anotad[oa]|"
    r"tu pedido (?:incluye|queda con)|el pedido (?:incluye|queda con)|ya tengo claro que quieres)\s+(.+)", re.I,
)
_CHECKOUT_ACK = re.compile(r"(?:si|ok(?:ay)?|listo|vale|dale|perfecto|entendido|de acuerdo|(?:muchas )?gracias|si gracias)")
_DELIVERY_PAY_AT_DOOR = re.compile(
    r"\b(?:pago|pagar|pagaria)\s+(?:el\s+)?(?:domicilio|envio)\s+(?:al\s+recibir|contraentrega)\b"
)
_CHECKOUT_TERMINAL = re.compile(
    r"\b(?:pago (?:confirmado|recibido|verificado)|pedido (?:confirmado|entregado|cancelado|anulado)|"
    r"(?:pago|pedido) (?:quedo|fue|esta) (?:confirmado|recibido|verificado|entregado|cancelado|anulado))\b"
)
_CHECKOUT_EDIT = re.compile(
    r"\b(?:otro pedido|(?:un )?nuevo pedido|agreg\w*|anad\w*|quit\w*|retira\w*|"
    r"cancela\w*|anula\w*|cambi\w*|reemplaz\w*|sustitu\w*|en vez de|en lugar de|"
    r"ya no (?:lo |la |los |las )?(?:quiero|llevo|necesito)|no (?:voy a comprar|quiero comprar))\b"
)
_BENIGN_ORDER_QUESTION = re.compile(
    r"(?:(?:hola|oye|por favor)[ ,]+)?(?:"
    r"como (?:se )?(?:prepar\w*|calent\w*|cocin\w*|conserv\w*|guard\w*|recalent\w*)|"
    r"(?:que|cuales son los) ingredientes|que (?:contiene|contienen|lleva|llevan)|"
    r"(?:cuanto tiempo|cuantos dias) (?:dura|duran|se conserva|se conservan)|"
    r"(?:donde|en que parte) (?:esta|estan|quedan|queda)|(?:cual es )?(?:su|el) horario|"
    r"(?:a que hora|que horario) (?:abren|cierran|atienden)|(?:la )?ubicacion (?:de la )?sede)\b"
)
_CHECKOUT_INFORMATION = re.compile(r"\b(?:saber|entender|consultar|conocer|preguntar|ver)\b")
_DELIVERY_ONLY = re.compile(r"(?:(?:prefiero|quiero|mejor) )?(?:(?:con|a) )?(?:domicilio|envio)")
_ORDER_OFFER = re.compile(r"\b(?:quieres|prefieres|te gustaria|te interesa|agrego|anado|incluyo|sumo|cambio|pongo|separo)\b")
_ORDER_BOUNDARY = re.compile(
    r"\b(?:cancela(?:me|r)? (?:el|mi) pedido|ya no quiero (?:el|mi) pedido|"
    r"(?:quiero|voy a|quisiera|necesito) (?:(?:armar|hacer) )?(?:otro|un nuevo) pedido)\b"
)
_SNAPSHOT_MAX_AGE = timedelta(hours=24)


def _normalize(value):
    return " ".join(unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower().split())


def _cop(value):
    return f"${value:,}".replace(",", ".")


def contains_payment_coordinates(reply):
    return bool(_PAYMENT_COORDINATES.search(_normalize(reply)))


def asks_what_presentation_means(text):
    normalized = _normalize(text)
    return bool(_UNEXPLAINED_PRESENTATION.search(normalized) and _PRESENTATION_CONFUSION.search(normalized))


def asks_order_total(text):
    return bool(_ORDER_TOTAL_QUESTION.fullmatch(_normalize(text).strip(" ¿?¡!.,")))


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


def _delivery_lines(text):
    return [line for raw in text.splitlines() if (line := _normalize(raw).strip(" ¿?¡!.,"))
            and not is_simple_greeting(line)]


def _informational_zone(lines, rates):
    """Accept location and address lines, leaving other requests to the normal flow."""
    zones = set()
    for line in lines:
        if _STREET_ADDRESS.match(line):
            continue
        place = re.sub(r"^(?:en |para |(?:mi |el )?barrio(?: es|:)? )", "", line)
        zone = place if place in {"cali", "santiago de cali", "ciudad melendez"} else _find_delivery_zone(line, rates)
        if not zone or zone == "Recogida":
            return None
        zones.add(zone)
    return next(iter(zones), "") if len(zones) <= 1 else None


def _delivery_tariff_reply(zone, rates):
    zone = _normalize(zone)
    city_rate = rates.get("Cali ciudad")
    if zone == "ciudad melendez" and city_rate:
        return f"La tarifa general de Cali es ${city_rate}. ¿Me confirmas el conjunto o sector de la dirección en Ciudad Meléndez para decirte si aplica?"
    if zone in {"cali", "santiago de cali"} and city_rate:
        return f"El domicilio en Cali ciudad vale ${city_rate}. ¿En qué barrio sería?"
    canonical = _find_delivery_zone(zone, rates) if zone else None
    if canonical in rates:
        return f"El domicilio para esa zona vale ${rates[canonical]} COP."
    return "¿En qué ciudad y barrio necesitas el domicilio?" if not zone else ""


def delivery_only_reply(text, instruction, *, history=(), known_zone=""):
    """Answer a shipping-only question or its location reply without opening checkout."""
    rates = _delivery_rates(instruction)
    lines = _delivery_lines(text)
    question = _DELIVERY_QUESTION.fullmatch(lines[0]) if lines else None
    if question:
        zone = _informational_zone(lines[1:], rates)
        if zone is None or (zone and question[1]):
            return ""
        fallback = known_zone if known_zone and known_zone != "Recogida" else ""
        return _delivery_tariff_reply((question[1] or "").strip() or zone or fallback, rates)

    zone = _informational_zone(lines, rates)
    if zone is None or (not lines and not re.fullmatch(r"[?!¿¡\s]+", text)):
        return ""
    for row in reversed(history[-8:]):
        content = str(row.get("content") or "")
        if row.get("role") in {"model", "asesor"}:
            prompt = _normalize(content)
            if _DELIVERY_LOCATION_QUESTION.search(prompt) and _DELIVERY_CONTEXT.search(prompt):
                return _delivery_tariff_reply(zone, rates)
            return ""
        if row.get("role") != "user" or content.strip() == text.strip():
            continue
        prior = _delivery_lines(content)
        question = _DELIVERY_QUESTION.fullmatch(prior[0]) if prior else None
        if question:
            earlier_zone = _informational_zone(prior[1:], rates)
            if earlier_zone is None:
                return ""
            return _delivery_tariff_reply(zone or earlier_zone or (question[1] or "").strip(), rates)
        earlier_zone = _informational_zone(prior, rates)
        if earlier_zone is None:
            return ""
        zone = zone or earlier_zone
    return ""


def validated_quote(draft, instruction, customer_text, now):
    """Return a verified itemized quote, or no result when evidence is incomplete."""
    return quote_and_clarification(draft, instruction, customer_text, now)[0]


def active_order_history(history):
    """A control return can resume the same order. A reset or a new order cannot."""
    start = max(
        (i + 1 for i, row in enumerate(history)
         if (row.get("role") == "system" and str(row.get("content") or "").startswith(("RESET:", "RESOLVED:"))
             and not str(row.get("content") or "").startswith("RESOLVED: CRM case closed; AI control restored"))
         or (row.get("role") == "user" and _ORDER_BOUNDARY.match(_normalize(str(row.get("content") or ""))))),
        default=0,
    )
    return history[start:]


def order_customer_text(history, current_text):
    messages = [str(row.get("content") or "") for row in active_order_history(history) if row.get("role") == "user"]
    return "\n".join([*messages, current_text])


def selected_delivery_zone(customer_text, instruction):
    """Match a stated delivery zone or pickup to an existing tariff entry."""
    return _find_delivery_zone(customer_text, _delivery_rates(instruction))


def _find_delivery_zone(customer_text, rates):
    aliases = {alias: name for name in rates for alias in re.split(r" / | y ", _normalize(name))}
    aliases.update({_normalize(name): name for name in rates})
    aliases["valle del lili"] = aliases.get("valle de lili")
    for name in ("gran colombia", "la gran colombia"):
        aliases[name] = aliases.get("cali ciudad")
    for value in reversed(customer_text.splitlines()):
        text = _normalize(value).strip(" ¿?¡!.,")
        if re.fullmatch(r"(?:prefiero |quiero |voy a |para |mejor )?(?:recoger(?: en la sede)?|recogida)", text):
            return "Recogida"
        zone = re.sub(r"^(?:(?:ahora|mejor) (?:a|en|para) |en |para |domicilio (?:a|en|para) |(?:mi |el )?barrio (?:es |: ?))", "", text)
        if aliases.get(zone):
            return aliases[zone]
        if (text.startswith(("ahora a ", "mejor para ", "domicilio a ", "domicilio en "))
                or zone in {"bogota", "medellin", "barranquilla"}):
            return None
    return ""


def _retail_family(text):
    if _FITBONOS.search(text) and not _RED_VELVET.search(text):
        return "fitbonos"
    if _RED_VELVET.search(text) and not _FITBONOS.search(text):
        return "red velvet"
    return ""


def _canonical_product(value, tariff):
    normalized = _normalize(value)
    exact = next((name for name in tariff if _normalize(name) == normalized), None)
    if exact:
        return exact
    if _CUSTOM_ORDER.search(normalized):
        return None
    family = _retail_family(normalized)
    if family == "fitbonos" and (_FIT_LABEL.fullmatch(normalized) or _FIT_UNITS.fullmatch(normalized)):
        sizes = {match[1] for match in _FIT_SIZE.finditer(normalized)} | {match[1] for match in _FIT_UNITS.finditer(normalized)}
        if len(sizes) == 1:
            size = next(iter(sizes))
            return next((name for name in tariff if _normalize(name).startswith("fitbono:")
                         and re.search(rf"\bx\s*{size}\s*und\b", _normalize(name))), None)
    if family == "red velvet" and _VELVET_LABEL.fullmatch(normalized):
        return next((name for name in tariff if _normalize(name) == "red velvet"), None)
    return None


def _fitbonos_choice(history):
    """A standalone pack size must directly answer a FitBonos size prompt."""
    previous = ""
    size = None
    for row in history:
        text = _normalize(str(row.get("content") or "")).strip(" ¿?¡!.,")
        if row.get("role") in {"model", "asesor"}:
            previous = text if (row.get("metadata") or {}).get("delivery_status") not in {"failed", "unknown", "cancelled"} else ""
        elif row.get("role") == "user":
            offered = (_retail_family(previous) == "fitbonos" and bool(re.search(r"\b(?:prefieres|quieres|gustaria|cual|paquete)\b", previous))
                       and bool(_FIT_SIZE.search(previous)))
            answer = _SIZE_ANSWER.fullmatch(text) if offered else None
            direct_sizes = ({match[1] for match in _FIT_SIZE.finditer(text)} | {match[1] for match in _FIT_UNITS.finditer(text)}
                            if _retail_family(text) == "fitbonos" else set())
            if _NOT_SELECTED.search(text) and (_FITBONOS.search(text) or offered):
                size = ""
            elif answer and re.search(rf"\b{answer[1]}\b", previous):
                size = answer[1]
            elif len(direct_sizes) == 1 and (_SELECTION.search(text) or not "?" in str(row.get("content") or "")):
                size = next(iter(direct_sizes))
            previous = ""
    return size


def _recap_items(recap, tariff):
    match = _RECAP.search(recap)
    if not match:
        return []
    listed = re.split(r"[.\n!?]|\bpara (?:entrega|domicilio|recogida)\b", match[1], maxsplit=1, flags=re.I)[0]
    parts = re.split(r",\s*|\s+y\s+(?=(?:la |el |los |las |un |una |\d))", listed, flags=re.I)
    names = [_canonical_product(part, tariff) for part in parts]
    if not names or None in names or len(set(names)) != len(names) or any(not _retail_family(_normalize(name)) for name in names):
        return []
    return [{"product": part, "packs": 1, "evidence": "selección por turnos"} for part in parts]


def _recap_covers_selections(items, customer_text, tariff, fit_size):
    """A recap can recover formatting, but cannot drop another ordered item."""
    families = {_retail_family(_normalize(item["product"])) for item in items}
    if fit_size and "fitbonos" not in families:
        return False
    selected_lines = [_normalize(line) for line in customer_text.splitlines()
                      if _SELECTION.search(_normalize(line)) and not _NOT_SELECTED.search(_normalize(line))]
    if "red velvet" not in families and any(_RED_VELVET.search(line) for line in selected_lines):
        return False
    other_markers = {re.escape(_normalize(name).split()[0].rstrip(":")) for name in tariff
                     if not _retail_family(_normalize(name))}
    return not any(re.search(rf"\b(?:{'|'.join(sorted(other_markers))})s?\b", line) for line in selected_lines)


def selected_bold_transfer(customer_text):
    for value in reversed(customer_text.splitlines()):
        text = _normalize(value).strip(" ¿?¡!.,")
        if re.search(r"\b(?:bancolombia|contraentrega|efectivo|link|datafono)\b", text):
            return False
        if _KEY_ONLY_REQUEST.fullmatch(text) or re.search(
            r"\b(?:(?:voy a|quiero|prefiero) pagar|pago|pagaria) (?:con |por )?transferencia\b", text,
        ):
            return True
    return False


def safe_quote_clarification(suggestion, fallback, history, *, explain_presentation=False):
    """Allow an explanation while keeping all unverified payment details out of the reply."""
    suggestion = suggestion.strip() if isinstance(suggestion, str) else ""
    normalized = _normalize(suggestion)
    if (not suggestion or len(suggestion) > 360 or MONEY.search(suggestion)
            or _PAYMENT_TERMS.search(normalized) or requests_verified_payment(suggestion, "")
            or ("?" not in suggestion and not (explain_presentation and _PRESENTATION_DETAILS.search(normalized)))
            or re.search(r"\b(?:referencias?|sku|codigo)\b", normalized)
            or (_UNEXPLAINED_PRESENTATION.search(normalized) and not _PRESENTATION_DETAILS.search(normalized))):
        suggestion = fallback
    last_reply = next((str(row.get("content") or "") for row in reversed(history)
                       if row.get("role") == "model" and not str(row.get("content") or "").startswith("[Archivo")), "")
    if suggestion != fallback and _normalize(suggestion).strip(" ¿?¡!.,") == _normalize(last_reply).strip(" ¿?¡!.,"):
        return fallback
    return suggestion


def quote_and_clarification(draft, instruction, customer_text, now, *, history=(), recap=""):
    quote, clarification, _ = quote_with_snapshot(draft, instruction, customer_text, now, history=history, recap=recap)
    return quote, clarification


def _retail_tariff(instruction):
    return {name: (category, price) for category, name, price in re.findall(
        r"^\|\s*([^|\n]+?)\s*\|\s*([^|\n]+?)\s*\|\s*\$([\d.]+)\s*\|[^|\n]+\|",
        instruction.split("### Maquila por mayor", 1)[0],
        re.M,
    )}


def _delivery_selection(destination, rates):
    normalized = _normalize(destination)
    if normalized == "recogida":
        return "Recogida", 0
    matched = next(((zone, rate) for zone, rate in rates.items() if normalized == _normalize(zone)
                    or normalized in re.split(r" / | y ", _normalize(zone))), None)
    return (matched[0], int(matched[1].replace(".", ""))) if matched else (None, None)


def _format_quote(items, tariff, delivery, delivery_on_receipt, black_week, now):
    lines, subtotal = [], 0
    eligible = black_week and START <= now < END
    for item in items:
        category, price = tariff[item.product]
        product = _normalize(item.product)
        eligible = eligible and category != "COMBOS" and "combo" not in product
        size = _FIT_SIZE.search(product) if product.startswith("fitbono:") else None
        label = (f"FitBonos (paquete de {size[1]})" if size else "Red Velvet individual"
                 if product == "red velvet" else item.product)
        line_total = item.packs * int(price.replace(".", ""))
        subtotal += line_total
        lines.append(f"• {item.packs} × {label} — {_cop(line_total)}")
    percentage = (25 if subtotal >= 180000 else 20 if subtotal >= 120000 else 15 if subtotal >= 70000 else 0) if eligible else 0
    discount = subtotal * percentage // 100
    lines.append(f"Subtotal de productos: {_cop(subtotal)}")
    if discount:
        lines.append(f"Descuento Black Week — −{_cop(discount)}")
    if delivery:
        lines.append(f"Domicilio — {_cop(delivery)}")
    lines.append(f"Total: {_cop(subtotal - discount + delivery)} COP")
    if delivery and delivery_on_receipt:
        lines.append(f"Productos — {_cop(subtotal - discount)} a pagar ahora. Domicilio al recibir.")
    return "\n".join(lines)


def _last_inbound(history):
    return next((row for row in reversed(history) if row.get("role") == "user"), None)


def _named_item_was_removed(marker, customer_text):
    qualifiers = r"(?:(?:el|la|los|las|un|una|unos|unas|mi|mis|dos|tres|\d+|paquete|caja|de)\s+){0,4}"
    choice = re.compile(
        rf"\b(?:(?P<remove>no (?:quiero|llevo|incluyas)|quita\w*|saca\w*|retira\w*|sin)|"
        rf"(?P<add>quiero|llevo|agrega\w*|anad\w*|incluy\w*|me quedo con))\s+"
        rf"{qualifiers}{re.escape(marker)}(?:s|es)?\b"
    )
    decisions = [match for line in customer_text.splitlines() for match in choice.finditer(_normalize(line))]
    return bool(decisions and decisions[-1].lastgroup == "remove")


def _mint_checkout_snapshot(items, destination, checkout, instruction, history, now, current_text):
    anchor = _last_inbound(history)
    if not anchor or type(anchor.get("id")) is not int or anchor["id"] <= 0:
        return None
    at = parse_timestamp(anchor.get("created_at"))
    if not at or not at <= now < at + _SNAPSHOT_MAX_AGE:
        return None
    if current_text is not None and _normalize(str(anchor.get("content") or "")) != _normalize(current_text):
        return None
    evidence = "\n".join(str(row.get("content") or "") for row in history if row.get("role") == "user")
    if (selected_delivery_zone(evidence, instruction) != destination
            or (checkout.delivery_on_receipt and not _DELIVERY_PAY_AT_DOOR.search(_normalize(evidence)))):
        return None
    return _CheckoutSnapshot(
        version=1, selection_confidence="verified", items=items, destination=destination,
        anchor_id=anchor["id"], anchor_at=at.isoformat(), delivery_on_receipt=checkout.delivery_on_receipt,
        black_week=checkout.black_week,
    ).model_dump()


def _is_benign_order_question(text):
    return bool(_BENIGN_ORDER_QUESTION.match(text) and not _CHECKOUT_EDIT.search(text)
                and not _NOT_SELECTED.search(text) and not MONEY.search(text)
                and not _PAYMENT_TERMS.search(text) and not _CHECKOUT_TERMINAL.search(text))


def checkout_snapshot_was_changed(snapshot, instruction, *, history=(), current_text=None):
    """Recognize explicit changes without treating missing history as a new order."""
    try:
        value = _CheckoutSnapshot.model_validate(snapshot)
    except ValidationError:
        return snapshot is not None
    rates = _delivery_rates(instruction)
    product_words = {_normalize(name).split()[0].rstrip(":") for name in _retail_tariff(instruction)}

    def changes_order(content):
        text = _normalize(str(content or "")).strip(" ¿?¡!.,")
        zone = _find_delivery_zone(text, rates)
        selection = _SELECTION.search(text)
        selects_items = bool(selection and (not selection[0].startswith("envia") or product_words.intersection(re.findall(r"\w+", text))))
        return (zone is None or bool(zone and zone != value.destination)
                or bool(value.destination == "Recogida" and _DELIVERY_ONLY.fullmatch(text))
                or bool(_CHECKOUT_EDIT.search(text) or _NOT_SELECTED.search(text) or _CHECKOUT_TERMINAL.search(text))
                or bool(selects_items and not (_is_benign_order_question(text) or _CHECKOUT_INFORMATION.search(text))))

    active = active_order_history(history)
    if len(active) < len(history) and any(row.get("id") == value.anchor_id for row in history[:len(history) - len(active)]):
        return True
    for row in active:
        if type(row.get("id")) is not int or row["id"] <= value.anchor_id:
            continue
        role, meta = row.get("role"), row.get("metadata") or {}
        if role == "user" and (visual_order_line(row) or changes_order(row.get("content"))):
            return True
        if role == "asesor" and meta.get("delivery_status") in {"accepted", "sent", "delivered", "read"} and changes_order(row.get("content")):
            return True
        if meta.get("source") == "crm_reset":
            return True
    # Avoid reinterpreting the anchor's own selection as a new change on mint.
    latest = _last_inbound(active)
    return bool(current_text is not None and (not latest or latest.get("id") != value.anchor_id)
                and changes_order(current_text))


def checkout_selection_before_edit(snapshot):
    """Keep the last verified selection as context without its old payment terms."""
    try:
        value = _CheckoutSnapshot.model_validate(snapshot)
    except ValidationError:
        return None
    return value.model_dump(include={"anchor_id", "items"})


def _usable_checkout_snapshot(snapshot, instruction, now, history, current_text, *, cart_unchanged=False):
    try:
        value = _CheckoutSnapshot.model_validate(snapshot)
    except ValidationError:
        return None
    at = parse_timestamp(value.anchor_at)
    if not at or not at <= now < at + _SNAPSHOT_MAX_AGE:
        return None
    active_history = active_order_history(history)
    anchor_position = next((i for i, row in enumerate(active_history) if row.get("role") == "user"
                            and type(row.get("id")) is int and row["id"] == value.anchor_id
                            and parse_timestamp(row.get("created_at")) == at), None)
    if anchor_position is None:
        return None
    if cart_unchanged and checkout_snapshot_was_changed(snapshot, instruction, history=history, current_text=current_text):
        return None
    latest = _last_inbound(active_history)
    if current_text is not None and _normalize(str(latest.get("content") or "")) != _normalize(current_text):
        return None
    pending_offer = False
    for row in active_history[anchor_position + 1:]:
        role, meta = row.get("role"), row.get("metadata") or {}
        content = str(row.get("content") or "")
        text = _normalize(content).strip(" ¿?¡!.,")
        if role == "user":
            ack = _CHECKOUT_ACK.fullmatch(text)
            row_at = parse_timestamp(row.get("created_at"))
            if (type(row.get("id")) is not int or row["id"] <= value.anchor_id or not row_at or not at <= row_at <= now
                    or (not cart_unchanged and (not (ack or asks_order_total(text) or _is_benign_order_question(text))
                                                or (ack and pending_offer)))):
                return None
            pending_offer = False
        if role == "model" and _ORDER_OFFER.search(text):
            pending_offer = True
        if role == "asesor" and meta.get("delivery_status") not in {"failed", "cancelled"} and not _CHECKOUT_ACK.fullmatch(text):
            return None
        if (role in {"model", "system"} and _CHECKOUT_TERMINAL.search(text)
                or meta.get("source") in {"crm_reset", "payment_review", "payment_review_notice"}):
            return None
    tariff, rates = _retail_tariff(instruction), _delivery_rates(instruction)
    products = {item.product for item in value.items}
    if len(products) != len(value.items) or not products.issubset(tariff):
        return None
    if value.destination != "Recogida" and value.destination not in rates:
        return None
    return value, tariff, rates


def checkout_snapshot_is_current(snapshot, instruction, now, *, history=(), current_text=None):
    """Check that the dated source anchor and the known cart still belong to this order."""
    return _usable_checkout_snapshot(snapshot, instruction, now, history, current_text) is not None


def reuse_checkout_snapshot(snapshot, text, instruction, now, *, history=()):
    """Reprice a previously validated cart only for an explicit total question."""
    if not asks_order_total(text):
        return None
    return verified_snapshot_quote(snapshot, instruction, now, history=history, current_text=text)


def verified_snapshot_quote(snapshot, instruction, now, *, history=(), current_text=None, cart_unchanged=False):
    """Price a current validated cart for a caller with an established checkout intent."""
    checkout = _usable_checkout_snapshot(snapshot, instruction, now, history, current_text, cart_unchanged=cart_unchanged)
    if checkout is None:
        return None
    value, tariff, rates = checkout
    _, delivery = _delivery_selection(value.destination, rates)
    return _format_quote(value.items, tariff, delivery, value.delivery_on_receipt, value.black_week, now)


def quote_with_snapshot(draft, instruction, customer_text, now, *, history=(), recap="", current_text=None):
    """Build the approved quote or identify the next detail needed to do so."""
    tariff = _retail_tariff(instruction)
    known_destination = selected_delivery_zone(customer_text, instruction)
    if known_destination is None:
        return None, "¿Me confirmas el municipio o el barrio de la nueva entrega?", None
    active_history = active_order_history(history)
    fit_size = _fitbonos_choice(active_history)
    if recap and (not draft or isinstance(draft, dict) and not draft.get("items")):
        items = _recap_items(recap, tariff) or next((found for row in reversed(active_history)
            if row.get("role") in {"model", "asesor"}
            and (row.get("metadata") or {}).get("delivery_status") not in {"failed", "unknown", "cancelled"}
            and (found := _recap_items(str(row.get("content") or ""), tariff))), [])
        if items and _recap_covers_selections(items, customer_text, tariff, fit_size):
            draft = {"items": items, "destination": known_destination,
                     "black_week": bool(re.search(r"\b(?:black week|promocion|descuento)\b", _normalize(customer_text)))}
    if isinstance(draft, dict) and known_destination:
        draft = {**draft, "destination": known_destination}
    try:
        checkout = RetailCheckout.model_validate(draft)
    except ValidationError as error:
        if any(item["loc"] == ("destination",) for item in error.errors()):
            return None, "¿Me confirmas la zona de entrega o si prefieres recoger en la sede?", None
        return None, QUOTE_UNAVAILABLE, None
    destination, delivery = _delivery_selection(checkout.destination, _delivery_rates(instruction))
    if delivery is None:
        return None, "¿Me confirmas la zona de entrega para calcular el domicilio?", None
    evidence_text = _normalize(customer_text)
    red_velvet_choice = next((line for line in reversed(customer_text.splitlines()) if _RED_VELVET.search(_normalize(line))), "")
    items, selected = [], set()
    for item in checkout.items:
        name = _canonical_product(item.product, tariff)
        if not name and fit_size and _FITBONOS.fullmatch(_normalize(item.product)):
            name = _canonical_product(f"FitBonos x{fit_size}", tariff)
        if not name or name in selected:
            return None, QUOTE_UNAVAILABLE, None
        product = _normalize(name)
        marker = product.split(maxsplit=1)[0].rstrip(":")
        evidence = _normalize(item.evidence)
        literal = evidence and evidence in evidence_text and marker in evidence
        packs = item.packs
        if marker == "fitbono":
            size = _FIT_SIZE.search(product)[1]
            if fit_size == "":
                return None, "¿Qué vamos a incluir en el pedido después del cambio?", None
            evidenced_size = _FIT_SIZE.search(evidence) or _FIT_UNITS.search(evidence)
            selected_size = fit_size or (evidenced_size[1] if evidenced_size and _FITBONOS.search(evidence)
                                        and evidence in evidence_text and not _NOT_SELECTED.search(evidence) else None)
            if not selected_size:
                return None, "¿Quieres el paquete de FitBonos de 10 o el de 20 unidades?", None
            if selected_size != size:
                replacement = _canonical_product(f"FitBonos x{selected_size}", tariff)
                if not replacement or replacement in selected:
                    return None, QUOTE_UNAVAILABLE, None
                name, size = replacement, selected_size
            count = _FIT_PACK_COUNT.search(evidence)
            if packs == int(size) and fit_size and not count:
                packs = 1
            if packs != 1 and not (count and evidence in evidence_text
                    and str(packs) == {"dos": "2", "tres": "3"}.get(count[1], count[1])):
                return None, f"¿Cuántos paquetes de FitBonos de {size} unidades quieres?", None
            literal = True
        elif product == "red velvet":
            choice = _normalize(red_velvet_choice)
            if _CUSTOM_ORDER.search(choice):
                return None, "¿La Red Velvet la quieres individual o para 15 personas?", None
            if _NOT_SELECTED.search(choice):
                return None, "¿Qué dejamos en el pedido después del cambio?", None
            count = _VELVET_COUNT.search(choice)
            if count:
                packs = int({"un": "1", "una": "1", "dos": "2", "tres": "3"}.get(count[1], count[1]))
            elif packs != 1:
                return None, "¿Cuántas Red Velvet individuales quieres?", None
            literal = bool(literal or _SELECTION.search(choice))
        elif literal and _named_item_was_removed(marker, customer_text):
            return None, "¿Qué dejamos en el pedido después del cambio?", None
        if not literal:
            return None, QUOTE_UNAVAILABLE, None
        selected.add(name)
        items.append(_SnapshotItem(product=name, packs=packs))
    quote = _format_quote(items, tariff, delivery, checkout.delivery_on_receipt, checkout.black_week, now)
    snapshot = _mint_checkout_snapshot(items, destination, checkout, instruction, active_history, now, current_text)
    return quote, "", snapshot
