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


FINAL_TOTAL = re.compile(r"\b(?:subtotal|total(?:es)?|a pagar)\b[^$\n]{0,45}\$\s*\d", re.I)
MONEY = re.compile(r"\$\s*\d|\b\d[\d.]*\s*COP\b", re.I)


def _normalize(value):
    return " ".join(unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower().split())


def _cop(value):
    return f"${value:,}".replace(",", ".")


def validated_quote(draft, instruction, customer_text, now):
    """Return a verified itemized quote, or no result when evidence is incomplete."""
    try:
        checkout = RetailCheckout.model_validate(draft)
    except ValidationError:
        return None
    tariff = {name: (category, price) for category, name, price in re.findall(
        r"^\|\s*([^|\n]+?)\s*\|\s*([^|\n]+?)\s*\|\s*\$([\d.]+)\s*\|[^|\n]+\|",
        instruction.split("### Maquila por mayor", 1)[0],
        re.M,
    )}
    shipping_start = instruction.partition("**Valor del domicilio en Cali:**")[2]
    rates = dict(re.findall(r"\* \*\*([^*\n]+):\*\* \$([\d.]+)", shipping_start.split("\n\n", 1)[0]))
    delivery = 0 if checkout.destination == "Recogida" else rates.get(checkout.destination)
    if delivery is None:
        return None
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
            return None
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
    return "\n".join(lines)
