from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import payment_reviews


def test_verified_manual_amount_is_saved_without_a_quote_and_cannot_be_changed(monkeypatch):
    phone = "573000000001"
    storage = Mock()
    storage.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value = (
        SimpleNamespace(data=[{"role": "user", "metadata": {
            "business_id": "tanaka", "payment_review_required": True,
            "photo_triage": {"kind": "possible_receipt"}, "attachments": [
                {"kind": "image", "availability": "ready", "business_id": "tanaka", "phone_number": phone, "id": "asset"},
            ],
        }}])
    )
    accepted = {}

    def append(_storage, _business, _phone, source_id, _key, _source, data):
        created = not accepted
        if created:
            accepted.update(source_message_id=source_id, **data)
        return {"metadata": {"payment_review": accepted}}, created

    monkeypatch.setattr(payment_reviews, "_write", append)
    monkeypatch.setattr(payment_reviews, "_latest_notice", lambda *_: None)
    notice = Mock(return_value=True)
    monkeypatch.setattr(payment_reviews, "queue_notice", notice)

    def verify(value):
        return payment_reviews.mark_review(storage, "tanaka", phone, 9, "verified", "operator", amount_cop=value)

    assert verify(37_500)["payment_review"]["amount_cop"] == 37_500
    assert accepted["order_registration_required"] is True
    assert "checkout_revision" not in accepted
    assert verify(37_500)["payment_review"]["amount_cop"] == 37_500
    with pytest.raises(payment_reviews.PaymentReviewError, match="already_decided"):
        verify(38_000)
    notice.assert_called_once()
