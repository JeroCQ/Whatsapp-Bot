from datetime import datetime, timezone
from pathlib import Path

from tanaka_checkout import QUOTE_UNAVAILABLE, order_customer_text, safe_quote_clarification, validated_quote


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


def test_order_evidence_keeps_earlier_choices_in_current_order_only():
    history = [
        {"role": "user", "content": "Un brownie"},
        {"role": "system", "content": "RESOLVED: atendido"},
        {"role": "user", "content": "Un paquete de almojábanas"},
        *[{"role": "system", "content": "Aviso interno"}] * 22,
        {"role": "model", "content": "También tenemos pandebonos"},
    ]
    assert order_customer_text(history, "Sí, de 10") == "Un paquete de almojábanas\nSí, de 10"


def test_quote_fallback_rejects_payment_or_jargon_and_explains_instead_of_repeating():
    assert safe_quote_clarification("Realiza el pago de $30.000", QUOTE_UNAVAILABLE, []) == QUOTE_UNAVAILABLE
    question = "¿Me confirmas la presentación?"
    assert safe_quote_clarification(question, QUOTE_UNAVAILABLE, []) == QUOTE_UNAVAILABLE
    detail = "¿El brownie lo quieres de 80 g o de 120 g?"
    reply = safe_quote_clarification(detail, QUOTE_UNAVAILABLE, [{"role": "model", "content": detail}])
    assert "peso" in reply and detail not in reply
