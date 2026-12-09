from unittest.mock import Mock

import pytest

from crm_service.bot_gateway import BotGateway
from crm_service.payment_reviews import confirmed_evidence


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
