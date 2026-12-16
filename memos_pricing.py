"""Approved Memo's COP rates for exact presentations and customer-selected carts."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
import re
import unicodedata


@dataclass(frozen=True)
class Presentation:
    product: str
    label: str
    unit: str
    size: int
    price: int


@dataclass(frozen=True)
class MemoQuote:
    reply: str
    subtotal_cop: int | None = None
    purchase_type: str | None = None
    total_cop: int | None = None
    delivery: str = "unresolved"
    items: list[dict] = field(default_factory=list)
    destination: str | None = None

    @property
    def payable(self) -> bool:
        return self.total_cop is not None


def _grams(product, label, size, price):
    return Presentation(product, label, "grams", size, price)


# The active Memo's operating instruction approves these exact presentations.
# Generic queso tajado and the separately listed doble crema tajado block have
# distinct prices. A wholesale Campesino Redondo has no approved weight.
RETAIL = {
    "cuajada": (_grams("Cuajada", "1 kilo", 1000, 18000),),
    "campesino": (_grams("Campesino semiduro", "1 kilo", 1000, 22000),),
    "campesino redondo": (_grams("Campesino Redondo", "500 g", 500, 10000),),
    "costeno": (_grams("Costeño", "1 kilo", 1000, 25000),),
    "doble crema": (_grams("Doble Crema", "bloque de 5 libras", 2500, 51000),),
    "doble crema tajado": (_grams("Doble Crema tajado", "5 libras", 2500, 54000),),
    "mozzarella": (_grams("Mozzarella", "5 libras", 2500, 56000),),
    "mozzarella tajado": (_grams("Mozzarella tajado", "5 libras", 2500, 59000),),
    "criollo": (_grams("Criollo", "1 kilo", 1000, 22000),),
    "queso tajado": (
        _grams("Queso tajado Doble Crema", "200 g", 200, 4700),
        _grams("Queso tajado Doble Crema", "220 g", 220, 5000),
        _grams("Queso tajado Doble Crema", "250 g", 250, 6100),
        _grams("Queso tajado Doble Crema", "400 g", 400, 9400),
        _grams("Queso tajado Doble Crema", "500 g", 500, 11800),
        _grams("Queso tajado Doble Crema", "2.500 g", 2500, 59000),
    ),
    "mantequilla": (
        _grams("Mantequilla sin sal", "250 g", 250, 8000),
        _grams("Mantequilla sin sal", "500 g", 500, 16000),
    ),
    "yogur": (Presentation("Yogur Deliyogu Natural", "1,8 L", "milliliters", 1800, 11000),),
}
_MOZZARELLA_CHOICES = ("mozzarella la union", "mozzarella don quesote", "mozzarella carvajal")
_WHOLESALE_PRODUCTS = {
    "costeno", "cuajada", "doble crema", *_MOZZARELLA_CHOICES, "criollo",
    "campesino redondo", "doble crema tajado", "mozzarella tajado",
}
_WHOLESALE_SECTION = re.compile(r"^#+ +POLÍTICA MAYORISTA\s*$", re.M | re.I)
_WHOLESALE_ROW = re.compile(
    r"^\s*[-*] \*\*(?P<name>[^*:\n]+):\*\*\s*\$\s*(?P<price>[1-9]\d{0,8}|[1-9]\d{0,2}(?:\.\d{3}){1,2})"
    r"\s+por\s+(?P<label>.+?)\.?\s*$",
)
_ALIASES = {
    **{product: product for product in RETAIL.keys() | _WHOLESALE_PRODUCTS},
    "campesino semiduro": "campesino", "mantequilla sin sal": "mantequilla",
    "yogur deliyogu natural": "yogur", "yogurt deliyogu natural": "yogur", "yogurt": "yogur",
    "tipo mozzarella": "mozzarella", "mozarella": "mozzarella",
    "mozarella tajado": "mozzarella tajado", "mozarella la union": "mozzarella la union",
    "mozarella don quesote": "mozzarella don quesote", "mozarella carvajal": "mozzarella carvajal",
    "tajado doble crema": "doble crema tajado", "tajado mozzarella": "mozzarella tajado",
}
_PRODUCT = r"\b(?:queso\s+)?(?:" + "|".join(map(re.escape, sorted(_ALIASES, key=len, reverse=True))) + r")\b"
_PRODUCT_RE = re.compile(_PRODUCT)
_UNIT = r"(?:kilogramos?|kilos?|kgs?|gramos?|grs?|gs?|libras?|lbs?|litros?|lts?|l|bloques?|piezas?|unidades?|paquetes?|presentacion(?:es)?)"
_AMOUNT = r"(?<![\d.,$])(?:[1-9][0-9]{0,5}(?:[.,][0-9]{1,3})?|0[.,][0-9]{1,3})(?![\d.,])"
_QUANTITY = _AMOUNT + r"\s*" + _UNIT + r"\b"
_ITEM_RE = re.compile(
    rf"(?P<quantity>{_QUANTITY})\s*(?:de\s+)?(?P<product>{_PRODUCT})"
    rf"|(?P<reverse_product>{_PRODUCT})\s*(?:(?:de|x)\s*|:\s*)?(?P<reverse_quantity>{_QUANTITY})"
)
_RATE = re.compile(r"\b(?:que\s+precio|precio|cuanto\s+(?:vale|cuesta|sale|salen|cobran)|a\s+como|tarifa|cotiza\w*)\b")
_TOTAL = re.compile(r"\b(?:total|cuanto\s+(?:es|queda|debo|pago|transfiero)|sum(?:a|ame)|"
                    r"a\s+(?:donde|que\s+cuenta)\s+(?:pago|transfiero|hago\s+la\s+transferencia)|"
                    r"datos\s+de\s+pago|cuenta\s+para\s+transferir)\b")
_ORDER = re.compile(r"\b(?:quiero|quisiera|necesito|deme|dame|me\s+(?:das|mandas|envias|llevas)|voy\s+a\s+llevar|pedido|agrega\w*|anade\w*)\b")
_HUMAN = re.compile(r"\b(?:asesor\w*|humano\w*|reclamo\w*|queja\w*|garantia|devolu\w*|maquila|marca\s+blanca|comprobante|ya\s+pague|hice\s+la\s+transferencia)\b")
_AMBIGUOUS = re.compile(r"\b(?:o|versus|comparar|alternativa|entre\s+\d|si\s+(?:pido|llevo|comprara)|"
                        r"sin\s+(?:el|la|los|las)|no\s+(?:quiero|necesito|llevo|me\s+mandes)|cancela\w*)\b")
_CHANGED = re.compile(r"\b(?:agrega\w*|anade\w*|sumale|ponle|quita\w*|retira\w*|cambia\w*|en\s+vez|mejor|otro\s+pedido|nuevo\s+pedido)\b")
_REGION = r"jamundi|palmira|cerrito|buga|amaime|yumbo"
_CITY = re.compile(rf"\b(?:cali|{_REGION})\b")
_CITY_LABEL = {"cali": "Cali", "jamundi": "Jamundí", "palmira": "Palmira", "cerrito": "El Cerrito",
               "buga": "Buga", "amaime": "Amaime", "yumbo": "Yumbo"}
_PICKUP = re.compile(r"\b(?:recojo|retiro|paso\s+(?:a\s+recoger|por\s+el\s+pedido)|(?:para|prefiero|voy\s+a)\s+"
                     r"(?:recoger|recogida|retirar)|recogida\s+en\s+bodega)\b|^recogida[.!]?$", re.M)
_DELIVERY = re.compile(rf"\b(?:domicilio|envio|entrega|envi\w*|mand\w*|para\s+(?:cali|{_REGION}))\b")
_WHOLESALE_QUERY = re.compile(r"\b(?:al\s+por\s+mayor|mayorista\w*|por\s+mayor)\b")
_RETAIL_QUERY = re.compile(r"\b(?:al\s+detal|al\s+detalle|menudeo)\b")


def _normal(value):
    return unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode().lower()


def _product(value):
    return _ALIASES.get(value) or _ALIASES[value.removeprefix("queso ")]


def _money(value):
    return f"${value:,}".replace(",", ".")


def _presentation_amount(raw):
    number = re.match(_AMOUNT, raw)
    unit = raw[number.end():].strip()
    numeric = number[0]
    if re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", numeric):
        # In a grams expression a dotted 1.000 denotes a thousands separator.
        # For other units ask rather than choosing between 2.500 and 2,5.
        if not unit.startswith("g"):
            return "", Decimal(0)
        numeric = numeric.replace(".", "")
    value = Decimal(numeric.replace(",", "."))
    if unit.startswith(("kil", "kg")):
        return "grams", value * 1000
    if unit.startswith(("libr", "lb")):
        return "grams", value * 500
    if unit.startswith("g"):
        return "grams", value
    if unit.startswith("l"):
        return "milliliters", value * 1000
    if unit.startswith("bloque"):
        return "block", value
    return "piece", value


@lru_cache(maxsize=4)
def wholesale_tariff(instruction):
    """Read the approved wholesale prices from the same file the editor saves."""
    section = _WHOLESALE_SECTION.split(instruction, maxsplit=1)
    if len(section) != 2:
        raise ValueError("Falta la sección POLÍTICA MAYORISTA de Memo's")
    block = re.split(r"^#+\s|^---\s*$", section[1], maxsplit=1, flags=re.M)[0]
    tariff = {}
    for line in block.splitlines():
        match = _WHOLESALE_ROW.fullmatch(line)
        if not match:
            continue
        name, price_text, label = match.group("name", "price", "label")
        product = _normal(name.strip())
        if product not in _WHOLESALE_PRODUCTS:
            continue
        if product in tariff:
            raise ValueError(f"Hay más de una tarifa mayorista para {name}")
        normalized = _normal(label)
        if normalized in {"kilo", "kilogramo", "1 kilo", "1 kilogramo"} or re.fullmatch(r"(?:1\.000|1000)\s+g(?:ramos?)?", normalized):
            label, unit, size = "1 kilo", "grams", 1000
        elif product == "campesino redondo" and normalized in {"pieza", "pieza redonda"}:
            label, unit, size = "pieza", "piece", 1
        elif normalized in {"bloque de 5 libras", "presentacion de 5 libras", "5 libras"}:
            label = "bloque de 5 libras" if normalized.startswith("bloque") else "5 libras"
            unit, size = "grams", 2500
        else:
            raise ValueError(f"Presentación mayorista sin validar para {name}")
        tariff[product] = (Presentation(name.strip(), label, unit, size, int(price_text.replace(".", ""))),)
    if missing := _WHOLESALE_PRODUCTS - tariff.keys():
        raise ValueError(f"Faltan precios mayoristas válidos para {', '.join(sorted(missing))}")
    return tariff


def _priced_line(presentations, raw):
    unit, value = _presentation_amount(raw)
    if unit == "piece" and len(presentations) == 1:
        pack, count = presentations[0], value
    elif unit == "block" and len(presentations) == 1 and presentations[0].size == 2500:
        pack, count = presentations[0], value
    else:
        # If several package sizes exist, give an exact size precedence and
        # never choose arbitrarily between multiple ways to fill a larger weight.
        eligible = tuple(p for p in presentations if p.unit == unit and value and value % p.size == 0)
        exact = next((p for p in eligible if p.size == value), None)
        if exact is None and len(eligible) != 1:
            return None
        pack = exact or eligible[0]
        count = value / pack.size
    return (pack, int(count)) if 0 < count <= 999 and int(count) == count else None


def _prices(presentations):
    return "; ".join(f"{p.product}, {p.label}: {_money(p.price)}" for p in presentations)


def _choose_mozzarella(minimum, tariff):
    choices = tuple(tariff[name][0] for name in _MOZZARELLA_CHOICES)
    return MemoQuote(f"Al por mayor, el bloque de 5 libras está así: {_prices(choices)}. "
                     f"La tarifa aplica desde {_money(minimum)} en productos. ¿Cuál marca prefieres?")


def _unit_rate(product, current, minimum, tariff):
    retail = RETAIL.get(product, ())
    wholesale = tariff.get(product, ())
    if product == "mozzarella" and _WHOLESALE_QUERY.search(current):
        return _choose_mozzarella(minimum, tariff)
    if _WHOLESALE_QUERY.search(current) and not wholesale:
        return None
    if _WHOLESALE_QUERY.search(current) or (wholesale and not retail):
        return MemoQuote(f"Al por mayor: {_prices(wholesale)}. Aplica desde {_money(minimum)} en productos. "
                         "¿Cuántas presentaciones necesitas?")
    if not retail:
        return None
    quoted = f"Al detal: {_prices(retail)}."
    if wholesale and not _RETAIL_QUERY.search(current):
        quoted += f" Al por mayor: {_prices(wholesale)}, desde {_money(minimum)} en productos."
    return MemoQuote(f"{quoted} ¿Qué cantidad necesitas?")


def _extract_order(text):
    products = tuple(_product(match[0]) for match in _PRODUCT_RE.finditer(text))
    items = tuple((_product(match["product"] or match["reverse_product"]),
                   match["quantity"] or match["reverse_quantity"]) for match in _ITEM_RE.finditer(text))
    remainder = _ITEM_RE.sub(" __cart__ ", text)
    if tuple(product for product, _ in items) != products or re.search(_QUANTITY, remainder):
        return ()
    if re.search(r"(?:\b(?:y|mas)\b|\+)\s+(?!__cart__|(?:a\s+domicilio|con\s+domicilio|"
                 r"para|lo\s+recojo|entrega|envio|domicilio|cuanto|el\s+domicilio|el\s+envio)\b)\w", remainder):
        return ()
    return items


def _delivery(destination_text, subtotal):
    pickup, shipping = _PICKUP.search(destination_text), _DELIVERY.search(destination_text)
    if pickup and not shipping:
        return ("pickup", "Recogida", subtotal, "Recogida en la bodega del barrio Obrero, Cali. "
                "Avísanos por este chat antes de llegar y toca el timbre en la puerta.")
    city = set(_CITY.findall(destination_text))
    if pickup or not shipping or len(city) != 1:
        return ("unresolved", None, None,
                "¿Prefieres recoger en la bodega o domicilio? Si es domicilio, dime en qué ciudad.")
    city_name = _CITY_LABEL[next(iter(city))]
    threshold = 300000 if city_name == "Cali" else 400000
    if subtotal >= threshold:
        return "free", city_name, subtotal, f"El domicilio en {city_name} es gratis."
    return ("yango", city_name, None,
            "El domicilio se cotiza en Yango según la dirección. El valor del envío queda por confirmar.")


def quote_memos(text, *, instruction, historical_customer_text="", minimum_cop=300000) -> MemoQuote | None:
    """Quote only explicit product/quantity evidence. A subtotal never implies a payable total."""
    current = _normal(text)
    if not current or _HUMAN.search(current) or _AMBIGUOUS.search(current):
        return None
    historical = _normal(historical_customer_text)
    cart = current
    bare_reply = current.strip(" .,!¡¿?")
    city_reply = _CITY.fullmatch(bare_reply.removeprefix("en "))
    count_reply = re.fullmatch(rf"(?:serian\s+)?(?P<quantity>{_QUANTITY})", bare_reply)
    if not _PRODUCT_RE.search(current) and (
        _TOTAL.search(current) or _PICKUP.search(current) or _DELIVERY.search(current) or city_reply or count_reply
    ):
        if historical and not (_CHANGED.search(current) or _HUMAN.search(historical) or _AMBIGUOUS.search(historical)):
            cart = historical
            if count_reply and count_reply["quantity"] not in re.findall(_QUANTITY, historical):
                cart = f"{historical}\n{count_reply['quantity']}"
    products = tuple(_product(match[0]) for match in _PRODUCT_RE.finditer(cart))
    if not products:
        return None
    try:
        tariff = wholesale_tariff(instruction)
    except ValueError:
        return None
    quantity = _extract_order(cart)
    if not quantity:
        if len(products) == 1 and _RATE.search(current) and not re.search(_QUANTITY, cart):
            return _unit_rate(products[0], current, minimum_cop, tariff)
        return None
    if cart == current and not (_ORDER.search(current) or _RATE.search(current) or _TOTAL.search(current)):
        return None
    if _CHANGED.search(cart) or _CHANGED.search(current):
        return None

    wants_wholesale = bool(_WHOLESALE_QUERY.search(cart))
    wholesale_lines = tuple(_priced_line(tariff.get(product, ()), raw) for product, raw in quantity)
    known_wholesale = sum(line[0].price * line[1] for line in wholesale_lines if line)
    if "mozzarella" in products:
        highest_brand = max((tariff[name] for name in _MOZZARELLA_CHOICES), key=lambda options: options[0].price)
        brand_estimates = tuple(_priced_line(highest_brand, raw)
                                for product, raw in quantity if product == "mozzarella")
        known_maximum = known_wholesale + sum(line[0].price * line[1] for line in brand_estimates if line)
        if wants_wholesale or known_maximum >= minimum_cop:
            return _choose_mozzarella(minimum_cop, tariff)

    retail_lines = tuple(_priced_line(RETAIL.get(product, ()), raw) for product, raw in quantity)
    retail_subtotal = sum(line[0].price * line[1] for line in retail_lines if line)
    if wants_wholesale or retail_subtotal >= minimum_cop:
        redondo_weight = any(product == "campesino redondo" and line is None
                             for (product, _), line in zip(quantity, wholesale_lines))
        if redondo_weight:
            return MemoQuote("El Campesino Redondo al por mayor se cotiza por pieza. ¿Cuántas piezas necesitas?")
    if known_wholesale >= minimum_cop and not all(wholesale_lines):
        return None
    wholesale = all(wholesale_lines) and known_wholesale >= minimum_cop
    lines = wholesale_lines if wholesale else retail_lines
    if not all(lines):
        if wants_wholesale and all(wholesale_lines):
            return MemoQuote(f"Con esas presentaciones todavía no alcanzas el mínimo mayorista de {_money(minimum_cop)} en productos. "
                             "¿Quieres aumentar la cantidad o que revisemos las opciones al detal?")
        return None

    subtotal = sum(pack.price * count for pack, count in lines)
    purchase_type = "mayorista" if wholesale else "detal"
    detail = "\n".join(f"• {count} × {pack.product} ({pack.label}) a {_money(pack.price)} = {_money(count * pack.price)}"
                       for pack, count in lines)
    delivery, destination, total, shipping = _delivery(current if cart == current else f"{cart}\n{current}", subtotal)
    note = f" La tarifa mayorista aplica desde {_money(minimum_cop)} en productos." if wants_wholesale and not wholesale else ""
    return MemoQuote(
        f"Cotización {'al por mayor' if wholesale else 'al detal'}\n{detail}\n"
        f"*Subtotal de productos: {_money(subtotal)} COP.*{note}\n\n{shipping}",
        subtotal_cop=subtotal, purchase_type=purchase_type, total_cop=total, delivery=delivery, destination=destination,
        items=[{"product": f"{pack.product} ({pack.label})", "packs": count, "unit_cop": pack.price}
               for pack, count in lines],
    )
