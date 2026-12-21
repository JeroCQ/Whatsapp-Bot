"""Verify Velvet retail amounts without estimating a payable shipment charge."""

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, ValidationError

from black_week import END, START
from price_catalog import link_surcharge_percent, published_rows


class VelvetLine(BaseModel):
    product: str = Field(description="Nombre de la referencia al detal en el tarifario de Velvet.")
    packs: int = Field(strict=True, ge=1, le=99, description="Cantidad de cajas o piezas vendidas, no su contenido.")
    evidence: str = Field(min_length=3, description="Fragmento literal del cliente que confirma el producto y su tamaño.")


class VelvetCheckout(BaseModel):
    items: list[VelvetLine] = Field(min_length=1, max_length=20)
    destination: str = Field(description="Recogida o ciudad/sector de entrega que el cliente indicó para este pedido.")
    black_week: bool = False


@dataclass(frozen=True)
class VelvetQuote:
    text: str
    amount_cop: Decimal | None
    requires_review: bool
    items: list[dict[str, str | int]]
    destination: str


@dataclass(frozen=True)
class _Product:
    name: str
    unit_cop: int
    kind: str


_MOCHI_SIZES = {"seis": 6, "doce": 12, "veinticuatro": 24, "6": 6, "12": 12, "24": 24}
_MOCHI_PACK = re.compile(r"\b(?:cajas?\s+(?:x\s*|de |por |con )|x\s*)(6|12|24|seis|doce|veinticuatro)\b|"
                         r"\b(6|12|24|seis|doce|veinticuatro)\s*(?:mochis?\b|unidades?\b|$)")
_QUANTITIES = {"un": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6}
_PACKS = re.compile(r"\b(\d{1,2}|un|una|dos|tres|cuatro|cinco|seis)\s+(?:cajas?|tortas?|volcanes?|unidades?)\b")
_SIZE = re.compile(r"\b(\d{1,2}(?:-\d{1,2})?)\s*(?:porcion(?:es)?|personas?)\b|\bpersonal\b")
_FLAVOR = re.compile(r"\b(?:red velvet|chocolate|naranja|zanahoria|maracuya|brownie|alfajor\w*|cupcake\w*|galleta\w*)\b")
_CAKE_HEADER = re.compile(r"^\* \*\*((?:Torta|Volcán) [^:\n]+):\*\*\s*$")
_CAKE_PRICE = re.compile(r"^\s+\* (Personal|.*?\(\d+(?:-\d+)? porciones?\)): \$([\d.]+) COP\s*$", re.I)
_PERSONAL_PRICE = re.compile(r"^\s+\* \*\*(Red Velvet Keto|Brownie Sin Azúcar Keto|Torta de Naranja con Amapola):\*\* \$([\d.]+) COP\s*$", re.I | re.M)
_REFUSAL = re.compile(r"\b(?:no quiero|no deseo|sin (?:mochis?|torta)|quita\w*|cancela\w*|en vez de|en lugar de)\b")
_CANCEL_ORDER = re.compile(r"\b(?:cancela(?:r|me)? (?:el|mi) pedido|ya no (?:hago el pedido|quiero pedir|voy a comprar))\b")
_PICKUP = re.compile(r"\b(?:recogida|recojo|recogemos|(?:prefiero|quiero|voy a|para) recoger|paso a recoger|punto de venta|presencial)\b")
_DESTINATION = re.compile(r"\b(ciudad jardin|pance|(?:santiago de )?cali|bogota|medellin|barranquilla)\b")
_DESTINATION_CHANGE = re.compile(r"\b(?:domicilio|envio|entrega) (?:a|en|para)\b|^(?:ahora|mejor) (?:a|en|para)\b")
_MOCHI_PROMOTION = {6: 24_000, 12: 37_500}


def _normalize(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value.casefold()).encode("ascii", "ignore").decode()
    return " ".join(folded.split()).replace("red vevet", "red velvet")


def _cop(amount: int | Decimal) -> str:
    formatted = f"{amount:,.2f}".rstrip("0").rstrip(".")
    return "$" + formatted.translate(str.maketrans(",.", ".,"))


def _approved_prices(instruction: str) -> dict[str, _Product]:
    products = {_normalize(name): _Product(
        re.sub(r"\bVEVET\b", "VELVET", name, flags=re.I), int(price.replace(".", "")),
        "mochi_unit" if "solo presencial" in _normalize(name) else "mochi_box" if _normalize(category) == "mochis" else "cake",
    ) for category, name, price, _ in published_rows(instruction)}
    table_sizes = {}
    for product in products.values():
        if signature := _traditional_cake_size(product.name):
            table_sizes[signature] = product
    recipes = instruction.partition("### Tortas Tradicionales")[2].partition("### Toppers Decorativos")[0]
    names = []
    for line in recipes.splitlines():
        heading = _CAKE_HEADER.fullmatch(line)
        if heading or line.startswith("### ") or line.startswith("* "):
            names = heading[1].split(" / ") if heading else []
        price = _CAKE_PRICE.fullmatch(line)
        if price:
            presentation = price[1][price[1].find("(") + 1:].rstrip(")").lower()
            for name in names:
                label = f"{name} {presentation}"
                # Different catalogue labels for the same cake and size share the table price.
                canonical = table_sizes.get(_traditional_cake_size(label))
                products.setdefault(_normalize(label), canonical or _Product(label, int(price[2].replace(".", "")), "cake"))
    products.update({_normalize(name): _Product(name, int(price.replace(".", "")), "cake")
                     for name, price in _PERSONAL_PRICE.findall(recipes)})
    return products


def _traditional_cake_size(name):
    text = _normalize(name)
    if not text.startswith("torta ") or re.search(r"tres leches|almendras|sin gluten|sin azucar|keto", text):
        return None
    flavor = re.match(r"torta (?:de )?(red velvet|chocolate|naranja)", text)
    if not flavor:
        return None
    size = _SIZE.search(text)
    if not size:
        return None
    portions = size[1].split("-")[-1] if size[1] else "personal"
    return flavor[1], portions


def catalog_prices(instruction):
    return [
        ("Mochis" if product.kind.startswith("mochi") else "Pastelería", product.name, f"{product.unit_cop:,}".replace(",", "."))
        for product in dict.fromkeys(_approved_prices(instruction).values())
    ]


def _mochi_size(text: str) -> int | None:
    sizes = {_MOCHI_SIZES[match[1] or match[2]] for match in _MOCHI_PACK.finditer(text)}
    return next(iter(sizes)) if len(sizes) == 1 else None


def _find_product(name: str, catalog: dict[str, _Product]) -> _Product | None:
    normalized = _normalize(name)
    if normalized in catalog:
        return catalog[normalized]
    if re.fullmatch(r"(?:caja (?:de |por |x\s*)?)?(?:mochis?\s*)?(?:x\s*)?(?:6|12|24|seis|doce|veinticuatro)"
                    r"(?:\s+(?:mochis?|unidades?))?", normalized) and re.search(r"\b(?:caja|mochis?)\b", normalized):
        return next((item for key, item in catalog.items() if item.kind == "mochi_box"
                     and _mochi_size(key) == _mochi_size(normalized)), None)
    return None


def _chosen_count(text: str) -> int:
    count = _PACKS.search(text)
    return (_QUANTITIES.get(count[1]) or int(count[1])) if count else 1


def _has_product_evidence(product: _Product, choice: str) -> bool:
    name = _normalize(product.name)
    if product.kind == "mochi_box":
        return _mochi_size(choice) == _mochi_size(name) and bool(re.search(r"\b(?:mochis?|cajas?)\b", choice))
    if product.kind == "mochi_unit":
        return bool(re.fullmatch(r"(?:(?:quiero|llevo|me llevo) )?(?:un |1 )?mochi(?: (?:individual|suelto))?", choice))
    flavor = _FLAVOR.search(name)
    size = _SIZE.search(name)
    actual_size = _SIZE.search(choice)
    # The table includes multiple cakes with the same flavor in different lines.
    # Qualifiers on both sides prevent a traditional cake from silently replacing a gluten-free one.
    qualifiers = ("sin gluten", "sin azucar", "almendras", "arequipe", "crema de mantequilla", "tres leches",
                  "volcan", "keto", "amapola", "cuchareable")
    if not flavor or not size:
        return name in choice
    return (flavor[0] in choice and actual_size is not None and size[1] == actual_size[1]
            and all((qualifier in name) == (qualifier in choice) for qualifier in qualifiers))


def _canonical_destination(customer_text: str, proposed: str) -> str:
    local = {"cali": "Cali", "santiago de cali": "Cali", "pance": "Pance", "ciudad jardin": "Ciudad Jardín"}
    requested = _normalize(proposed)
    for text in reversed(customer_text.splitlines()):
        normalized = _normalize(text)
        if _REFUSAL.search(normalized):
            continue
        if "?" not in text and (_PICKUP.search(normalized) or normalized.strip(" .!") == "recoger"):
            return "Recogida" if _PICKUP.search(requested) or requested == "recoger" else ""
        explicit_destination = next(iter(reversed(list(_DESTINATION_CHANGE.finditer(normalized)))), None)
        destination_text = normalized[explicit_destination.end():] if explicit_destination else normalized
        zone = _DESTINATION.search(destination_text)
        if zone and ("?" not in text or _DESTINATION_CHANGE.search(normalized)):
            if zone[1] not in local:
                return "Fuera de Cali"
            if any(place not in local for place in _DESTINATION.findall(destination_text)):
                return ""
            specific = re.search(r"\b(?:pance|ciudad jardin)\b", destination_text)
            expected = local[specific[0] if specific else zone[1]]
            return expected if any(value == expected and re.search(rf"\b{alias}\b", requested)
                                   for alias, value in local.items()) else ""
        if explicit_destination:
            return ""
    return ""


def _confirmed_choice(choice: str, customer_lines: list[str]) -> bool:
    boundary = max((i + 1 for i, line in enumerate(customer_lines) if _CANCEL_ORDER.search(line)), default=0)
    literal = re.compile(rf"(?<!\w){re.escape(choice)}(?!\w)")
    last_mention = next((line for line in reversed(customer_lines[boundary:]) if literal.search(line)), "")
    return bool(last_mention and not _REFUSAL.search(last_mention))


def quote_velvet_checkout(
    draft: VelvetCheckout | dict | None, instruction: str, customer_text: str, now: datetime,
    *, payment_link: bool = False, campaign_context: bool = False,
) -> tuple[VelvetQuote | None, str]:
    """Return only amounts supported by approved prices and the customer's current choices."""
    need_items = "¿Qué producto y tamaño quieres incluir para calcular tu pedido?"
    try:
        checkout = VelvetCheckout.model_validate(draft)
    except ValidationError:
        return None, need_items
    catalog = _approved_prices(instruction)
    destination = _canonical_destination(customer_text, checkout.destination)
    if destination == "Fuera de Cali":
        return None, "Para pedidos al detal puedes recoger en nuestra sede de Cali. ¿Te serviría esa opción?"
    if not destination:
        return None, "¿En qué ciudad recibirías el pedido o prefieres recogerlo?"
    customer_lines = [_normalize(line) for line in customer_text.splitlines()]
    evidence = "\n".join(customer_lines)
    promotion = (checkout.black_week and START <= now < END
                 and (campaign_context or bool(re.search(r"\bblack week\b", evidence))))
    lines, items, kinds, seen = [], [], set(), set()
    subtotal = 0
    for entry in checkout.items:
        product = _find_product(entry.product, catalog)
        choice = _normalize(entry.evidence).strip(" .¿?¡!,")
        if (not product or product.name in seen or len(choice) < 3 or not _confirmed_choice(choice, customer_lines)
                or not _has_product_evidence(product, choice) or _chosen_count(choice) != entry.packs):
            return None, need_items
        if product.kind == "mochi_unit" and destination != "Recogida":
            return None, "Los mochis individuales se venden en el punto. ¿Prefieres una caja surtida para domicilio?"
        size = _mochi_size(_normalize(product.name)) if product.kind == "mochi_box" else None
        label = f"Caja surtida de {size} mochis ({size // 6} de cada sabor)" if size else product.name
        unit_cop = _MOCHI_PROMOTION.get(size, product.unit_cop) if promotion else product.unit_cop
        line_total = unit_cop * entry.packs
        subtotal += line_total
        lines.append(f"• {entry.packs} × {label} — {_cop(line_total)}")
        items.append({"product": product.name, "packs": entry.packs, "unit_cop": unit_cop})
        kinds.add(product.kind)
        seen.add(product.name)
    lines.append(f"Subtotal de productos: {_cop(subtotal)}")
    freight_review = destination != "Recogida" and kinds != {"mochi_box"}
    if freight_review:
        if kinds == {"cake"}:
            area = "Pance y Ciudad Jardín" if destination in {"Pance", "Ciudad Jardín"} else "Cali"
            block = instruction.partition("### B. Tarifas Domicilio Tortas")[2].split("## Condiciones", 1)[0]
            estimate = re.search(rf"\*\*{area}:\*\* ([^\n]+)", block)
            if estimate:
                lines.append(f"Domicilio en carro por separado: {estimate[1].rstrip('.')}. El equipo debe confirmar la tarifa.")
            else:
                lines.append("El equipo debe confirmar la tarifa del domicilio en carro.")
        else:
            lines.append("El equipo debe confirmar el domicilio de este pedido combinado por separado.")
        return VelvetQuote("\n".join(lines), None, True, items, destination), ""
    amount = Decimal(subtotal)
    if payment_link:
        rate = link_surcharge_percent(instruction)
        if rate is None:
            lines.append("El equipo debe confirmar el recargo antes de compartir el enlace.")
            return VelvetQuote("\n".join(lines), None, True, items, destination), ""
        surcharge = amount * rate / 100
        lines.append(f"Recargo por link ({str(rate).replace('.', ',')} %): {_cop(surcharge)}")
        amount += surcharge
        lines.append(f"Total por link: {_cop(amount)} COP")
    else:
        lines.append(f"Total de productos: {_cop(amount)} COP")
    if destination == "Cali":
        block = instruction.partition("### A. Domicilio de cajas de Mochis")[2].split("### B.", 1)[0]
        estimate = re.search(r"estimado de (\$[\d.]+) a (\$[\d.]+) COP", block, re.I)
        detail = f"entre {estimate[1]} y {estimate[2]} aprox. " if estimate else ""
        lines.append(f"Domicilio por plataforma: {detail}Se paga al repartidor al recibir.")
    elif destination != "Recogida":
        lines.append("El domicilio se paga al repartidor. El equipo puede confirmar la cobertura de tu zona.")
        return VelvetQuote("\n".join(lines), None, True, items, destination), ""
    return VelvetQuote("\n".join(lines), amount, False, items, destination), ""
