from datetime import datetime, timedelta, timezone
import unittest

from checkout_payment import CheckoutIntent, payment_destination, verified_total
from tanaka_checkout import (
    QUOTE_UNAVAILABLE, asks_order_total, checkout_snapshot_is_current, checkout_snapshot_was_changed, delivery_only_reply,
    order_customer_text, quote_and_clarification, quote_with_snapshot, reuse_checkout_snapshot,
    safe_quote_clarification, selected_bold_transfer, validated_quote, verified_snapshot_quote,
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


def test_shipping_reply_uses_the_selected_tariff_and_ignores_other_intents():
    prior = [{"role": "model", "content": "¿En qué barrio o ciudad sería el domicilio?"}]
    assert "$10.000" in delivery_only_reply("En Valle de Lili", TARIFF, history=prior)
    assert not delivery_only_reply("En Bogotá", TARIFF, history=prior)
    assert not delivery_only_reply("En Valle de Lili\nAgrega otro brownie", TARIFF, history=prior)
    assert not delivery_only_reply("En La Gran Colombia", TARIFF, history=[{"role": "model", "content": "¿Confirmas tu nombre?"}])


def test_implicit_payment_destination_preserves_verified_quote_and_uses_the_current_business():
    now = datetime(2026, 12, 7, 21, 27, tzinfo=timezone.utc)
    initial = [{"id": 11, "role": "user", "content": "Quiero la torta Red Velvet"},
               {"id": 12, "role": "user", "content": "En Valle de Lili"}]
    for row in initial:
        row["created_at"] = (now - timedelta(minutes=4)).isoformat()
    draft = {"items": [{"product": "RED VELVET", "packs": 1, "evidence": initial[0]["content"]}], "destination": "Valle de Lili"}
    _, _, snapshot = quote_with_snapshot(draft, TARIFF, order_customer_text(initial, initial[-1]["content"]),
                                          now, history=initial, current_text=initial[-1]["content"])
    assert snapshot
    for text in ("No me enviaron los datos", "A dónde envío la transferencia", "Número de cuenta"):
        history = [*initial, {"id": 13, "role": "user", "content": text, "created_at": now.isoformat()}]
        intent = CheckoutIntent(action="destination", method="transfer", cart_unchanged=True)
        quote = verified_snapshot_quote(snapshot, TARIFF, now, history=history, current_text=text, cart_unchanged=intent.cart_unchanged)
        assert verified_total(quote) == 33000
        assert payment_destination("Cuenta de Ahorros Bancolombia 000-012345-12**\n**@boldTEST01**", intent.method) == (
            "bold", "Puedes transferir a nuestra llave Bold @boldTEST01.")
    assert payment_destination("**Cuenta de Ahorros Bancolombia 123-123456-12**", "transfer")[0] == "bancolombia"
    assert payment_destination("Medios inexistentes", "transfer") is None
    edit = "Quita la Red Velvet"
    assert verified_snapshot_quote(snapshot, TARIFF, now, history=[*initial, {"id": 13, "role": "user", "content": edit,
        "created_at": now.isoformat()}], current_text=edit, cart_unchanged=True) is None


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
    assert order_customer_text([*history, {"role": "user", "content": "Quiero otro pedido"}], "Una arepa") == "Una arepa"
    assert order_customer_text([*history, {"role": "user", "content": "Quisiera hacer otro pedido"}], "Una arepa") == "Una arepa"


def test_quote_does_not_use_old_named_product_evidence_after_a_clear_removal():
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    first_choice = "Quiero el brownie de 120 gramos"
    draft = {"items": [{"product": "Brownie Keto sin azucar 120gr", "packs": 1, "evidence": first_choice}],
             "destination": "Recogida"}
    customer = first_choice + "\nQuita el brownie"
    assert validated_quote(draft, TARIFF, customer, now) is None
    assert "Total: $23.000 COP" in validated_quote(draft, TARIFF, customer + "\nSí, agrega el brownie", now)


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


def test_verified_checkout_snapshot_reprices_only_the_unchanged_current_order():
    now = datetime(2026, 12, 5, 16, tzinfo=timezone.utc)

    def turn(source_id, role, text):
        return {"id": source_id, "created_at": (now + timedelta(seconds=source_id)).isoformat(),
                "role": role, "content": text}

    initial = [turn(1, "user", "Quiero FitBonos x20"), turn(2, "user", "En Valle de Lili")]
    draft = {"items": [{"product": "FitBonos x20", "packs": 1, "evidence": "Quiero FitBonos x20"}],
             "destination": "Valle de Lili"}
    quote, _, snapshot = quote_with_snapshot(draft, TARIFF, order_customer_text(initial, "En Valle de Lili"),
                                              now + timedelta(seconds=3), history=initial, current_text="En Valle de Lili")
    assert "Total: $53.000 COP" in quote
    assert snapshot["items"] == [{"product": "Fitbono: Pandebono Saludable Con Chia x 20und", "packs": 1}]
    assert snapshot["destination"] == "Valle de Lili" and snapshot["anchor_id"] == 2

    total = "¿Cuánto pago en total?"
    later = [*initial, turn(3, "system", "RESOLVED: CRM case closed; AI control restored."),
             turn(4, "user", "¿Cómo se preparan?"), turn(5, "user", total)]
    observed = now + timedelta(seconds=8)
    assert not checkout_snapshot_was_changed(snapshot, TARIFF, history=later, current_text=total)
    reply = reuse_checkout_snapshot(snapshot, total, TARIFF.replace("$43.000", "$46.000"), observed, history=later)
    assert "Total: $56.000 COP" in reply
    assert reuse_checkout_snapshot(snapshot, "¿Cómo se preparan?", TARIFF, observed, history=later) is None
    assert not checkout_snapshot_is_current(snapshot, TARIFF, observed, history=later[2:])

    change = [*later, turn(6, "user", "Mejor recoger"), turn(7, "user", total)]
    assert checkout_snapshot_was_changed(snapshot, TARIFF, history=change, current_text=total)
    assert reuse_checkout_snapshot(snapshot, total, TARIFF, observed, history=change) is None
    pictured = {"id": 3, "role": "user", "content": "[Archivo/image] 2 de estos",
                "metadata": {"photo_triage": {"kind": "known_product",
                                             "product_name": "Pan de Yuca Fit con Cúrcuma y Chía x 10 und"}}}
    assert checkout_snapshot_was_changed(snapshot, TARIFF, history=[*initial, pictured], current_text=total)

    offer = [*later[:4], turn(5, "model", "Tiene queso. ¿Te agrego un brownie?"),
             turn(6, "user", "Sí"), turn(7, "user", total)]
    assert reuse_checkout_snapshot(snapshot, total, TARIFF, observed, history=offer) is None


def load_tests(_loader, _standalone, _pattern):
    """Run the existing checkout regressions with the production Python dependencies."""
    checks = (
        test_itemized_retail_quote_rejects_product_the_customer_did_not_order,
        test_order_evidence_keeps_earlier_choices_in_current_order_only,
        test_quote_does_not_use_old_named_product_evidence_after_a_clear_removal,
        test_quote_fallback_rejects_payment_jargon_and_a_repeated_question,
        test_natural_order_accepts_a_short_pack_choice_and_uses_the_confirmed_zone,
        test_red_velvet_cannot_multiply_a_singular_order_by_a_model_quantity,
        test_return_to_ai_keeps_the_same_total_with_a_draft_or_a_recap,
        test_verified_checkout_snapshot_reprices_only_the_unchanged_current_order,
    )
    return unittest.TestSuite(unittest.FunctionTestCase(check) for check in checks)
