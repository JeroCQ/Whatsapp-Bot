"""Run the actual model-output routing with synthetic Gemini/DB providers."""
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest


@pytest.fixture
def routed_bot(monkeypatch, request):
    business = getattr(request, "param", "memos")
    for key, value in {"BUSINESS_ID": business, "SUPABASE_URL": "https://example.supabase.co",
        "SUPABASE_KEY": "test-key", "WA_VERIFY_TOKEN": "test", "WA_TOKEN": "test",
        "WA_PHONE_NUMBER_ID": "test", "GEMINI_API_KEY": "test"}.items():
        monkeypatch.setenv(key, value)
    from config import config
    import database
    from google import genai
    from file_catalog import PresavedFile

    monkeypatch.setattr(config, "BUSINESS_ID", business)
    monkeypatch.setattr(config, "PRESAVED_FILES_JSON", "[]")
    # These legacy contracts exercise the configured Chatwoot/handoff mode.
    monkeypatch.setattr(config, "CHATWOOT_ENABLED", True)
    monkeypatch.setattr(database, "get_catalog_assets", lambda: [])
    client_options = {}
    def client_factory(**kwargs):
        client_options.update(kwargs)
        return object()
    monkeypatch.setattr(genai, "Client", client_factory)
    path = Path(__file__).resolve().parents[1] / "bot.py"
    spec = importlib.util.spec_from_file_location("_audit_bot_contract", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    catalog_id = "catalogo_mochis_mayorista" if business == "velvet" else "catalogo_memos"
    description = "Mochis al por mayor" if business == "velvet" else "Catálogo general de quesos"
    module.FILE_CATALOG[catalog_id] = PresavedFile(catalog_id, description, "document", link="https://example.test/catalog.pdf")
    monkeypatch.setattr(module, "refresh_managed_catalogs", lambda: module.FILE_CATALOG)
    monkeypatch.setattr(module, "get_or_create_customer_state", lambda *a: {"is_paused": False, "current_state": "GREETING"})
    monkeypatch.setattr(module, "get_message_logs", lambda *a, **k: [])
    monkeypatch.setattr(module, "has_successful_file_delivery", lambda *a: False)
    monkeypatch.setattr(module, "update_conversation_memory", lambda *a: None)
    monkeypatch.setattr(module, "save_message_log", lambda *a: None)
    pauses = []
    monkeypatch.setattr(module, "pause_bot_for_handoff", lambda *a: pauses.append(a))

    def route(text, data):
        monkeypatch.setattr(module, "_call_gemini", lambda *a: types.SimpleNamespace(text=json.dumps(data)))
        return module.process_message_logic("57300", text)
    route.module = module
    route.client_options = client_options
    return route, pauses


@pytest.mark.parametrize("routed_bot", ["tanaka", "memos", "velvet", "briosos"], indirect=True)
def test_receipt_requires_human_when_no_data_is_missing(routed_bot, monkeypatch):
    from observability import message_trace
    from payment_reviews import __name__ as payment_module

    route, pauses = routed_bot
    module = route.module
    monkeypatch.setattr(module, "human_handoffs_enabled", lambda *_: True)
    monkeypatch.setattr(payment_module + ".parallel_payment_review_enabled", lambda *_: True)
    monkeypatch.setattr(payment_module + ".payment_review_context", lambda *_: {"source_message_id": 1, "status": "pending"})
    monkeypatch.setattr(module, "get_message_logs", lambda *_, **__: [
        {"id": 1, "role": "user", "content": "[Imagen]", "metadata": {"source_event_id": "receipt"}},
    ])
    monkeypatch.setattr(module, "_call_gemini", lambda *_: types.SimpleNamespace(text=json.dumps({
        "response": "Gracias por enviarlo.", "missing_checkout_fields": [], "trigger_handoff": False,
    })))
    with message_trace(source_event_id="receipt", photo_triage={"kind": "possible_receipt"}):
        turn = module.process_message_logic("573110000100", "", is_image=True, log_inbound=False)
    assert turn.handoff_requested and len(pauses) == 1
    assert "revisar el abono" in turn.response and "registrará la orden" in turn.response


@pytest.mark.parametrize("routed_bot", ["tanaka"], indirect=True)
def test_tanaka_replies_to_a_correction_without_reasking_the_known_location(routed_bot, monkeypatch):
    route, pauses = routed_bot
    message = "Ya te dije que es Valle de Lili. ¿Se pueden preparar en la waflera?"
    messages = [
        {"role": "user", "content": "Barrio: Valle de Lili"},
        {"role": "model", "content": "¿En qué barrio te encuentras?"},
        {"role": "user", "content": message},
    ]
    monkeypatch.setattr(route.module, "get_message_logs", lambda *_, **kwargs: messages if kwargs["reply_context"] else [])
    turn = route(message, {"response": "Sí, puedes prepararlas en una waflera. ¿En qué barrio estás?"})

    assert "puedes prepararlas en una waflera" in turn.response
    assert "barrio" not in turn.response.lower()
    assert "known_fact_request_removed" in turn.reply_quality
    assert turn.follow_up_message == "" and not pauses


@pytest.mark.parametrize("routed_bot", ["tanaka"], indirect=True)
def test_tanaka_reuses_the_verified_cart_after_a_preparation_question(routed_bot, monkeypatch):
    from datetime import datetime, timedelta, timezone

    route, pauses = routed_bot
    module = route.module
    now = datetime.now(timezone.utc)
    messages = [
        {"role": "user", "content": "Quiero un brownie", "id": 1, "created_at": (now - timedelta(minutes=3)).isoformat()},
        {"role": "user", "content": "En Valle de Lili", "id": 2, "created_at": (now - timedelta(minutes=2)).isoformat()},
    ]
    monkeypatch.setattr(module, "get_message_logs", lambda *_, **kwargs: messages if kwargs["reply_context"] else [])
    memory = {}
    monkeypatch.setattr(module, "update_conversation_memory", lambda _, facts, summary, **kw: memory.update(facts))
    selected = {"items": [{"product": "Brownie Keto sin azucar 120gr", "packs": 1, "evidence": "Quiero un brownie"}],
                "destination": "Valle de Lili"}
    quote = route("En Valle de Lili", {"response": "El total de tu pedido", "checkout": selected})
    assert "Total: $33.000 COP" in quote.response and memory["_tanaka_checkout"]["anchor_id"] == 2

    messages.extend([
        {"role": "system", "content": "RESOLVED: CRM case closed; AI control restored."},
        {"role": "user", "content": "¿Cómo se conserva?", "id": 3, "created_at": now.isoformat()},
        {"role": "model", "content": "El brownie se conserva refrigerado."},
        {"role": "user", "content": "¿Cuánto es en total?", "id": 4, "created_at": now.isoformat()},
    ])
    monkeypatch.setattr(module, "get_or_create_customer_state", lambda *_: {"is_paused": False, "customer_data": memory})
    monkeypatch.setattr(module, "_call_gemini", lambda *_: pytest.fail("A validated order already supplies the total"))
    reused = module.process_message_logic("57300", "¿Cuánto es en total?")
    assert "Total: $33.000 COP" in reused.response
    assert reused.reply_quality == ("verified_order_reused",) and not pauses


@pytest.mark.parametrize("routed_bot", ["tanaka"], indirect=True)
def test_tanaka_preserves_the_selection_when_an_edit_invalidates_the_quote(routed_bot, monkeypatch):
    from datetime import datetime, timedelta, timezone

    route, pauses = routed_bot
    module = route.module
    anchor = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    memory = {
        "_tanaka_checkout": {
            "version": 1, "selection_confidence": "verified", "anchor_id": 1, "anchor_at": anchor,
            "items": [{"product": "Brownie Keto sin azucar 120gr", "packs": 1}],
            "destination": "Valle de Lili", "delivery_on_receipt": False, "black_week": False,
        },
        "_chatty_checkout": {"accepted": True, "total_cop": 33000},
    }
    stored = []
    message = "Agrega una Red Velvet"
    history = [
        {"role": "user", "id": 1, "created_at": anchor, "content": "Quiero un brownie"},
        {"role": "user", "id": 2, "content": message},
    ]
    monkeypatch.setattr(module, "get_or_create_customer_state", lambda *_: {"is_paused": False, "customer_data": memory})
    monkeypatch.setattr(module, "get_message_logs", lambda *args, **kwargs: history)
    monkeypatch.setattr(module, "update_conversation_memory", lambda _, facts, summary, **kwargs: stored.append((facts, summary)))
    turn = route(message, {"response": "¿La prefieres individual?"})

    data, summary = stored[-1]
    assert "_tanaka_checkout" not in data and "_chatty_checkout" not in data
    assert data["_tanaka_selection_before_edit"]["items"] == [{"product": "Brownie Keto sin azucar 120gr", "packs": 1}]
    assert "1 × Brownie" in summary and "pendiente de actualizar" in summary and "$" not in summary
    assert "$33.000" not in turn.response and not pauses


@pytest.mark.parametrize("text,finish,reason", [
    (None, "STOP", "empty_response"),
    ('{"response":', "MAX_TOKENS", "truncated_response"),
    ('{"response":', "STOP", "invalid_json_response"),
    ('{"response":"Hola","trigger_handoff":"false"}', "STOP", "invalid_reply_fields"),
])
def test_gemini_response_failure_records_reason_without_second_call(routed_bot, monkeypatch, capsys, text, finish, reason):
    route, pauses = routed_bot
    calls = []
    def generate(*args):
        calls.append(args[0])
        return types.SimpleNamespace(text=text, candidates=[types.SimpleNamespace(finish_reason=finish)])
    monkeypatch.setattr(route.module, "_call_gemini", generate)
    turn = route.module.process_message_logic("57300", "¿Cómo se prepara el producto?")

    assert calls == ["message_logic"]
    assert len(pauses) == 1 and turn.handoff_requested
    assert f'"response_issue": "{reason}"' in capsys.readouterr().out


@pytest.mark.parametrize("routed_bot", ["tanaka", "memos", "velvet", "briosos"], indirect=True)
@pytest.mark.parametrize("question", ["Qué productos tienes?", "Tienes catálogo?"])
def test_new_customer_request_is_not_cancelled_by_historical_delivery(routed_bot, monkeypatch, question):
    from file_catalog import PresavedFile

    route, _ = routed_bot
    identity = "catalogo_" + route.module.config.BUSINESS_ID
    route.module.FILE_CATALOG.clear()
    route.module.FILE_CATALOG[identity] = PresavedFile(identity, "Catálogo general", "document", link="https://example.test/catalog.pdf")
    monkeypatch.setattr(route.module, "has_successful_file_delivery", lambda *_: True)
    turn = route(question, {"response": "Te comparto nuestro catálogo. ¿Qué producto te interesa?",
                            "requested_files": [identity], "trigger_handoff": False})
    if route.module.config.BUSINESS_ID == "tanaka" and question == "Qué productos tienes?":
        assert not turn.requested_files and turn.response.endswith(route.module.TANAKA_PRODUCTS_OFFER)
        return
    if route.module.config.BUSINESS_ID == "memos":
        assert not turn.requested_files and "*Precios al detal*" in turn.response
        return
    assert turn.requested_files == [identity]
    assert turn.send_files_before_response


@pytest.mark.parametrize("routed_bot", ["tanaka"], indirect=True)
def test_tanaka_photo_portfolio_keeps_complete_pdf_accessible(routed_bot, monkeypatch):
    from file_catalog import PresavedFile
    from observability import message_trace

    route, pauses = routed_bot
    module = route.module
    pdf = "catalogo_tanaka"
    photos = ("catalogo_empanadas", "catalogo_arepas", "catalogo_postres")
    module.FILE_CATALOG.clear()
    module.FILE_CATALOG[pdf] = PresavedFile(pdf, "PDF completo", "document", portfolio_photo_ids=photos)
    module.FILE_CATALOG.update({file_id: PresavedFile(file_id, file_id, "image") for file_id in photos})

    with monkeypatch.context() as patch:
        patch.setattr(module, "_call_gemini", lambda *a: pytest.fail("This commercial flow needs no inference"))
        for message in ("Holaaa 👋", "¿Qué productos venden?"):
            turn = module.process_message_logic("57300", message)
            assert not turn.requested_files and turn.response.endswith(module.TANAKA_PRODUCTS_OFFER)
        for message in ("Mándame el portafolio", "¿Me envías las fotos?"):
            turn = module.process_message_logic("57300", message)
            assert turn.requested_files == list(photos)
            assert turn.photo_portfolio and turn.send_files_before_response
            assert turn.response.count("?") == 1
            assert turn.response in {module.TANAKA_PORTFOLIO_NEXT_STEP, module.TANAKA_PORTFOLIO_TODAY}
        with message_trace(ad_topic="general"):
            turn = module.process_message_logic("57300", "¡Hola! Quiero más información")
        assert not turn.requested_files and turn.response.endswith(module.TANAKA_PRODUCTS_OFFER)
        patch.setattr(module, "get_message_logs", lambda *_args, **_kwargs: [
            {"role": "model", "content": turn.response}, {"role": "user", "content": "Sí, porfa"},
        ])
        accepted = module.process_message_logic("57300", "Sí, porfa")
        assert accepted.requested_files == list(photos) and accepted.send_files_before_response
        assert accepted.follow_up_message is None and accepted.response.endswith("?")
        location = module.process_message_logic("57300", "Hola 👋 están en Cali?")
        assert location.response == "Estamos en Cali, ¿y tú?" and not location.requested_files
        for message in ("¿Qué más tienen?", "Mándame el catálogo completo", "¿Me envías el PDF?"):
            turn = module.process_message_logic("57300", message)
            assert turn.requested_files == [pdf]
            assert not turn.photo_portfolio

    for message, selected in (
        ("¿Cuánto vale el yogur de frutos rojos?", [pdf]),
        ("¿Cuánto valen las empanadas Cambray?", [photos[0]]),
        ("¿Los postres vienen listos para comer?", []),
        ("Hola, me interesa conocer el surtido inicial", list(reversed(photos))),
    ):
        turn = route(message, {"response": "Respuesta de prueba", "requested_files": selected})
        assert turn.requested_files == (list(photos) if len(selected) > 2 else selected)
        if selected:
            assert turn.send_files_before_response and turn.response.count("?") == 1
    for incoming, reply, questions in (
        ("Quiero empanadas", "¿Las prefieres de cambray o de plátano maduro?", 1),
        ("Quiero empanadas", "Confírmame cuántas cajas quieres.", 0),
        ("Muchas gracias", "Con gusto.", 0),
    ):
        turn = route(incoming, {"response": reply, "requested_files": [photos[0]]})
        assert reply in turn.response and turn.response.count("?") == questions
    turn = route("¿Cuánto cuesta el brownie de 120 g?", {
        "response": "Precio de prueba $99.000",
        "requested_files": [photos[2]],
        "trigger_handoff": True,
    })
    assert "$23.000" in turn.response and "$99.000" not in turn.response
    assert turn.requested_files == [photos[2]]
    assert pauses == []


def test_no_attachment_claim_remains_when_an_incidental_file_is_not_sent(routed_bot, monkeypatch):
    route, _ = routed_bot
    monkeypatch.setattr(route.module, "has_successful_file_delivery", lambda *_: True)
    turn = route("Hola", {"response": "Te comparto el catálogo. El producto cuesta $10.000.",
                          "requested_files": ["catalogo_memos"], "trigger_handoff": False})
    assert turn.requested_files == []
    assert "Te comparto" not in turn.response and "$10.000" in turn.response


@pytest.mark.parametrize("routed_bot", ["tanaka"], indirect=True)
def test_tanaka_withholds_unchecked_transfer_total(routed_bot):
    route, pauses = routed_bot
    turn = route("Llevo un yogur de frutos rojos y una arepa de yuca. Pago por transferencia.", {
        "response": "El total de tu compra es $56.500. Por favor envía el comprobante de transferencia.",
        "checkout_clarification": "¿El yogur lo quieres de 250 ml o de 1.100 ml?",
        "requested_files": [],
        "trigger_handoff": False,
    })
    assert "¿El yogur lo quieres de 250 ml o de 1.100 ml?" in turn.response
    assert "$56.500" not in turn.response
    assert not turn.handoff_requested and not pauses


@pytest.mark.parametrize("routed_bot", ["tanaka"], indirect=True)
def test_tanaka_explains_size_before_sending_payment(routed_bot):
    route, pauses = routed_bot
    turn = route("No entiendo a qué se refiere con presentación", {
        "response": "El total a pagar es $28.500.",
        "checkout_clarification": "Las almojábanas vienen en paquetes de 10 o de 20 unidades. Ya elegiste el de 10.",
        "follow_up_message": "¿Pudiste hacer el pago?",
        "trigger_handoff": False,
    })
    assert "Ya elegiste el de 10" in turn.response and "$28.500" not in turn.response
    assert not turn.follow_up_message and not pauses


@pytest.mark.parametrize("routed_bot", ["tanaka"], indirect=True)
def test_tanaka_keeps_delivery_scheduling_with_ia_even_when_model_drafts_checkout(routed_bot):
    route, pauses = routed_bot
    turn = route("Me gustaría mañana para comerlo en mi descanso", {
        "response": "¿A qué hora es tu descanso mañana? El pago se coordina después de validar la ruta.",
        "checkout": {"items": [{"product": "Brownie Keto sin azucar 120gr", "packs": 1,
                                "evidence": "El de 23 mil"}], "destination": "Cali ciudad"},
        "trigger_handoff": False,
    })
    assert "¿A qué hora es tu descanso mañana?" in turn.response
    assert not turn.handoff_requested and not pauses


@pytest.mark.parametrize("routed_bot", ["tanaka"], indirect=True)
def test_tanaka_withholds_unverified_payment_key_but_keeps_independent_handoff(routed_bot):
    route, pauses = routed_bot
    turn = route("¿Cuánto vale el envío refrigerado a Bogotá?", {
        "response": "Puedes pagar a esta llave: @Bold123456. Envíame el comprobante.",
        "trigger_handoff": True,
        "handoff_reason": "Cotizar el valor exacto del envío nacional refrigerado",
    })
    assert "@Bold" not in turn.response
    assert "Cotizar el valor exacto del envío nacional refrigerado" == turn.handoff_reason
    assert len(pauses) == 1


@pytest.mark.parametrize("routed_bot", ["tanaka"], indirect=True)
def test_tanaka_link_checkout_preserves_surcharge_and_manual_link_request(routed_bot):
    route, pauses = routed_bot
    handoff_reason = "Solicitar al equipo un link de pago"
    reply = "El total con link de pago es $32.800, incluido el recargo de $800 (2,5 %). Voy a pedir el enlace al equipo."
    turn = route("¿Puedo pagar por link?", {"response": reply, "trigger_handoff": True, "handoff_reason": handoff_reason})
    assert reply in turn.response
    assert turn.handoff_reason == handoff_reason and len(pauses) == 1


@pytest.mark.parametrize("routed_bot", ["tanaka"], indirect=True)
def test_tanaka_delivery_question_does_not_start_checkout(routed_bot, monkeypatch):
    route, pauses = routed_bot
    monkeypatch.setattr(route.module, "_call_gemini", lambda *args: pytest.fail("A direct delivery question needs no quote"))
    turn = route.module.process_message_logic("57300", "Que vale el domicilio à ciudad Melendez")
    assert "tarifa general de Cali es $9.000" in turn.response
    assert "confirmas el conjunto" in turn.response
    assert not turn.handoff_requested and not pauses


def test_new_catalog_request_uses_a_future_business_configured_asset(routed_bot, monkeypatch):
    from file_catalog import PresavedFile

    route, _ = routed_bot
    monkeypatch.setattr(route.module.config, "BUSINESS_ID", "future_business")
    route.module.FILE_CATALOG.clear()
    route.module.FILE_CATALOG["catalogo_future"] = PresavedFile("catalogo_future", "Catálogo", "document", link="https://example.test/future.pdf")
    monkeypatch.setattr(route.module, "has_successful_file_delivery", lambda *_: True)
    turn = route("Qué productos tienes?", {"response": "Te comparto el catálogo.", "requested_files": []})
    assert turn.requested_files == ["catalogo_future"]


@pytest.mark.parametrize("routed_bot", ["memos"], indirect=True)
def test_memos_checkout_uses_the_published_wholesale_tariff(routed_bot):
    route, pauses = routed_bot
    turn = route("Quiero 12 kilos de Costeño y 4 kilos de Cuajada al por mayor para recoger", {
        "response": "El total es $303.200.",
        "checkout_intent": {"action": "quote"},
        "purchase_type": "mayorista",
    })
    assert "$27.000" in turn.response and "$15.000" in turn.response
    assert "$384.000" in turn.response and "$303.200" not in turn.response
    assert not pauses


@pytest.mark.parametrize("routed_bot", ["memos"], indirect=True)
def test_memos_verifies_prices_when_the_model_omits_checkout_intent(routed_bot):
    route, _ = routed_bot
    turn = route("Quiero dos kilos de cuajada para recoger", {
        "response": "El total es $29.000.", "follow_up_message": "¿Te aparto el pedido de $29.000?",
    })
    assert "$36.000" in turn.response and "$29.000" not in turn.response
    assert not turn.follow_up_message


@pytest.mark.parametrize("routed_bot", ["memos"], indirect=True)
def test_memos_drops_unverified_price_from_chat_and_reminder(routed_bot):
    route, _ = routed_bot
    turn = route("Es la que te comenté, gracias", {
        "response": "Sale a veintitrés mil.", "follow_up_message": "¿Te la separo por 23.000?",
    })
    assert "vigente" in turn.response and "veintitrés" not in turn.response
    assert turn.follow_up_message == ""


@pytest.mark.parametrize("routed_bot", ["memos"], indirect=True)
def test_memos_semantic_catalog_request_still_uses_the_published_table(routed_bot):
    route, _ = routed_bot
    turn = route("Enséñame todo lo que puedo conseguir allá", {
        "response": "Aquí tienes las opciones", "show_memo_catalog": True, "requested_files": ["catalogo_memos"],
    })
    assert "Mozzarella tajado, 5 libras: $59.000" in turn.response
    assert not turn.requested_files


@pytest.mark.parametrize("reason", ["", "B2B_HIGH_VALUE: subtotal de productos desde $300.000 COP", "Pedido mayorista"])
def test_memos_wholesale_quotes_continue_without_a_handoff(routed_bot, monkeypatch, reason):
    route, pauses = routed_bot
    saved = []
    monkeypatch.setattr(route.module, "update_conversation_memory", lambda _phone, data, _order: saved.append(dict(data)))
    turn = route("Quiero seis bloques de mozzarella al por mayor", {
        "response": "Seis bloques de mozzarella suman $312.000. ¿Los recoges o van a domicilio?",
        "trigger_handoff": bool(reason), "handoff_reason": reason, "purchase_type": "mayorista",
        "purchase_subtotal_cop": 312000, "follow_up_message": "¿Te preparo los seis bloques?",
    })
    assert not turn.handoff_requested
    assert all(price in turn.response for price in ("$51.000", "$52.000", "$53.000"))
    assert "$312.000" not in turn.response
    assert turn.follow_up_message == ""
    assert pauses == []
    assert saved[-1]["tipo_cliente"] == "mayorista"
    assert saved[-1]["minimo_mayorista_confirmado_cop"] == 300000


def test_memos_wholesale_preserves_a_real_advisor_handoff(routed_bot, monkeypatch):
    route, pauses = routed_bot
    saved = []
    monkeypatch.setattr(route.module, "update_conversation_memory", lambda _phone, data, _order: saved.append(dict(data)))
    turn = route("Quiero que me atienda un asesor por mi pedido mayorista de $312.000", {
        "response": "Un asesor te ayudará con el pedido.",
        "trigger_handoff": True, "handoff_reason": "Pedido mayorista; solicita asesor",
        "purchase_type": "mayorista", "purchase_subtotal_cop": 312000,
    })
    assert turn.handoff_requested
    assert pauses == [("57300", "Pedido mayorista; solicita asesor")]
    assert saved[-1]["tipo_cliente"] == "mayorista"
    assert turn.follow_up_message == ""


def test_memos_wholesale_receipt_caption_stays_in_existing_parallel_review(routed_bot, monkeypatch):
    import payment_reviews
    from observability import message_trace

    route, pauses = routed_bot
    module = route.module
    monkeypatch.setattr(payment_reviews, "parallel_payment_review_enabled", lambda _config: True)
    monkeypatch.setattr(payment_reviews, "payment_review_context", lambda *_: {
        "status": "pending", "source_message_id": 4,
    })
    monkeypatch.setattr(module, "get_message_logs", lambda *a, **k: [{
        "id": 4, "role": "user", "content": "[Imagen enviada]",
        "metadata": {"source_event_id": "synthetic-memos-receipt"},
    }])
    monkeypatch.setattr(module, "_call_gemini", lambda *a: types.SimpleNamespace(text=json.dumps({
        "response": "Ya quedó confirmado el pago.", "trigger_handoff": True,
        "handoff_reason": "Verificar comprobante del pedido mayorista",
        "missing_checkout_fields": [], "purchase_type": "mayorista", "purchase_subtotal_cop": 312000,
    })))
    with message_trace(source_event_id="synthetic-memos-receipt", photo_triage={"kind": "possible_receipt"}):
        turn = module.process_message_logic("57300", "Comprobante del pedido mayorista", is_image=True)
    assert not turn.handoff_requested
    assert pauses == []
    assert "confirmado" not in turn.response
    assert turn.follow_up_message == ""


def test_runtime_client_uses_milliseconds_and_one_sdk_attempt(routed_bot):
    route, _ = routed_bot
    options = route.client_options["http_options"]
    assert options.timeout == 20_000
    assert options.retry_options.attempts == 1


@pytest.mark.parametrize("routed_bot", ["memos", "tanaka", "velvet"], indirect=True)
def test_text_generation_uses_runtime_http_options_for_each_brand(routed_bot, monkeypatch):
    from google.genai import types as genai_types
    route, _ = routed_bot
    module = route.module
    calls = []
    def generate(**kwargs):
        calls.append(kwargs)
        return types.SimpleNamespace(text=json.dumps({"response": "Respuesta sintética", "trigger_handoff": False}))
    monkeypatch.setattr(module, "client", types.SimpleNamespace(models=types.SimpleNamespace(generate_content=generate)))
    http_options = genai_types.HttpOptions(timeout=12_000)
    monkeypatch.setattr(module, "_call_gemini", lambda operation, call: call(http_options))

    turn = module.process_message_logic("57300", "Quiero saber cómo se conservan")

    assert turn.response == "Respuesta sintética"
    assert calls[0]["model"] == "gemini-flash-latest"
    assert calls[0]["config"].http_options.timeout == 12_000


def test_audio_generation_uses_the_same_runtime_deadline(routed_bot, monkeypatch):
    from google.genai import types as genai_types
    route, _ = routed_bot
    module = route.module
    calls = []
    def generate(**kwargs):
        calls.append(kwargs)
        return types.SimpleNamespace(text="Transcripción sintética")
    monkeypatch.setattr(module, "client", types.SimpleNamespace(models=types.SimpleNamespace(generate_content=generate)))
    monkeypatch.setattr(module, "_call_gemini", lambda operation, call: call(genai_types.HttpOptions(timeout=8_000)))

    assert module.transcribe_audio_message(b"synthetic-voice") == "Transcripción sintética"
    assert calls[0]["config"].http_options.timeout == 8_000


def test_simple_catalog_request_still_resolves_automatically(routed_bot):
    route, pauses = routed_bot
    turn = route("Mándame el catálogo", {"response": "Aquí tienes", "trigger_handoff": True,
        "handoff_reason": "Catálogo no disponible", "requested_files": []})
    assert not turn.requested_files
    assert "Precios al detal" in turn.response and "Precios al por mayor" in turn.response
    assert not turn.handoff_requested
    assert pauses == []


@pytest.mark.parametrize("routed_bot", ["tanaka", "memos", "velvet", "briosos"], indirect=True)
@pytest.mark.parametrize("text", ["Tienes catálogo?", "¿Tienen catálogos?"])
def test_explicit_catalog_request_sends_again_without_inference_or_historic_delivery_queries(
    routed_bot, monkeypatch, text
):
    from file_catalog import PresavedFile

    route, pauses = routed_bot
    module = route.module
    module.FILE_CATALOG.clear()
    module.FILE_CATALOG.update({
        "catalogo_general": PresavedFile(
            "catalogo_general", "Catálogo completo con productos y precios para clientes", "document"
        ),
        "catalogo_b2b": PresavedFile("catalogo_b2b", "Mayorista", "document"),
    })
    monkeypatch.setattr(module, "_call_gemini", lambda *a: pytest.fail("An explicit catalog request needs no inference"))
    monkeypatch.setattr(module, "has_successful_file_delivery", lambda *a: pytest.fail("A historic send cannot cancel the customer's new request"))

    turn = module.process_message_logic("57300", text)

    if module.config.BUSINESS_ID == "memos":
        assert not turn.requested_files and "Precios al detal" in turn.response
    else:
        assert turn.requested_files == ["catalogo_general"]
        assert turn.send_files_before_response
    assert not turn.handoff_requested
    assert pauses == []


def test_ordinary_response_does_not_query_every_catalog_delivery(routed_bot, monkeypatch):
    route, _ = routed_bot
    monkeypatch.setattr(route.module, "has_successful_file_delivery", lambda *a: pytest.fail("No selected file needs a delivery lookup"))

    turn = route("Hola", {"response": "Hola, ¿cómo te ayudo?", "trigger_handoff": False})

    assert turn.response == "Hola, ¿cómo te ayudo?"
    assert turn.requested_files == []


def test_incidental_model_file_selection_keeps_durable_duplicate_protection(routed_bot, monkeypatch):
    route, pauses = routed_bot
    calls = []
    monkeypatch.setattr(route.module, "has_successful_file_delivery", lambda *a: calls.append(a) or True)

    turn = route("Cuéntame más de esta opción", {
        "response": "¿Qué te gustaría conocer?", "trigger_handoff": False,
        "requested_files": ["catalogo_memos"],
    })

    assert turn.requested_files == []
    assert calls == [("57300", "catalogo_memos")]
    assert pauses == []


@pytest.mark.parametrize("already_delivered", [False, True])
def test_successful_gemini_catalog_selection_has_no_undefined_delivery_reference(routed_bot, monkeypatch, already_delivered):
    from file_catalog import PresavedFile

    route, pauses = routed_bot
    module = route.module
    module.FILE_CATALOG["unused_catalog"] = PresavedFile("unused_catalog", "Not selected", "document")
    calls = []
    monkeypatch.setattr(module, "has_successful_file_delivery", lambda *args: calls.append(args) or already_delivered)
    # Successful SDK result (equivalent to HTTP 200), followed by real response routing.
    turn = route("Cuéntame más de esta opción", {
        "response": "¿Qué te gustaría conocer?", "trigger_handoff": False,
        "requested_files": ["catalogo_memos", "catalogo_memos", "not_available"],
    })
    assert pauses == []
    assert turn.response == "¿Qué te gustaría conocer?"
    assert turn.requested_files == ([] if already_delivered else ["catalogo_memos"])
    assert calls == [("57300", "catalogo_memos")]


def test_internal_failure_after_successful_gemini_response_is_not_a_provider_error(routed_bot, monkeypatch, capsys):
    from observability import message_trace

    route, pauses = routed_bot
    def processing_bug(*args, **kwargs):
        raise NameError("PRIVATE_INTERNAL_DIAGNOSTIC")
    monkeypatch.setattr(route.module, "b2b_actions", processing_bug)
    with message_trace(source_event_id="synthetic-inbound", job_id="synthetic-job"):
        route("Cuéntame más de esta opción", {"response": "Successful Gemini response", "trigger_handoff": False})
    assert pauses == [("57300", "Fallo interno del bot al procesar la respuesta. Requiere revisión técnica")]
    output = capsys.readouterr().out
    assert "Gemini no respondió" not in output and "GEMINI_OPERATION_FAILED" not in output
    assert "PRIVATE_INTERNAL_DIAGNOSTIC" not in output
    event = next(json.loads(line.split("] ", 1)[1]) for line in output.splitlines()
                 if line.startswith("[OPERATIONAL_EVENT]") and '"BOT_PROCESSING_FAILED"' in line)
    assert event["error_type"] == "NameError" and event["reason"] == "internal_error"
    assert event["stage"] == "RESPONSE_PROCESSING"
    assert event["source_event_id"] == "synthetic-inbound" and event["job_id"] == "synthetic-job"


@pytest.mark.parametrize("routed_bot", ["tanaka", "memos", "velvet", "briosos"], indirect=True)
def test_suppressed_historical_image_handoff_cannot_leave_a_transfer_promise(routed_bot):
    route, pauses = routed_bot
    turn = route("Hola", {
        "response": "Voy a revisar la imagen con el equipo. Ya dejé tu solicitud.",
        "trigger_handoff": True,
        "handoff_reason": "Imagen anterior necesita revisión",
        "follow_up_message": "Un asesor revisará tu solicitud",
    })

    assert not turn.handoff_requested
    assert turn.handoff_reason == ""
    assert "imagen" not in turn.response.lower()
    assert "solicitud" not in turn.response.lower()
    assert "equipo" not in turn.response.lower()
    assert turn.follow_up_message == ""
    assert pauses == []


def test_genuine_human_request_is_not_cancelled_by_available_catalog(routed_bot):
    route, pauses = routed_bot
    turn = route("Necesito asesor y el catálogo", {"response": "Lo revisa un asesor", "trigger_handoff": True,
        "handoff_reason": "Solicita atención humana", "requested_files": []})
    assert turn.handoff_requested
    assert pauses


def test_unknown_five_pound_block_cannot_be_denied_as_unavailable(routed_bot):
    route, pauses = routed_bot
    turn = route("Tienen bloques de cinco libras?", {"response": "No tenemos bloques de cinco libras", "trigger_handoff": False})
    assert turn.handoff_requested
    assert turn.handoff_reason.startswith("INFORMATION_VALIDATION:")
    assert "No tenemos" not in turn.response
    assert "precio" in turn.response
    assert pauses


def test_model_output_preserves_missing_versus_intentionally_empty(routed_bot):
    route, _ = routed_bot
    data = {"response": "Qué queso necesitas", "trigger_handoff": False}
    assert route("hola", data).follow_up_message is None
    assert route("hola", {**data, "follow_up_message": ""}).follow_up_message == ""


@pytest.mark.parametrize("routed_bot", ["velvet"], indirect=True)
def test_velvet_standard_wholesale_keeps_approved_self_service_policy(routed_bot):
    route, pauses = routed_bot
    turn = route("Quiero 50 mochis al por mayor", {"response": "50 unidades por $175.000", "trigger_handoff": False,
        "requested_files": ["catalogo_mochis_mayorista"]})
    assert not turn.handoff_requested
    assert pauses == []


@pytest.mark.parametrize("routed_bot", ["memos", "tanaka", "velvet"], indirect=True)
def test_exhausted_google_503_handoff_is_specific_correlated_and_private(routed_bot, monkeypatch, capsys):
    from google.genai.errors import ServerError
    from observability import message_trace
    route, pauses = routed_bot
    module = route.module
    def unavailable(*args):
        raise ServerError(503, {"error": {"code": 503, "message": "PRIVATE_PROVIDER_RESPONSE"}})
    monkeypatch.setattr(module, "_call_gemini", unavailable)
    with message_trace(source_event_id="synthetic-inbound", job_id="synthetic-job"):
        turn = module.process_message_logic("57300", "PRIVATE_CUSTOMER_MESSAGE")
    assert len(pauses) == 1 and pauses[0][0] == "57300"
    assert "Google temporalmente no disponible" in pauses[0][1]
    assert "HTTP 503" in pauses[0][1]
    assert "créditos" not in pauses[0][1]
    assert turn.requested_files == []
    output = capsys.readouterr().out
    event = next(json.loads(line.split("] ", 1)[1]) for line in output.splitlines()
                 if line.startswith("[OPERATIONAL_EVENT]") and '"GEMINI_OPERATION_FAILED"' in line)
    assert event["reason"] == "provider_unavailable"
    assert event["provider_status"] == 503
    assert event["business_id"] == module.config.BUSINESS_ID
    assert event["source_event_id"] == "synthetic-inbound"
    assert event["job_id"] == "synthetic-job"
    assert event["model"] == "gemini-flash-latest"
    assert event["duration_ms"] >= 0
    assert "PRIVATE_PROVIDER_RESPONSE" not in output
    assert "PRIVATE_CUSTOMER_MESSAGE" not in output


def test_prepaid_credit_handoff_remains_distinct(routed_bot, monkeypatch):
    from google.genai.errors import ClientError
    route, pauses = routed_bot
    def depleted(*args):
        raise ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                                          "message": "Your prepayment credits are depleted."}})
    monkeypatch.setattr(route.module, "_call_gemini", depleted)
    turn = route.module.process_message_logic("57300", "¡Hola! Quiero más información.")
    assert pauses == [("57300", "Gemini no respondió: no hay créditos prepagados")]
    assert turn.handoff_requested and turn.handoff_reason == pauses[0][1]


@pytest.mark.parametrize("routed_bot", ["memos", "tanaka", "velvet", "briosos"], indirect=True)
def test_billing_rejection_marks_the_handoff_for_one_customer_acknowledgment(routed_bot, monkeypatch):
    from google.genai.errors import ClientError
    route, pauses = routed_bot
    calls = []

    def payment_required(*args):
        calls.append(args)
        raise ClientError(402, {"error": {"code": 402, "message": "PRIVATE_BILLING_BODY"}})

    monkeypatch.setattr(route.module, "_call_gemini", payment_required)
    monkeypatch.setattr(route.module, "human_handoffs_enabled", lambda *_: True)
    monkeypatch.setattr(route.module, "get_message_logs", lambda *_, **__: [
        {"role": "model", "content": "¿En qué te puedo ayudar?"},
    ])
    turn = route.module.process_message_logic("57300", "¡Hola! Quiero más información.")
    assert len(calls) == 1
    assert len(pauses) == 1 and "HTTP 402" in pauses[0][1]
    assert turn.handoff_requested and turn.handoff_reason == pauses[0][1]
    assert "asesor" in turn.response and "PRIVATE_BILLING_BODY" not in turn.response
    assert turn.follow_up_message == ""


@pytest.mark.parametrize("response", [None, "not JSON", "[]", '"some string"'])
def test_invalid_model_json_hands_off_with_format_reason(routed_bot, monkeypatch, response):
    route, pauses = routed_bot
    monkeypatch.setattr(route.module, "_call_gemini", lambda *a: types.SimpleNamespace(text=response))
    route.module.process_message_logic("57300", "¡Hola! Quiero más información.")
    assert pauses == [("57300", "Gemini no respondió: respuesta de Google con formato inválido")]


def test_audio_timeout_records_specific_failure_without_audio_or_provider_body(routed_bot, monkeypatch, capsys):
    import httpx
    route, _ = routed_bot
    def timeout(*args):
        raise httpx.ReadTimeout("PRIVATE_PROVIDER_RESPONSE")
    monkeypatch.setattr(route.module, "_call_gemini", timeout)
    assert route.module.transcribe_audio_message(b"PRIVATE_AUDIO") is None
    output = capsys.readouterr().out
    assert '"operation": "audio_transcription"' in output
    assert '"reason": "network_timeout"' in output
    assert "PRIVATE_PROVIDER_RESPONSE" not in output
    assert "PRIVATE_AUDIO" not in output
