from unittest.mock import Mock

import pytest

from crm_service.bot_gateway import BotGateway
from crm_service.models import Agent, CRMConversation, SourceConversation, SourceMessage, now
from crm_service.payment_reviews import confirmed_evidence, payment_reviews, register_payment_order
from crm_service.api import create_app
from fastapi.testclient import TestClient
from tests.test_api import token


def test_gateway_forwards_verified_amount_without_checkout_revision():
    gateway = BotGateway.__new__(BotGateway)
    gateway._conversation_path = Mock(return_value="/conversation")
    gateway._request = Mock()
    gateway.payment_review("573000000001", 19, "verified", "operator", amount_cop=37_500)
    gateway._request.assert_called_once_with(
        "POST", "/conversation/payment-reviews/19",
        body={"decision": "verified", "actor": "operator", "amount_cop": 37_500},
    )


def test_review_schema_accepts_manual_amount_but_requires_valid_revision_pairs():
    verified = {"source_message_id": 19, "status": "verified", "amount_cop": 37_500}
    assert confirmed_evidence(verified, 19, "verified")["amount_cop"] == 37_500
    assert "checkout_revision" not in confirmed_evidence(verified, 19, "verified")
    for extra in ({"amount_cop": True}, {"amount_cop": -1}, {"amount_cop": None, "checkout_revision": "rev"}):
        with pytest.raises(ValueError):
            confirmed_evidence({**verified, **extra}, 19, "verified")


def test_receipt_suggestion_is_separate_from_the_verified_amount(sessions):
    business, phone = key = ("tanaka", "573000000001")
    with sessions.begin() as session:
        session.add(SourceConversation(business_id=business, phone_number=phone, state={}, handoff={}))
        session.flush()
        session.add(SourceMessage(business_id=business, phone_number=phone, source_id=19, role="user",
                                  created_at=now(), message_metadata={
                                      "payment_review_required": True,
                                      "photo_triage": {"kind": "possible_receipt", "receipt_amount_cop": 107_500},
                                      "attachments": [{"id": "synthetic", "business_id": business,
                                                       "phone_number": phone, "kind": "image", "availability": "ready"}],
                                  }))
        session.flush()
        pending = payment_reviews(session, [key])[key]
        assert pending["suggested_amount_cop"] == 107_500
        assert pending["amount_cop"] is None
        with pytest.raises(ValueError, match="order_requires_verified_payment"):
            register_payment_order(session, business, phone, 19, "operator")

        session.add(SourceMessage(business_id=business, phone_number=phone, source_id=20, role="system",
                                  created_at=now(), message_metadata={"source": "payment_review", "payment_review": {
                                      "source_message_id": 19, "status": "verified", "amount_cop": 105_000,
                                  }}))
        session.flush()
        verified = payment_reviews(session, [key])[key]
        assert verified["amount_cop"] == 105_000
        assert verified["suggested_amount_cop"] is None
        assert verified["order_registered"] is False
        first = register_payment_order(session, business, phone, 19, "operator")
        assert first == {"source_message_id": 19, "order_registered": True, "order_reference": None}
        assert register_payment_order(session, business, phone, 19, "operator") == first
        registered = payment_reviews(session, [key])[key]
        assert registered["order_registered"] is True
        assert registered["amount_cop"] == 105_000


def test_checkout_order_can_be_marked_and_closed_without_a_reference(settings, sessions):
    business, phone = "tanaka", "573000000001"
    revision = "a" * 32
    with sessions.begin() as session:
        session.add(Agent(profile="tanaka-agent", allowed_businesses=[business]))
        session.add(SourceConversation(business_id=business, phone_number=phone, state={}, handoff={}))
        session.flush()
        session.add(CRMConversation(
            business_id=business, phone_number=phone, bucket="ai_active", transition=1, sort_key="test",
            classification={"order_tasks": [{"revision": revision, "status": "pending", "total_cop": 105_000}]},
        ))

    app = create_app(settings)
    path = f"/v1/conversations/{business}/{phone}/checkout-orders/{revision}"
    with TestClient(app, headers={"Authorization": "Bearer " + token(settings)}) as client:
        assert client.post(path + "/close", json={"outcome": "delivered"}).status_code == 409
        first = client.post(path, json={})
        assert first.status_code == 200
        assert first.json()["status"] == "registered"
        assert first.json()["order_reference"] is None
        assert client.post(path, json={}).json() == first.json()
        closed = client.post(path + "/close", json={"outcome": "delivered"})
        assert closed.status_code == 200
        assert closed.json()["status"] == "closed"
        assert client.post(path, json={}).json() == closed.json()
    app.state.engine.dispose()
