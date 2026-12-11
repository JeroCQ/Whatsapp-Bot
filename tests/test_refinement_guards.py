from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from crm.crm_service.checkout_facts import contextual_checkout_facts, requested_service_date


@pytest.fixture
def recovery(monkeypatch):
    for key, value in {"BUSINESS_ID": "memos", "SUPABASE_URL": "https://example.supabase.co",
                       "SUPABASE_KEY": "synthetic", "WA_VERIFY_TOKEN": "synthetic", "WA_TOKEN": "synthetic",
                       "WA_PHONE_NUMBER_ID": "synthetic", "GEMINI_API_KEY": "synthetic"}.items():
        monkeypatch.setenv(key, value)
    import technical_reply_recovery
    return technical_reply_recovery


def test_billing_rejection_stops_recovery_batch(monkeypatch, recovery):
    recover = Mock(side_effect=["sent", "billing_rejected"])
    monkeypatch.setattr(recovery, "_recover_one", recover)
    main = SimpleNamespace(config=SimpleNamespace(BUSINESS_ID="memos"))
    assert recovery.run_selected(main, (1, 2, 3), incident=recovery.DEC_11) == {
        "sent": 1, "billing_rejected": 1, "stopped_for_billing": 1,
    }
    assert recover.call_count == 2


def test_incident_preview_only_checks_current_eligibility(monkeypatch, recovery):
    created = "2026-12-11T15:23:00+00:00"
    anchor = {"id": 19, "phone_number": "573000000001", "role": "user", "content": "¿Dónde quedan?",
              "metadata": {"source": "incoming", "business_id": "memos", "input_type": "text",
                           "source_event_id": "wamid.synthetic", "received_at": created}}
    storage = Mock()
    monkeypatch.setattr(recovery, "_first", lambda _: anchor)
    monkeypatch.setattr(recovery, "_preflight", Mock(return_value=("eligible", ())))
    claim = Mock(side_effect=AssertionError("preview must not claim or send"))
    monkeypatch.setattr(recovery, "_claim", claim)
    main = SimpleNamespace(config=SimpleNamespace(BUSINESS_ID="memos"), supabase=storage, get_control_store=Mock())
    assert recovery._recover_one(main, 19, incident=recovery.DEC_11, dry_run=True) == "eligible"
    claim.assert_not_called()


def test_automatic_receipt_matches_the_meta_id_without_inbound_command_id(recovery):
    from human_send_gate import project_automatic_receipt
    save = Mock()
    outcome = {"status": "delivered", "command_id": "auto-" + "a" * 32, "provider_message_id": "wamid.sent",
               "control": {"business_id": "tanaka", "phone_number": "573000000001"}}
    project_automatic_receipt("tanaka", "wamid.sent", outcome, save)
    args, kwargs = save.call_args
    assert args == ("573000000001", "system", "DELIVERY_STATUS: delivered")
    assert kwargs["metadata"]["provider_message_id"] == "wamid.sent"
    assert kwargs["metadata"]["source_event_id"] == kwargs["metadata"]["command_id"] == ""
    project_automatic_receipt("velvet", "wamid.sent", outcome, save)
    project_automatic_receipt("tanaka", "wamid.other", outcome, save)
    project_automatic_receipt("tanaka", "wamid.sent", {**outcome, "command_id": "human-order"}, save)
    assert save.call_count == 1


def test_requested_day_uses_colombia_time_and_is_distinct_from_payment():
    at = datetime(2026, 12, 12, 1, 30, tzinfo=timezone.utc)
    assert requested_service_date("Quiero recoger mañana", at) == date(2026, 12, 12)
    assert requested_service_date("¿Me lo pueden entregar el 25 de diciembre?", at) == date(2026, 12, 25)
    assert requested_service_date("¿puedo recoger hoy o mañana?", at) is None
    rows = [
        {"id": 24, "role": "asesor", "content": "¿Qué día prefieres para la entrega?", "created_at": at,
         "metadata": {"delivery_status": "accepted"}},
        {"id": 25, "role": "user", "content": "El lunes", "created_at": at},
    ]
    assert contextual_checkout_facts(rows)["Fecha solicitada"]["value"] == "2026-12-14"
