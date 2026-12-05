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
    r"(?:(?:hola|buenas)[, ]+)?(?:que|cuanto)\s+(?:vale|cuesta|sale)\s+(?:el\s+)?(?:domicilio|envio)"
    r"(?:\s+(?:a|en|para|hasta)\s+([a-z0-9 .-]{2,55}))?"
)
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


def active_order_history(history):
    """A control return can resume the same order. A reset or a new order cannot."""
    start = max(
        (i + 1 for i, row in enumerate(history)
         if (row.get("role") == "system" and str(row.get("content") or "").startswith(("RESET:", "RESOLVED:"))
             and not str(row.get("content") or "").startswith("RESOLVED: CRM case closed; AI control restored"))
         or (row.get("role") == "user" and re.match(
             r"\b(?:cancela(?:me|r)? (?:el|mi) pedido|(?:quiero|voy a) (?:armar|hacer) (?:otro|un nuevo) pedido)\b",
             _normalize(str(row.get("content") or "")),
         ))),
        default=0,
    )
    return history[start:]


def order_customer_text(history, current_text):
    messages = [str(row.get("content") or "") for row in active_order_history(history) if row.get("role") == "user"]
    return "\n".join([*messages, current_text])


def selected_delivery_zone(customer_text, instruction):
    """Match a stated delivery zone or pickup to an existing tariff entry."""
    aliases = {alias: name for name in _delivery_rates(instruction) for alias in re.split(r" / | y ", _normalize(name))}
    aliases["valle del lili"] = aliases.get("valle de lili")
    for value in reversed(customer_text.splitlines()):
        text = _normalize(value).strip(" ¿?¡!.,")
        if re.fullmatch(r"(?:prefiero |quiero |voy a |para )?(?:recoger(?: en la sede)?|recogida)", text):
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


def safe_quote_clarification(suggestion, fallback, history):
    """Allow an explanation while keeping all unverified payment details out of the reply."""
    suggestion = suggestion.strip() if isinstance(suggestion, str) else ""
    normalized = _normalize(suggestion)
    if (not suggestion or len(suggestion) > 360 or MONEY.search(suggestion)
            or _PAYMENT_TERMS.search(normalized) or requests_verified_payment(suggestion, "")
            or "?" not in suggestion or re.search(r"\b(?:referencias?|sku|codigo)\b", normalized)
            or (_UNEXPLAINED_PRESENTATION.search(normalized) and not _PRESENTATION_DETAILS.search(normalized))):
        suggestion = fallback
    last_reply = next((str(row.get("content") or "") for row in reversed(history)
                       if row.get("role") == "model" and not str(row.get("content") or "").startswith("[Archivo")), "")
    if suggestion != fallback and _normalize(suggestion).strip(" ¿?¡!.,") == _normalize(last_reply).strip(" ¿?¡!.,"):
        return fallback
    return suggestion


def quote_and_clarification(draft, instruction, customer_text, now, *, history=(), recap=""):
    """Build the approved quote or identify the next detail needed to do so."""
    tariff = {name: (category, price) for category, name, price in re.findall(
        r"^\|\s*([^|\n]+?)\s*\|\s*([^|\n]+?)\s*\|\s*\$([\d.]+)\s*\|[^|\n]+\|",
        instruction.split("### Maquila por mayor", 1)[0],
        re.M,
    )}
    known_destination = selected_delivery_zone(customer_text, instruction)
    if known_destination is None:
        return None, "¿Me confirmas el municipio o el barrio de la nueva entrega?"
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
            return None, "¿Me confirmas la zona de entrega o si prefieres recoger en la sede?"
        return None, QUOTE_UNAVAILABLE
    rates = _delivery_rates(instruction)
    normalized_destination = _normalize(checkout.destination)
    delivery = 0 if normalized_destination == "recogida" else next((rate for zone, rate in rates.items()
        if normalized_destination == _normalize(zone) or normalized_destination in re.split(r" / | y ", _normalize(zone))), None)
    if delivery is None:
        return None, "¿Me confirmas la zona de entrega para calcular el domicilio?"
    delivery = int(str(delivery).replace(".", ""))
    evidence_text = _normalize(customer_text)
    red_velvet_choice = next((line for line in reversed(customer_text.splitlines()) if _RED_VELVET.search(_normalize(line))), "")
    lines, selected, subtotal = [], set(), 0
    eligible_for_discount = checkout.black_week and START <= now < END
    for item in checkout.items:
        name = _canonical_product(item.product, tariff)
        if not name and fit_size and _FITBONOS.fullmatch(_normalize(item.product)):
            name = _canonical_product(f"FitBonos x{fit_size}", tariff)
        if not name or name in selected:
            return None, QUOTE_UNAVAILABLE
        product = _normalize(name)
        marker = product.split(maxsplit=1)[0].rstrip(":")
        evidence = _normalize(item.evidence)
        literal = evidence and evidence in evidence_text and marker in evidence
        packs, label = item.packs, name
        if marker == "fitbono":
            size = _FIT_SIZE.search(product)[1]
            if fit_size == "":
                return None, "¿Qué vamos a incluir en el pedido después del cambio?"
            evidenced_size = _FIT_SIZE.search(evidence) or _FIT_UNITS.search(evidence)
            selected_size = fit_size or (evidenced_size[1] if evidenced_size and _FITBONOS.search(evidence)
                                        and evidence in evidence_text and not _NOT_SELECTED.search(evidence) else None)
            if not selected_size:
                return None, "¿Quieres el paquete de FitBonos de 10 o el de 20 unidades?"
            if selected_size != size:
                replacement = _canonical_product(f"FitBonos x{selected_size}", tariff)
                if not replacement or replacement in selected:
                    return None, QUOTE_UNAVAILABLE
                name, size = replacement, selected_size
            count = _FIT_PACK_COUNT.search(evidence)
            if packs == int(size) and fit_size and not count:
                packs = 1
            if packs != 1 and not (count and evidence in evidence_text
                    and str(packs) == {"dos": "2", "tres": "3"}.get(count[1], count[1])):
                return None, f"¿Cuántos paquetes de FitBonos de {size} unidades quieres?"
            literal, label = True, f"FitBonos (paquete de {size})"
        elif product == "red velvet":
            choice = _normalize(red_velvet_choice)
            if _CUSTOM_ORDER.search(choice):
                return None, "¿La Red Velvet la quieres individual o para 15 personas?"
            if _NOT_SELECTED.search(choice):
                return None, "¿Qué dejamos en el pedido después del cambio?"
            count = _VELVET_COUNT.search(choice)
            if count:
                packs = int({"un": "1", "una": "1", "dos": "2", "tres": "3"}.get(count[1], count[1]))
            elif packs != 1:
                return None, "¿Cuántas Red Velvet individuales quieres?"
            literal = bool(literal or _SELECTION.search(choice))
            label = "Red Velvet individual"
        if not literal:
            return None, QUOTE_UNAVAILABLE
        selected.add(name)
        category, price = tariff[name]
        eligible_for_discount = eligible_for_discount and category != "COMBOS" and "combo" not in _normalize(name)
        line_total = packs * int(price.replace(".", ""))
        subtotal += line_total
        lines.append(f"• {packs} × {label} — {_cop(line_total)}")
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
