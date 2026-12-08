from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture
def closer(monkeypatch):
    monkeypatch.setenv("BUSINESS_ID", "tanaka")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "test-key")
    monkeypatch.setenv("WA_VERIFY_TOKEN", "test")
    monkeypatch.setenv("WA_TOKEN", "test")
    monkeypatch.setenv("WA_PHONE_NUMBER_ID", "test")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    import follow_up_close

    monkeypatch.setattr(follow_up_close.config, "BUSINESS_ID", "tanaka")
    monkeypatch.setattr(follow_up_close.config, "CRM_PROMOTION_CONSENT_ENABLED", True)
    monkeypatch.setattr(follow_up_close, "payment_review_context", lambda *_: None)
    monkeypatch.setattr(follow_up_close, "_repeat_with_checkout", lambda *_: False)
    return follow_up_close


def test_canonical_permission_question_is_only_asked_once(closer, monkeypatch):
    reference = datetime(2026, 12, 1, 14, tzinfo=timezone.utc)
    logs = [{"role": "user", "content": "Me interesan los postres", "created_at": reference.isoformat()}]
    now = reference + timedelta(minutes=235)
    monkeypatch.setattr(closer, "promotion_permission_status", lambda _: "unknown")
    monkeypatch.setattr(closer, "promotion_question_available", lambda _: True)
    assert closer.choose_tanaka_close("57300", {}, logs, reference=reference, now=now) == (
        "promotion_question", closer.QUESTION,
    )
    monkeypatch.setattr(closer, "promotion_question_available", lambda _: False)
    assert closer.choose_tanaka_close("57300", {}, logs, reference=reference, now=now) is None
    monkeypatch.setattr(closer, "promotion_permission_status", lambda _: "revoked")
    assert closer.choose_tanaka_close("57300", {}, logs, reference=reference, now=now) is None


def test_tanaka_close_uses_live_offer_or_catalog_and_verified_purchase(closer, monkeypatch):
    reference = datetime(2026, 12, 1, 14, tzinfo=timezone.utc)
    logs = [{"role": "user", "content": "Me interesan los postres", "created_at": reference.isoformat()}]
    now = reference + timedelta(minutes=235)
    monkeypatch.setattr(closer, "promotion_permission_status", lambda _: "granted")
    action, message = closer.choose_tanaka_close("57300", {}, logs, reference=reference, now=now)
    assert action == "black_week" and "$70.000" in message

    expired = datetime(2026, 12, 6, 20, tzinfo=timezone.utc)
    action, message = closer.choose_tanaka_close("57300", {}, logs, reference=reference, now=expired)
    assert action == "evergreen" and "$23.000" in message and "Black Week" not in message

    paid = {
        "role": "asesor", "content": "Verifiqué tu pago.", "created_at": (reference + timedelta(minutes=1)).isoformat(),
        "metadata": {"source": "human", "business_id": "tanaka", "delivery_status": "accepted",
                     "provider_message_id": "wamid.confirmed"},
    }
    action, message = closer.choose_tanaka_close("57300", {}, [*logs, paid], reference=reference, now=now)
    assert action == "post_purchase_suggestion" and "brownie" in message
    monkeypatch.setattr(closer, "_repeat_with_checkout", lambda *_: True)
    assert closer.choose_tanaka_close("57300", {}, [*logs, paid], reference=reference, now=now)[0] == "thanks"


def test_purchase_count_uses_tanaka_ledger_with_contact_and_cutoff(closer, monkeypatch):
    from types import SimpleNamespace

    cutoff = "2026-12-02T12:00:00+00:00"

    def rpc(name, parameters):
        assert name == "chatty_tanaka_confirmed_purchase_count"
        assert parameters == {"p_phone": "test-contact", "p_cutoff": cutoff}
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=2))

    storage = SimpleNamespace(rpc=rpc)
    assert closer.tanaka_confirmed_purchase_count(storage, "test-contact", cutoff) == 2
    monkeypatch.setattr(closer.config, "BUSINESS_ID", "velvet")
    assert closer.tanaka_confirmed_purchase_count(None, "test-contact", cutoff) is None
