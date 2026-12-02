from datetime import datetime, timezone
from pathlib import Path

from tanaka_checkout import validated_quote


def test_itemized_retail_quote_rejects_product_the_customer_did_not_order():
    instruction = Path("src/clients/tanaka/system_instruction.txt").read_text(encoding="utf-8")
    customer = "Yoguro frutos rojos de 250ml\nArepa de yuca con queso bajo en grasa de 5 unds"
    now = datetime(2026, 12, 1, 21, 46, tzinfo=timezone.utc)
    items = [
        {"product": "Yogur Vegano Frutos Rojos Sin Azúcar Con Probióticos Tamaño Personal",
         "packs": 1, "evidence": "Yoguro frutos rojos de 250ml"},
        {"product": "Arepa de Yuca con Queso bajo en grasa, Chía y Linaza",
         "packs": 1, "evidence": "Arepa de yuca con queso bajo en grasa de 5 unds"},
    ]
    checkout = {"items": items, "destination": "Cali ciudad", "black_week": True}
    quote = validated_quote(checkout, instruction, customer, now)
    assert "Subtotal de productos: $38.000" in quote
    assert "Total: $47.000 COP" in quote
    assert "Descuento" not in quote

    fitbonos = {"product": "Fitbono: Pandebono Saludable Con Chia x 10und", "packs": 1, "evidence": "Fitbonos x10"}
    checkout["items"] = [*items, fitbonos]
    assert validated_quote(checkout, instruction, customer, now) is None
    assert "Total: $71.500 COP" in validated_quote(checkout, instruction, customer + "\nFitbonos x10", now)
