from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from commercial_intents import (
    DEFAULT_CATALOG_FOLLOW_UP_MESSAGE,
    TANAKA_PRODUCTS_OFFER,
    TANAKA_PORTFOLIO_REMINDER,
    b2b_actions,
    b2b_reason,
    follow_up_delivery_text,
    follow_up_plan,
    is_terminal_customer_message,
    normalize_follow_up_message,
    tanaka_portfolio_answer,
)
from follow_up_policy import resolve_follow_up_schedule
from queue_client import follow_up_delay_seconds


def test_maquila_and_distribution_are_deterministic_b2b_synonyms():
    assert b2b_reason("Quisiera saber si uds maquilan productos") == "B2B_HIGH_VALUE: interés en maquila"
    assert b2b_reason("Me gustaría ser distribuidor") == "B2B_HIGH_VALUE: interés en distribución"
    for text in (
        "fabricación para terceros", "producción para terceros", "marca blanca",
        "private label", "mayorista", "venta al por mayor", "revendedor",
        "compra empresarial", "grandes cantidades para mi negocio",
    ):
        assert b2b_reason(text), text


def test_maquila_and_distributor_each_emit_one_catalog_and_one_handoff_reason():
    available = {"catalogo_tanaka", "catalogo_distibuidores"}
    for text in ("Quisiera saber si uds maquilan productos", "Me gustaría ser distribuidor"):
        reason, files = b2b_actions(text, available)
        assert reason and reason.startswith("B2B_HIGH_VALUE:")
        assert files == ["catalogo_distibuidores"]


def test_catalog_stage_replaces_first_response_and_has_two_distinct_attempts():
    first = follow_up_plan("Hola, ¿qué buscas?", [])
    catalog = follow_up_plan("Te comparto opciones", ["catalogo_distibuidores"])
    assert first.stage == "FIRST_RESPONSE"
    assert first.delays_minutes == (120, 235)
    assert catalog.stage == "CATALOG_SENT"
    assert catalog.delays_minutes == (120, 235)
    assert all("catálogo" not in message.lower() or "viste" in message.lower() for message in catalog.messages)


@pytest.mark.parametrize(
    ("catalog_id", "custom_message"),
    [
        ("catalogo_memos", "¿Qué queso te interesa y cuántas libras necesitas?"),
        ("catalogo_mochis", "¿Prefieres tus mochis para probar o para compartir?"),
        ("catalogo_tanaka", "¿Cuántos paquetes de arepas quisieras llevar?"),
        ("catalogo_acme", "¿Qué modelo de lámpara te gustó para tu espacio?"),
    ],
    ids=["memos", "velvet", "tanaka", "future_business"],
)
def test_catalog_follow_up_keeps_each_business_custom_message(catalog_id, custom_message):
    plan = follow_up_plan("Te comparto las opciones", [catalog_id], f"  {custom_message}\n")

    assert plan.stage == "CATALOG_SENT"
    assert plan.delays_minutes == (120, 235)
    assert plan.messages[0] == custom_message and plan.messages[1] != custom_message


@pytest.mark.parametrize("model_message", [None])
def test_catalog_follow_up_without_custom_text_uses_business_neutral_fallback(model_message):
    plan = follow_up_plan("Te comparto las opciones", ["catalogo_acme"], model_message)

    assert plan.messages[0] == DEFAULT_CATALOG_FOLLOW_UP_MESSAGE
    assert "panadería" not in DEFAULT_CATALOG_FOLLOW_UP_MESSAGE.lower()
    assert "postres" not in DEFAULT_CATALOG_FOLLOW_UP_MESSAGE.lower()
    assert "precio" not in DEFAULT_CATALOG_FOLLOW_UP_MESSAGE.lower()


def test_follow_up_normalization_preserves_legitimate_custom_bakery_context():
    custom_message = "¿Cuántos kilos de queso necesitas para tu panadería?"

    assert normalize_follow_up_message(custom_message) == custom_message
    plan = follow_up_plan("Te comparto nuestros quesos", ["catalogo_memos"], custom_message)
    assert plan.messages[0] == custom_message


def test_catalog_follow_up_replaces_exact_obsolete_model_text():
    obsolete_message = (
        "¿Viste alguna opción que te gustara? Dime si prefieres panadería o postres "
        "y te recomiendo dos opciones con precio 😊"
    )
    plan = follow_up_plan("Te comparto las opciones", ["catalogo_memos"], obsolete_message)

    assert plan.messages[0] == DEFAULT_CATALOG_FOLLOW_UP_MESSAGE


def test_payment_stage_requires_accepted_instructions_and_an_order_reference():
    incomplete = follow_up_plan("¿En qué barrio estás?", [], "Solo me falta tu barrio. ¿Dónde te encuentras?")
    payment = follow_up_plan("Tu total es $32.000. ¿Cómo deseas pagar?", [])
    ready = follow_up_plan("Puedes transferir con los datos enviados.", [], payment_quote_id="test-quote")
    assert incomplete.stage == "INCOMPLETE_INTENT"
    assert incomplete.delays_minutes == (120, 235)
    assert incomplete.messages[0] == "Solo me falta tu barrio. ¿Dónde te encuentras?"
    assert payment.stage != "PAYMENT_PENDING"
    assert ready.stage == "PAYMENT_PENDING" and ready.payment_quote_id == "test-quote"
    assert ready.delays_minutes == (120, 235)


def test_tanaka_reminder_is_due_after_two_hours_and_limits_checkout_repeats():
    first = "¿Te ayudo a elegir según lo que buscas?"
    plan = follow_up_plan("Te comparto las opciones", ["catalogo_tanaka"], first, business_id="tanaka")
    assert plan.delays_minutes == (120, 235)
    assert plan.messages[0] == first
    assert plan.contextual_close_attempt == 2 and plan.messages[1] == ""
    assert follow_up_delivery_text(first, business_id="tanaka", stage=plan.stage, attempt=3) == ""
    assert follow_up_delivery_text(first, business_id="tanaka", stage=plan.stage, attempt=4) == ""
    assert follow_up_delivery_text(first, business_id="velvet", stage=plan.stage, attempt=2) == first
    incomplete = follow_up_plan("¿Me confirmas el barrio?", [], first, business_id="tanaka")
    payment = follow_up_plan("Puedes transferir con los datos enviados.", [], business_id="tanaka", payment_quote_id="test-quote")
    assert incomplete.stage == "INCOMPLETE_INTENT" and incomplete.delays_minutes == (120, 235)
    assert payment.stage == "PAYMENT_PENDING" and payment.delays_minutes == (120, 235)
    assert follow_up_delivery_text(payment.messages[1], business_id="tanaka", stage=payment.stage, attempt=2) == payment.messages[1]
    assert follow_up_plan("Te comparto el catálogo", ["catalogo_tanaka"], "", business_id="tanaka") is None


def test_portfolio_reminder_and_contextual_close_stay_inside_four_hours():
    portfolio = follow_up_plan("¿Te ayudo a armar tu pedido saludable?", ["catalogo_tanaka"], business_id="tanaka")
    assert portfolio.contextual_close_attempt == 2
    colombia = ZoneInfo("America/Bogota")
    inbound = datetime(2026, 12, 1, 9, 0, tzinfo=colombia)
    eligible = resolve_follow_up_schedule(portfolio, inbound, inbound + timedelta(hours=4), business_id="tanaka")
    assert [item.send_at for item in eligible] == [inbound + timedelta(minutes=120), inbound + timedelta(minutes=235)]
    evening = inbound.replace(hour=15)
    eligible = resolve_follow_up_schedule(portfolio, evening, evening + timedelta(hours=4), business_id="tanaka")
    assert len(eligible) == 1 and eligible[0].send_at == evening + timedelta(hours=2)


def test_tanaka_opening_reminds_once_and_a_yes_needs_the_portfolio_offer():
    plan = follow_up_plan(TANAKA_PRODUCTS_OFFER, [], business_id="tanaka")
    assert plan.delays_minutes == (120, 235) and plan.messages[0] == TANAKA_PORTFOLIO_REMINDER
    offer = {"role": "model", "content": TANAKA_PRODUCTS_OFFER}
    assert tanaka_portfolio_answer("Sí, porfa", [offer]) is True
    assert tanaka_portfolio_answer("No, gracias", [offer]) is False
    assert tanaka_portfolio_answer("Sí", [{"role": "model", "content": "¿Pagas por transferencia?"}]) is None
    assert follow_up_plan(TANAKA_PRODUCTS_OFFER, [], customer_message="No, gracias", business_id="tanaka") is None


def test_tanaka_product_choice_keeps_varied_follow_ups_without_late_messages():
    plan = follow_up_plan(
        "Tenemos FitBonos de 10 o 20, y arepas de yuca o de plátano. ¿Cuáles te gustaría llevar?",
        [], "¿Te ayudo a elegir la presentación?",
        customer_message="¡Hola! Quiero pedir pandebonos y arepas.", business_id="tanaka",
    )
    assert plan.stage == "FIRST_RESPONSE"
    assert plan.delays_minutes == (120, 235)
    assert plan.messages[0] == "¿Te ayudo a elegir la presentación?"
    colombia = ZoneInfo("America/Bogota")
    inbound = datetime(2026, 12, 2, 15, 36, tzinfo=colombia)
    scheduled = resolve_follow_up_schedule(plan, inbound, inbound + timedelta(hours=4), business_id="tanaka")
    assert len(scheduled) == 1 and scheduled[0].send_at == inbound + timedelta(hours=2)


def test_deferred_delivery_is_resumed_at_next_service_opening():
    plan = follow_up_plan("Te atendemos mañana", [], not_before=datetime(2026, 10, 19, 8))
    assert plan.stage == "DEFERRED_DELIVERY"
    assert plan.delays_minutes == (-1,)


def test_rejection_payment_and_close_are_terminal():
    for text in ("No gracias", "No me escriban", "Ya pagué", "Adjunto el comprobante", "Pedido confirmado", "venta cerrada"):
        assert is_terminal_customer_message(text)


def test_service_window_moves_attempt_and_never_sends_at_night():
    now = datetime(2026, 9, 29, 17, 55, tzinfo=ZoneInfo("America/Bogota"))
    assert follow_up_delay_seconds(10, {}, now) == 14 * 60 * 60 + 5 * 60


def test_attempt_claim_is_idempotent_and_sequence_token_stays_active():
    import queue_client
    import fakeredis
    queue = type("Queue", (), {"connection": fakeredis.FakeRedis()})()
    queue.connection.set("whatsapp-follow-up-token:57300", "token")
    with patch.object(queue_client, "get_queue", return_value=queue):
        assert queue_client.claim_follow_up_attempt("57300", "token", "CATALOG_SENT", 1)
        assert not queue_client.claim_follow_up_attempt("57300", "token", "CATALOG_SENT", 1)
        assert queue_client.claim_follow_up_attempt("57300", "token", "CATALOG_SENT", 2)
