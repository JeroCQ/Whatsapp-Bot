from unittest.mock import Mock

import pytest

from crm_service.bot_gateway import BotGateway
from crm_service.models import SourceConversation, SourceMessage, now
from crm_service.payment_reviews import confirmed_evidence, payment_reviews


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

        session.add(SourceMessage(business_id=business, phone_number=phone, source_id=20, role="system",
                                  created_at=now(), message_metadata={"source": "payment_review", "payment_review": {
                                      "source_message_id": 19, "status": "verified", "amount_cop": 105_000,
                                  }}))
        session.flush()
        verified = payment_reviews(session, [key])[key]
        assert verified["amount_cop"] == 105_000
        assert verified["suggested_amount_cop"] is None
