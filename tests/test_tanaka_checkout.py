from datetime import datetime, timezone
import unittest

from tanaka_checkout import (
    QUOTE_UNAVAILABLE, asks_order_total, order_customer_text, quote_and_clarification,
    safe_quote_clarification, selected_bold_transfer, validated_quote,
)


TARIFF = """
| Panadería | Fitbono: Pandebono Saludable Con Chia x 10und | $24.500 | — |
| Panadería | Fitbono: Pandebono Saludable Con Chia x 20und | $43.000 | — |
| Postres | RED VELVET | $23.000 | — |
| Postres | Brownie Keto sin azucar 120gr | $23.000 | — |
| Yogures | Yogur Vegano Frutos Rojos Sin Azúcar Con Probióticos Tamaño Personal | $13.000 | — |
| Arepas | Arepa de Yuca con Queso bajo en grasa, Chía y Linaza | $25.000 | — |

* **Valor del domicilio en Cali:**
  * **Cali ciudad:** $9.000
  * **Valle de Lili:** $10.000
  * **Jamundí:** $20.000
"""


def test_itemized_retail_quote_rejects_product_the_customer_did_not_order():
    customer = "Yoguro frutos rojos de 250ml\nArepa de yuca con queso bajo en grasa de 5 unds"
    now = datetime(2026, 12, 1, 21, 46, tzinfo=timezone.utc)
    items = [
        {"product": "Yogur Vegano Frutos Rojos Sin Azúcar Con Probióticos Tamaño Personal",
         "packs": 1, "evidence": "Yoguro frutos rojos de 250ml"},
        {"product": "Arepa de Yuca con Queso bajo en grasa, Chía y Linaza",
         "packs": 1, "evidence": "Arepa de yuca con queso bajo en grasa de 5 unds"},
    ]
    checkout = {"items": items, "destination": "Cali ciudad", "black_week": True}
    quote = validated_quote(checkout, TARIFF, customer, now)
    assert "Subtotal de productos: $38.000" in quote
    assert "Total: $47.000 COP" in quote
    assert "Descuento" not in quote

    fitbonos = {"product": "Fitbono: Pandebono Saludable Con Chia x 10und", "packs": 1, "evidence": "Fitbonos x10"}
    checkout["items"] = [*items, fitbonos]
    assert validated_quote(checkout, TARIFF, customer, now) is None
    assert "Total: $71.500 COP" in validated_quote(checkout, TARIFF, customer + "\nFitbonos x10", now)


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

    quote, _ = quote_and_clarification(None, TARIFF, customer, now, history=history, recap=recap)

    assert asks_order_total(text) and selected_bold_transfer(customer)
    assert "1 × FitBonos (paquete de 20) — $43.000" in quote
    assert "1 × Red Velvet individual — $23.000" in quote
    assert "Subtotal de productos: $66.000" in quote and "Domicilio — $10.000" in quote
    assert "Total: $76.000 COP" in quote and "Descuento" not in quote
    assert quote_and_clarification(None, TARIFF, customer + "\nQuiero incluir un brownie", now,
                                  history=history, recap=recap)[0] is None
    updated = customer + "\nAhora a Jamundí"
    quote, _ = quote_and_clarification(None, TARIFF, updated, now, history=history, recap=recap)
    assert "Domicilio — $20.000" in quote and "Total: $86.000 COP" in quote

    first_cart = [*history[:3], {"role": "model", "content": "Anotado el paquete de FitBonos por 20 unidades."}]
    quote, _ = quote_and_clarification({"items": []}, TARIFF, order_customer_text(first_cart, "En Valle de Lili"),
                                       now, history=first_cart, recap="Para confirmar tu pago.")
    assert "Total: $53.000 COP" in quote


def test_red_velvet_cannot_multiply_a_singular_order_by_a_model_quantity():
    customer = "Quiero la torta Red Velvet"
    checkout = {"items": [{"product": "RED VELVET", "packs": 20, "evidence": customer}], "destination": "Recogida"}
    assert validated_quote(checkout, TARIFF, customer, datetime(2026, 12, 5, tzinfo=timezone.utc)) is None


def test_return_to_ai_keeps_the_same_total_with_a_draft_or_a_recap():
    history = [
        {"role": "model", "content": "¿Prefieres los FitBonos por 10 o por 20 unidades?"},
        {"role": "user", "content": "Por 20 unidades"},
        {"role": "user", "content": "Quiero la torta Red Velvet"},
        {"role": "user", "content": "En Valle de Lili"},
        {"role": "system", "content": "RESOLVED: CRM case closed; AI control restored."},
    ]
    customer = order_customer_text(history, "¿Cuánto pago en total?")
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    draft = {"items": [
        {"product": "Fitbonos", "packs": 20, "evidence": "Por 20 unidades"},
        {"product": "Torta Red Velvet individual", "packs": 1, "evidence": "Quiero la torta Red Velvet"},
    ], "destination": "Cali ciudad"}
    recap = "Ya quedaron elegidos los FitBonos por 20 unidades y la torta Red Velvet individual."

    structured, _ = quote_and_clarification(draft, TARIFF, customer, now, history=history)
    conversational, _ = quote_and_clarification(None, TARIFF, customer, now, history=history, recap=recap)

    assert "Total: $76.000 COP" in structured
    assert conversational == structured


def load_tests(_loader, _standalone, _pattern):
    """Run the existing checkout regressions with the production Python dependencies."""
    checks = (
        test_itemized_retail_quote_rejects_product_the_customer_did_not_order,
        test_order_evidence_keeps_earlier_choices_in_current_order_only,
        test_quote_fallback_rejects_payment_jargon_and_a_repeated_question,
        test_natural_order_accepts_a_short_pack_choice_and_uses_the_confirmed_zone,
        test_red_velvet_cannot_multiply_a_singular_order_by_a_model_quantity,
        test_return_to_ai_keeps_the_same_total_with_a_draft_or_a_recap,
    )
    return unittest.TestSuite(unittest.FunctionTestCase(check) for check in checks)
