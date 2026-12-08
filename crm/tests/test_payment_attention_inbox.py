from datetime import timedelta

from fastapi.testclient import TestClient
import pytest

from crm_service.api import create_app
from crm_service.models import Agent, CRMConversation, NotificationEvent, PushSubscription, SourceConversation, SourceMessage, now
from crm_service.notifications import dispatch
from crm_service.sync import project_notification_events
from tests.test_api import token


@pytest.mark.parametrize("requires_registration", [False, True])
def test_receipt_payment_and_order_are_distinct_human_actions(notifications_settings, sessions, requires_registration):
    moment = now()
    business, phone = "tanaka", "573001"
    metadata = {"source": "incoming", "payment_review_required": True, "photo_triage": {"kind": "possible_receipt"},
                "attachments": [{"business_id": business, "phone_number": phone, "kind": "image", "availability": "ready", "id": "synthetic"}]}
    message = {"id": 11, "role": "user", "content": "Comprobante de prueba", "created_at": moment, "metadata": metadata}
    state = {"is_paused": False, "crm_control_phase": "ai", "human_support_provider": "crm"}
    row_key = (business, phone)
    with sessions.begin() as session:
        session.add(Agent(profile="operator", allowed_businesses=[business], preferences={"_crm_operator": {
            "role": "operator", "queue": None, "aliases": [], "since": (moment - timedelta(seconds=10)).isoformat(),
        }}))
        source = SourceConversation(business_id=business, phone_number=phone, name="Prueba", state=state, handoff={})
        session.add(source)
        session.flush()
        classification = {"bucket": "ai_active", "in_human_inbox": False}
        emitted = project_notification_events(source, {"notification_incoming_id": 10}, classification,
                                              [message], 0, moment, emit=True)
        assert project_notification_events(source, classification, dict(classification), [message], 1, moment,
                                           emit=True) == []
        session.add(CRMConversation(business_id=business, phone_number=phone, classification=classification,
                                    bucket="ai_active", transition=1, sort_key="test"))
        session.add(SourceMessage(business_id=business, phone_number=phone, source_id=11, role="user",
                                  content=message["content"], created_at=moment, message_metadata=metadata))
        session.add(PushSubscription(profile="operator", endpoint_hash="example", subscription={
            "endpoint": "https://fcm.googleapis.com/synthetic", "keys": {},
        }, created_at=moment - timedelta(seconds=10)))
        for transition, created in emitted:
            session.add(NotificationEvent(business_id=business, phone_number=phone, transition=transition,
                                          created_at=created, link="/chats"))

    app = create_app(notifications_settings)
    sent = []
    with TestClient(app, headers={"Authorization": "Bearer " + token(notifications_settings, profile="operator")}) as client:
        register_path = f"/v1/conversations/{business}/{phone}/payment-reviews/11/order"
        assert client.post(register_path, json={"order_reference": "ORD-105"}).status_code == 409
        assert client.get("/v1/inbox?bucket=awaiting_human").json()["items"] == []
        pending = client.get("/v1/inbox?bucket=pending").json()["items"]
        assert pending[0]["payment_review"]["status"] == "pending"
        assert pending[0]["bucket"] == "ai_active" and pending[0]["in_human_inbox"] is False
        assert client.get("/v1/inbox?bucket=ai_active").json()["items"][0]["bucket"] == "ai_active"
        assert client.get("/v1/notifications").json()["items"][0]["kind"] == "payment_review"
        assert dispatch(notifications_settings, sessions, lambda _, payload, __: sent.append(payload) or 201) == 1
        assert sent[0]["kind"] == "payment_review"

        with sessions.begin() as session:
            session.add(SourceMessage(business_id=business, phone_number=phone, source_id=12, role="system", created_at=now(),
                                      message_metadata={"source": "payment_review", "payment_review": {
                                          "source_message_id": 11, "status": "verified", "order_registration_required": requires_registration,
                                      }}))
        verified = client.get("/v1/inbox?bucket=pending").json()["items"]
        assert verified[0]["payment_review"]["dispatch_pending"] is True
        assert client.get("/v1/notifications").json()["items"] == []
        with sessions.begin() as session:
            case = session.get(CRMConversation, row_key)
            case.classification = {**case.classification, "inbox_release": {"at": now().isoformat()}}
            assert session.get(SourceConversation, row_key).state == state
        released = client.get("/v1/inbox?bucket=pending").json()["items"]
        assert bool(released) is requires_registration
        if requires_registration:
            first = client.post(register_path, json={"order_reference": "ORD-105"})
            second = client.post(register_path, json={"order_reference": "ORD-105"})
            assert first.status_code == second.status_code == 200
            assert first.json() == second.json() == {"source_message_id": 11, "order_reference": "ORD-105"}
            assert client.post(register_path, json={"order_reference": "ORD-106"}).status_code == 409
            assert client.get("/v1/inbox?bucket=pending").json()["items"] == []
    app.state.engine.dispose()
