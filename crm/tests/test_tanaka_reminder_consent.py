from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from crm_service import promotion_permissions


def test_reminder_opt_in_requires_tanaka_and_the_outbound_reference(monkeypatch):
    apply = Mock()
    monkeypatch.setattr(promotion_permissions, "apply_event", apply)
    now = datetime(2026, 12, 4, 15, tzinfo=timezone.utc)

    def submit(business, reference):
        session = Mock()
        session.get.return_value = None
        promotion_permissions.project_permission_message(session, SimpleNamespace(
            role="system", content="Sí, quiero más promos", business_id=business,
            phone_number="573000000001", created_at=now, message_metadata={
                "source": "promotion_permission", "permission_status": "granted",
                "channel_id": promotion_permissions.BLACK_WEEK_SENDERS[business],
                "source_event_id": "wamid.reply", "permission_question_id": reference,
                "permission_version": promotion_permissions.BLACK_WEEK_VERSION, "received_at": now.isoformat(),
            },
        ))
        return session

    allowed = submit("tanaka", "wamid.original")
    assert allowed.add.call_args.args[0].question_id == "wamid.original"
    apply.assert_called_once()
    submit("velvet", "wamid.original").add.assert_not_called()
    submit("tanaka", None).add.assert_not_called()
