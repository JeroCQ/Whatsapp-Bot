from datetime import timedelta

from fastapi.testclient import TestClient

from crm_service.api import create_app
from crm_service.models import Agent, CRMConversation, NotificationEvent, PushSubscription, ReadState, SourceConversation, now
from crm_service.notifications import dispatch, send_push
from crm_service.sync import project_notification_events
from tests.test_api import token


def test_handoff_and_new_messages_stay_eligible_in_the_same_human_case(notifications_settings, sessions):
    moment = now()
    snapshots = {
        "1": {"kind": "handoff", "reason": "Revisión humana", "message_id": 1},
        "2": {"kind": "message", "preview": "Ya llegué", "message_id": 2},
        "3": {"kind": "message", "preview": "Estoy en casa", "message_id": 3},
    }
    with sessions.begin() as session:
        session.add(Agent(profile="retail", allowed_businesses=["memos"],
                          preferences={"_crm_operator": {"role": "operator", "queue": "retail", "aliases": [],
                                                         "since": (moment - timedelta(seconds=10)).isoformat()}}))
        session.add(SourceConversation(business_id="memos", phone_number="573001", name="Prueba"))
        session.flush()
        session.add(PushSubscription(profile="retail", endpoint_hash="synthetic",
                                     subscription={"endpoint": "https://fcm.googleapis.com/synthetic", "keys": {}},
                                     created_at=moment - timedelta(seconds=10)))
        session.add(CRMConversation(business_id="memos", phone_number="573001", bucket="awaiting_human", transition=3, sort_key="sort",
                                    classification={"attention_queue": "retail", "in_human_inbox": True,
                                                    "notification": snapshots["3"], "notification_events": snapshots}))
        session.add(ReadState(business_id="memos", phone_number="573001", profile="retail", last_message_id=2))
        for sequence in (1, 2, 3):
            session.add(NotificationEvent(business_id="memos", phone_number="573001", transition=sequence, link="/chats",
                                          created_at=moment + timedelta(milliseconds=sequence)))

    # The current message and the still relevant handoff survive; a read
    # watermark covers only the already-read incoming message.
    sent = []
    assert dispatch(notifications_settings, sessions, lambda _, payload, __: sent.append(payload) or 201) == 2
    assert {(item["kind"], item["message_id"]) for item in sent} == {("handoff", 1), ("message", 3)}
    assert len({item["conversation_tag"] for item in sent}) == 1

    app = create_app(notifications_settings)
    auth = {"Authorization": "Bearer " + token(notifications_settings, profile="retail", allowed_businesses=["memos"],
                                               attention_queue="retail")}
    with TestClient(app) as client:
        response = client.get("/v1/notifications", headers=auth)
        assert response.status_code == 200
        assert [(item["kind"], item["message_id"]) for item in response.json()["items"]] == [("message", 3), ("handoff", 1)]

        with sessions.begin() as session:
            row = session.get(CRMConversation, ("memos", "573001"))
            row.classification = {**row.classification, "in_human_inbox": False, "notification_events": {}}
        assert client.get("/v1/notifications", headers=auth).json()["items"] == []
    app.state.engine.dispose()


def test_gateway_replaces_only_retries_for_the_same_event(monkeypatch, notifications_settings):
    from types import SimpleNamespace

    topics = []
    monkeypatch.setattr("crm_service.notifications.webpush", lambda **options: (
        topics.append(options["headers"]["Topic"]) or SimpleNamespace(status_code=201, headers={})
    ))
    subscription = {"endpoint": "https://web.push.apple.com/synthetic", "keys": {}}
    for event_id in ("ev-1", "ev-2", "ev-1"):
        assert send_push(subscription, {"id": event_id, "conversation_tag": "same-case"}, notifications_settings) == 201
    assert topics[0] == topics[2] and topics[0] != topics[1]
    assert all(len(topic) == 32 for topic in topics)


def test_new_handoff_and_later_messages_in_one_batch_are_distinct_and_idempotent():
    moment = now()
    source = SourceConversation(business_id="memos", phone_number="573001", handoff={},
                               state={"is_paused": True, "human_support_provider": "crm", "crm_control_phase": "waiting"})
    previous = {"in_human_inbox": True, "attention_queue": "retail", "last_message_id": 10,
                "notification_incoming_id": 10}
    messages = [
        {"id": 11, "role": "user", "created_at": moment, "metadata": {}, "content": "Necesito un asesor"},
        {"id": 12, "role": "system", "created_at": moment, "metadata": {"source": "crm_handoff", "business_id": "memos"}},
        {"id": 13, "role": "user", "created_at": moment, "metadata": {}, "content": "¿Me ayudan hoy?"},
        {"id": 14, "role": "user", "created_at": moment, "metadata": {}, "content": "Estoy pendiente"},
    ]
    result = {"in_human_inbox": True, "attention_queue": "retail", "last_message_id": 14}
    events = project_notification_events(source, previous, result, messages, 1, moment, emit=True)
    assert [seq for seq, _ in events] == [2, 3, 4]
    assert [fact["message_id"] for fact in result["notification_events"].values()] == [11, 13, 14]
    assert [fact["kind"] for fact in result["notification_events"].values()] == ["handoff", "message", "message"]
    assert project_notification_events(source, result, dict(result), messages, 4, moment + timedelta(seconds=1), emit=True) == []
