from datetime import datetime, timedelta, timezone
from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from crm_service.bot_commands import CommandCoordinator
from crm_service.commercial import customer_metrics, project
from crm_service.customer_analysis import consume_analysis, latest_analysis
from crm_service.models import BotCommand, CommercialEvent, CRMConversation, CustomerAnalysis, PromotionPermission, PromotionPermissionEvent, SourceConversation, SourceMessage
from crm_service.promotion_permissions import QUESTION, VERSION
from crm_service.sync import Synchronizer

PHONE = "573000000001"
SENDER = "123456789"
AT = datetime(2026, 11, 25, 12, tzinfo=timezone.utc)


def message(source_id, role, content, metadata, at=AT):
    return {"id": source_id, "phone_number": PHONE, "role": role, "content": content,
            "metadata": metadata, "event_key": f"synthetic:{source_id}", "created_at": at.isoformat()}


def reply(source_id, answer, *, question="wamid.question", minutes=0):
    at = AT + timedelta(minutes=minutes)
    return message(source_id, "system", answer, {
        "source": "promotion_permission", "channel_id": SENDER,
        "source_event_id": f"wamid.answer.{source_id}", "permission_question_id": question,
        "permission_status": answer, "permission_version": VERSION, "received_at": at.isoformat(),
    }, at)


@pytest.mark.parametrize("role, provenance", [
    ("asesor", {"source": "human"}),
    ("model", {"source": "follow_up", "follow_up_action": "promotion_question", "channel_id": SENDER}),
])
def test_permission_matches_its_question_across_delayed_sync_and_isolated_businesses(settings, sessions, role, provenance):
    sync = Synchronizer(settings, sessions)
    outbound = message(1, role, QUESTION, {**provenance, "delivery_status": "accepted",
                                              "provider_message_id": "wamid.question"}, AT - timedelta(minutes=1))
    with sessions.begin() as session:
        sync.upsert_message(session, "tanaka", reply(2, "granted"))
        sync.upsert_message(session, "velvet", outbound)
        assert session.get(PromotionPermission, ("tanaka", SENDER, PHONE)) is None
        sync.upsert_message(session, "tanaka", outbound)
        sync.upsert_message(session, "tanaka", reply(2, "granted"))
    with sessions.begin() as session:
        assert session.get(PromotionPermission, ("tanaka", SENDER, PHONE)).status == "granted"
        assert session.get(PromotionPermission, ("velvet", SENDER, PHONE)) is None
        assert session.scalar(select(func.count()).select_from(PromotionPermissionEvent)) == 1
        sync.upsert_message(session, "tanaka", reply(3, "revoked", minutes=4, question=None))
        sync.upsert_message(session, "tanaka", reply(4, "granted", minutes=5))
    with sessions.begin() as session:
        assert session.get(PromotionPermission, ("tanaka", SENDER, PHONE)).status == "revoked"
        sync.upsert_message(session, "tanaka", reply(5, "granted", minutes=6, question=None))
    with sessions.begin() as session:
        assert session.get(PromotionPermission, ("tanaka", SENDER, PHONE)).status == "granted"


def test_no_is_distinct_from_no_response(settings, sessions):
    sync = Synchronizer(settings, sessions)
    with sessions.begin() as session:
        sync.upsert_message(session, "memos", message(1, "asesor", QUESTION, {
            "source": "human", "delivery_status": "accepted", "provider_message_id": "wamid.question",
        }, AT - timedelta(minutes=1)))
        assert session.get(PromotionPermission, ("memos", SENDER, PHONE)) is None
        sync.upsert_message(session, "memos", reply(2, "denied"))
    with sessions.begin() as session:
        assert session.get(PromotionPermission, ("memos", SENDER, PHONE)).status == "denied"


def test_tanaka_confirmations_count_distinct_orders_without_counting_payment(settings, sessions):
    sync = Synchronizer(settings, sessions)
    with sessions.begin() as session:
        def observe(source_id, role, content, *, business="tanaka", status="accepted"):
            metadata = {"delivery_status": status, "provider_message_id": f"wamid.{source_id}"}
            sync.upsert_message(session, business, message(source_id, role, content, metadata))
            project(session, session.get(SourceMessage, (business, source_id)))

        observe(1, "asesor", "Tu pedido quedó confirmado ✅")
        observe(2, "asesor", "Confirmo tu pedido.")
        observe(3, "asesor", "Tu pedido fue entregado.")
        observe(4, "asesor", "Confirmo tu pedido.")
        observe(5, "user", "Quiero hacer otro pedido")
        observe(6, "asesor", "Confirmo tu nuevo pedido.")
        observe(7, "asesor", "Tu pedido quedó confirmado.", status="failed")
        observe(8, "model", "Tu pedido quedó confirmado.")
        observe(9, "asesor", "Tu pedido quedó confirmado.", business="velvet")
        confirmed = session.execute(select(CommercialEvent.source_id, CommercialEvent.order_id).where(
            CommercialEvent.kind == "confirmed").order_by(CommercialEvent.source_id)).all()
        assert confirmed == [(1, 1), (2, 1), (6, 5)]
        metrics = customer_metrics(session, "tanaka", PHONE)
        assert (metrics["confirmed_orders"], metrics["paid_orders"], metrics["completed_orders"]) == (2, 0, 1)


def test_only_a_confirmed_return_enqueues_one_job(sessions):
    with sessions.begin() as session:
        session.add(SourceConversation(business_id="tanaka", phone_number=PHONE))
        session.flush()
        session.add(CRMConversation(business_id="tanaka", phone_number=PHONE, bucket="awaiting_human", sort_key=""))
        session.add(BotCommand(business_id="tanaka", command_id="return-1", phone_number=PHONE,
                               profile="admin", operation="close", request_hash="synthetic",
                               status="forwarding", http_status=202, response={}))
    gateway = SimpleNamespace(business=SimpleNamespace(id="tanaka"))
    coordinator = CommandCoordinator(sessions, gateway, analyze_return=True)
    coordinator._save("return-1", {"command_id": "return-1", "status": "unknown"}, 202)
    with sessions() as session:
        assert session.get(CustomerAnalysis, ("tanaka", "return-1")) is None
    result = {"command_id": "return-1", "status": "confirmed",
              "control": {"phase": "ai", "is_paused": False, "version": 2}}
    coordinator._save("return-1", result, 200)
    coordinator._save("return-1", result, 200, recovery=True)
    with sessions() as session:
        job = session.get(CustomerAnalysis, ("tanaka", "return-1"))
        assert job is not None and job.status == "pending"
        assert session.scalar(select(func.count()).select_from(CustomerAnalysis)) == 1


def test_worker_persists_the_report_once_for_the_original_business(settings, sessions, monkeypatch):
    with sessions.begin() as session:
        session.add(CustomerAnalysis(business_id="tanaka", command_id="return-2", phone_number=PHONE, released_at=AT))
    calls = []

    class FakeSourceAdapter:
        def __init__(self, business, **_options):
            assert business.id == "tanaka"

        def return_analysis(self, phone, cutoff):
            calls.append((phone, cutoff))
            return {"summary": "Consulta resuelta", "labels": [], "confirmed_order_count": None}

        def close(self):
            pass

    monkeypatch.setattr("crm_service.customer_analysis.BotSourceAdapter", FakeSourceAdapter)
    enabled = replace(settings, customer_insights_businesses=("tanaka",))
    consume_analysis(enabled, sessions, "memos")
    consume_analysis(enabled, sessions)
    consume_analysis(enabled, sessions)
    assert calls == [(PHONE, AT)]
    with sessions() as session:
        report = latest_analysis(session, "tanaka", PHONE)
        assert report["status"] == "done" and report["summary"] == "Consulta resuelta"
        assert report["confirmed_order_count"] is None
        assert latest_analysis(session, "memos", PHONE) is None


def test_black_week_velvet_opt_out_preserves_tanaka_permission(settings, sessions):
    from crm_service.promotion_permissions import BLACK_WEEK_CHOICES, BLACK_WEEK_SENDERS, BLACK_WEEK_VERSION

    sync = Synchronizer(settings, sessions)

    def fact(source_id, business, status, minutes, *, sender=None):
        instant = AT + timedelta(minutes=minutes)
        return message(source_id, "system", BLACK_WEEK_CHOICES[status], {
            "source": "promotion_permission", "channel_id": sender or BLACK_WEEK_SENDERS[business],
            "source_event_id": f"wamid.blackweek.{source_id}", "permission_question_id": "wamid.external.campaign",
            "permission_status": status, "permission_version": BLACK_WEEK_VERSION, "received_at": instant.isoformat(),
        }, instant)

    with sessions.begin() as session:
        sync.upsert_message(session, "tanaka", fact(1, "tanaka", "granted", 1))
        sync.upsert_message(session, "velvet", fact(2, "velvet", "granted", 1))
        stop = fact(3, "velvet", "revoked", 4)
        sync.upsert_message(session, "velvet", stop)
        sync.upsert_message(session, "velvet", stop)
        sync.upsert_message(session, "velvet", fact(4, "velvet", "granted", 3))
        sync.upsert_message(session, "tanaka", fact(5, "tanaka", "revoked", 5, sender=BLACK_WEEK_SENDERS["velvet"]))

    with sessions.begin() as session:
        assert session.get(PromotionPermission, ("velvet", BLACK_WEEK_SENDERS["velvet"], PHONE)).status == "revoked"
        assert session.get(PromotionPermission, ("tanaka", BLACK_WEEK_SENDERS["tanaka"], PHONE)).status == "granted"
        assert session.scalar(select(func.count()).select_from(PromotionPermissionEvent)) == 4
        event = session.get(PromotionPermissionEvent, ("velvet", BLACK_WEEK_SENDERS["velvet"], "wamid.blackweek.3"))
        assert event.validated and event.question_id == "wamid.external.campaign"
        assert event.evidence == BLACK_WEEK_CHOICES["revoked"]
