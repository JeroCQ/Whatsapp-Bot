from datetime import datetime, timezone
from pathlib import Path

from tanaka_checkout import (
    QUOTE_UNAVAILABLE, asks_order_total, order_customer_text, quote_and_clarification,
    safe_quote_clarification, selected_bold_transfer, validated_quote,
)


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


def test_quote_fallback_rejects_payment_jargon_and_a_repeated_question():
    assert safe_quote_clarification("Realiza el pago de $30.000", QUOTE_UNAVAILABLE, []) == QUOTE_UNAVAILABLE
    question = "¿Me confirmas la presentación?"
    assert safe_quote_clarification(question, QUOTE_UNAVAILABLE, []) == QUOTE_UNAVAILABLE
    detail = "¿El brownie lo quieres de 80 g o de 120 g?"
    reply = safe_quote_clarification(detail, QUOTE_UNAVAILABLE, [{"role": "model", "content": detail}])
    assert reply == QUOTE_UNAVAILABLE


def test_natural_order_accepts_a_short_pack_choice_and_uses_the_confirmed_zone():
    instruction = Path("src/clients/tanaka/system_instruction.txt").read_text(encoding="utf-8")
    history = [
        {"role": "user", "content": "¿Los pandebonos se pueden pedir?"},
        {"role": "model", "content": "¿Prefieres los FitBonos por 10 o por 20 unidades?"},
        {"role": "user", "content": "Por 20 unidades s"},
        {"role": "user", "content": "Mándame la llave"},
        {"role": "user", "content": "En Valle de Lili"},
        {"role": "user", "content": "Sii quiero la torta Red Velvet"},
    ]
    text = "Cuánto e."
    customer = order_customer_text(history, text)
    now = datetime(2026, 12, 5, 0, 23, tzinfo=timezone.utc)
    recap = "Ya quedaron elegidos los Fitbonos por 20 unidades y la torta Red Velvet individual."

    quote, _ = quote_and_clarification(None, instruction, customer, now, history=history, recap=recap)

    assert asks_order_total(text) and selected_bold_transfer(customer)
    assert "1 × FitBonos (paquete de 20) — $43.000" in quote
    assert "1 × Red Velvet individual — $23.000" in quote
    assert "Subtotal de productos: $66.000" in quote and "Domicilio — $10.000" in quote
    assert "Total: $76.000 COP" in quote and "Descuento" not in quote
    assert quote_and_clarification(None, instruction, customer + "\nQuiero incluir un brownie", now,
                                  history=history, recap=recap)[0] is None
    updated = customer + "\nAhora a Jamundí"
    quote, _ = quote_and_clarification(None, instruction, updated, now, history=history, recap=recap)
    assert "Domicilio — $20.000" in quote and "Total: $86.000 COP" in quote

    first_cart = [*history[:3], {"role": "model", "content": "Anotado el paquete de FitBonos por 20 unidades."}]
    quote, _ = quote_and_clarification({"items": []}, instruction, order_customer_text(first_cart, "En Valle de Lili"),
                                       now, history=first_cart, recap="Para confirmar tu pago.")
    assert "Total: $53.000 COP" in quote


def test_red_velvet_cannot_multiply_a_singular_order_by_a_model_quantity():
    instruction = Path("src/clients/tanaka/system_instruction.txt").read_text(encoding="utf-8")
    customer = "Quiero la torta Red Velvet"
    checkout = {"items": [{"product": "RED VELVET", "packs": 20, "evidence": customer}], "destination": "Recogida"}
    assert validated_quote(checkout, instruction, customer, datetime(2026, 12, 5, tzinfo=timezone.utc)) is None
