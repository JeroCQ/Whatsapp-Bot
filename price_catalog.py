"""Build customer-facing prices from the business's published tariff."""

import re
import unicodedata
from decimal import Decimal


PRICE_CONTROLLED_BUSINESSES = frozenset({"tanaka", "velvet", "briosos"})
_PRICE = re.compile(
    r"\$\s*\d|\bCOP\s*\d|\b\d[\d.,]*\s*(?:pesos|COP|mil)\b|"
    r"\b(?:diez|once|doce|trece|catorce|quince|dieci\w+|veinte|veinti\w+|treinta|cuarenta|"
    r"cincuenta|sesenta|setenta|ochenta|noventa|cien|ciento|doscientos)\s+(?:y\s+\w+\s+)?mil\b|"
    r"(?<![\w.,])\d{1,3}(?:[.,]\d{3})+\b(?!\s*(?:g(?:ramos?)?|kg|libras?|ml|l|unidades?)\b)|"
    r"\b(?:precio|total|subtotal|vale|cuesta|queda en|paga|a|por)\s*[:=]?\s*"
    r"(?:\d{4,9}|\d{1,3}\s+\d{3})\b(?!\s*(?:g(?:ramos?)?|kg|libras?|ml|l|unidades?)\b)",
    re.I,
)
_CATALOG = re.compile(r"\b(?:catalogos?|portafolio|tarifario|lista(?:do)? de (?:precios|productos))\b")
_PRICE_QUESTION = re.compile(r"\b(?:precios?|tarifa|valor|a como|cuanto (?:vale|cuesta|estan?|sale|el|la))\b")
_ORDER_QUANTITY = re.compile(r"\b(?:quiero|necesito|llevo|agrega|total|a pagar|transferir)\b")
_EXCLUDED = re.compile(r"\b(?:ficha tecnica|ingredientes?|alergenos?|comprobante|reembolso|reclamo|asesor|maquila|marca blanca)\b")
_WHOLESALE = re.compile(r"\b(?:al por mayor|mayorista|por mayor|distribuidores?)\b")
_AMOUNT = r"(?:[1-9]\d{0,8}|[1-9]\d{0,2}(?:\.\d{3}){1,2})"
_ROW = re.compile(rf"^\|\s*([^|\n]+?)\s*\|\s*([^|\n]+?)\s*\|\s*\$\s*({_AMOUNT})\s*\|\s*([^|\n]*)\|", re.M)
_PRICE_VALUE = re.compile(rf"\$\s*({_AMOUNT})")
_FAMILIES = (
    (r"mochis?", "mochi"), (r"red velvet", "red velvet"), (r"brownie", "brownie"),
    (r"amapola|naranja", "naranja"), (r"zanahoria", "zanahoria"),
    (r"matilda|chocolate", "chocolate"), (r"volcan", "volcan"),
    (r"fitbonos?|pandebonos?", "panaderia"), (r"pan de yuca|almojabanas?", "panaderia"),
    (r"arepas?", "arepa"), (r"empanadas?", "empanada"), (r"yogur\w*", "yogur"),
    (r"combos?|kits?", "combo"), (r"galletas?", "galleta"),
    (r"mermeladas?", "mermelada"), (r"vinagres?", "vinagre"), (r"tortas?|reposteria", "torta"),
)


def _normal(value):
    return unicodedata.normalize("NFKD", str(value or "").casefold()).encode("ascii", "ignore").decode()


def contains_price(text):
    return bool(_PRICE.search(str(text or "").replace("*", "")))


def static_sales_catalog(business, file_id):
    if business not in PRICE_CONTROLLED_BUSINESSES:
        return False
    name = _normal(file_id)
    return bool(re.match(r"^(?:catalogo|portafolio|tarifario|lista_de_precios)(?:_|$)", name)
                and not re.search(r"ingredientes|alergenos|preparacion|ficha_tecnica", name))


def published_rows(instruction):
    """Preserve the table's exact presentations and both approved sales tiers."""
    return _ROW.findall(instruction.split("### Maquila por mayor", 1)[0])


def link_surcharge_percent(instruction):
    line = next((row for row in instruction.splitlines() if "Link de pago con recargo:" in row), "")
    rate = re.search(r"\b(\d+(?:[.,]\d+)?)\s*%", line)
    return Decimal(rate[1].replace(",", ".")) if rate else None


def catalog_requested(text):
    current = _normal(text)
    return bool(_CATALOG.search(current) and not _EXCLUDED.search(current))


def unit_price_requested(text):
    current = _normal(text)
    return bool(_PRICE_QUESTION.search(current) and not _ORDER_QUANTITY.search(current))


def published_retail_prices(business, instruction):
    if business == "velvet":
        from velvet_pricing import catalog_prices

        return catalog_prices(instruction)
    return [(category, name, price) for category, name, price, _ in published_rows(instruction)
            if business != "tanaka" or "alfajor" not in _normal(name)]


def price_catalog_reply(business, instruction, text, *, list_requested=False, selection=()):
    """Show verified unit prices. Cart totals belong to the checkout calculators."""
    current = _normal(text)
    if _EXCLUDED.search(current):
        return ""
    if not (list_requested or catalog_requested(text) or _PRICE_QUESTION.search(current) or selection):
        return ""
    wholesale = bool(_WHOLESALE.search(current))
    if not wholesale:
        rows = published_retail_prices(business, instruction)
    else:
        rows = []
        for category, name, retail, wholesale_price in published_rows(instruction):
            price = _PRICE_VALUE.fullmatch(wholesale_price.strip()) if wholesale else None
            if price:
                rows.append((category, name, price[1]))
        if business == "velvet" and wholesale:
            block = instruction.partition("**Mochis al Por Mayor (Venta Mayorista):**")[2].split("\n\n", 1)[0]
            rows.extend(
                ("Mochis", f"Mochis {label.lower()} (cada uno)", amount)
                for label, amount in re.findall(r"\*\*((?:De|Desde) [^*\n]+):\*\*\s*\$([\d.]+)", block)
            )
    if not rows:
        return "Todavía no tengo un precio confirmado. ¿Qué producto o servicio te interesa consultar?" if business == "briosos" else ""
    if business == "tanaka":
        rows = [row for row in rows if "alfajor" not in _normal(row[1])]

    if selection:
        normalized = {_normal(name).strip() for name in selection if isinstance(name, str)}
        rows = [row for row in rows if _normal(row[1]).strip() in normalized]
    else:
        family = next((family for pattern, family in _FAMILIES if re.search(rf"\b(?:{pattern})\b", current)), "")
        if family:
            # Match an approved product family, never a price supplied in the conversation.
            patterns = [pattern for pattern, category in _FAMILIES if category == family]
            rows = [row for row in rows if re.search("|".join(patterns), _normal(row[1]))]
        elif not (list_requested or catalog_requested(text)):
            return ""
        elif business == "velvet":
            return "¿Quieres ver el tarifario de tortas y postres o el de mochis?"
    if not rows:
        return ""

    heading = "*Precios al por mayor vigentes*" if wholesale else "*Precios al detal vigentes*"
    lines = [heading]
    next_step = "\n\n¿Qué producto y presentación te interesa?"
    for _, label, amount in rows:
        line = f"• {label} — ${amount}"
        if len("\n".join([*lines, line])) + len(next_step) > 3600:
            next_step = "\n\n¿De qué categoría quieres ver más opciones?"
            break
        lines.append(line)
    return "\n".join(lines) + next_step
