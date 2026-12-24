import hashlib
import hmac
import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from tempfile import SpooledTemporaryFile
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import String, and_, cast, func, or_, select, text, tuple_, update
from sqlalchemy.exc import SQLAlchemyError, TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from crm_service.bot_commands import CommandCoordinator
from crm_service.bot_gateway import BotGateway, BotGatewayError
from crm_service.central_admin import create_admin_router
from crm_service.checkout_facts import checkout_data_with_facts
from crm_service.classification import timestamp
from crm_service.db import database
from crm_service.delivery import (
    delivery_watermark,
    message_updates,
    serialize_message,
    visible_message_clause,
)
from crm_service.inbox_search import inbox_search_clause
from crm_service.media import (
    LIMITS,
    MAX_UPLOAD_BYTES,
    MIMES,
    BodyLimitMiddleware,
    attachment_id,
    range_headers,
    safe_attachment,
    upload_parameters,
)
from crm_service.media import (
    filename as attachment_filename,
)
from crm_service.models import (
    Agent,
    AuditEvent,
    CRMConversation,
    Note,
    NotificationEvent,
    PushDelivery,
    PushSubscription,
    ReadState,
    SourceConversation,
    SourceMessage,
    SyncRequest,
    SyncStatus,
    Task,
    now,
)
from crm_service.notifications import endpoint_allowed, endpoint_hash, preference, push_config, notice_content, notification_allowed, receipt_valid
from crm_service.order_context import project_current_order
from crm_service.order_tasks import checkout_quote, close_registered_order, register_ready_order
from crm_service.payment_reviews import (
    BIGINT_MAX,
    candidate as payment_candidate,
    dispatch_payment_clause,
    payment_reviews,
    pending_payment_clause,
    project_confirmed_review,
    register_payment_order,
)
from crm_service.routing import attention_queue_expression, authorize_case, queue_clause
from crm_service.schemas import (
    Bucket,
    CloseOrderInput,
    ControlInput,
    CRMUpdate,
    HistoricalDismissInput,
    HumanMessageInput,
    NoteInput,
    PaymentReviewInput,
    PaymentOrderInput,
    PreferencesInput,
    PushInput,
    PushReceipt,
    ReadInput,
    SyncInput,
    TaskInput,
    TaskUpdate,
    TakeInput,
    TransferInput,
)
from crm_service.security import Actor, authenticate, decode_cursor, encode_cursor
from crm_service.settings import Settings
from crm_service.sync import lock_id
from crm_service.sync_jobs import job_response


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    engine, sessions = database(settings, api=True)
    app = FastAPI(title="Independent WhatsApp CRM", version="0.1.0", docs_url=None, redoc_url=None)
    app.state.settings, app.state.sessions, app.state.engine = settings, sessions, engine
    app.state.bot_transport = None
    app.add_middleware(BodyLimitMiddleware, management_limits={
        name: business.management_upload_bytes for name, business in settings.businesses.items()
    })

    @app.exception_handler(PoolTimeoutError)
    async def database_pool_busy(_request: Request, _error: PoolTimeoutError):
        # One sanitized line, rather than hundreds of traceback lines per poll.
        # Never retry commands or weaken authorization when capacity is busy.
        logging.getLogger(__name__).warning("crm_database_pool_exhausted")
        return JSONResponse(
            {"detail": "La conexión del CRM está ocupada. Vuelve a consultar; no repitas un envío pendiente.",
             "code": "crm_database_pool_exhausted"},
            status_code=503, headers={"Retry-After": "3"},
        )

    def db() -> Iterator[Session]:
        with sessions.begin() as session:
            yield session

    DB = Annotated[Session, Depends(db)]

    def actor(request: Request) -> Actor:
        principal = authenticate(request, settings)
        # Never retain a profile lock/connection across a remote bot command.
        with sessions.begin() as session:
            agent = session.get(Agent, principal.profile)
            old = agent.preferences.get("_crm_operator", {}) if agent else {}
            current = bool(
                agent and agent.allowed_businesses == list(principal.businesses)
                and old.get("role") == ("admin" if principal.is_admin else "operator")
                and old.get("queue") == principal.attention_queue
                and old.get("aliases") == list(principal.aliases) and old.get("since")
            )
            retired_profiles = tuple(profile for profile in principal.retired_profiles if profile != principal.profile)
            if current and retired_profiles:
                # Check retirement, rather than caching permissions or skipping
                # revocation. Unchanged polling needs no profile write/lock.
                current = not session.scalar(select(or_(
                    select(Agent.profile).where(
                        Agent.profile.in_(retired_profiles),
                        func.coalesce(Agent.preferences["_crm_operator"]["role"].as_string(), "") != "retired",
                    ).exists(),
                    select(PushSubscription.id).where(
                        PushSubscription.profile.in_(retired_profiles), PushSubscription.active.is_(True),
                    ).exists(),
                )))
            if current:
                return principal
            session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_id("actor:" + principal.profile)}
            )
            agent = session.get(Agent, principal.profile, populate_existing=True)
            if agent is None:
                agent = Agent(profile=principal.profile, allowed_businesses=list(principal.businesses), preferences={})
                session.add(agent)
            agent.allowed_businesses = list(principal.businesses)
            old = agent.preferences.get("_crm_operator", {})
            agent.preferences = {**agent.preferences, "_crm_operator": {
                **old, "role": "admin" if principal.is_admin else "operator",
                "queue": principal.attention_queue, "aliases": list(principal.aliases),
                "since": old.get("since") or now().isoformat(),
            }}
            for retired in principal.retired_profiles:
                if retired == principal.profile:
                    continue
                previous = session.get(Agent, retired)
                if previous:
                    previous.preferences = {**previous.preferences, "_crm_operator": {"role": "retired"}}
                    session.execute(update(PushSubscription).where(
                        PushSubscription.profile == retired, PushSubscription.active.is_(True),
                    ).values(active=False))
        return principal

    Auth = Annotated[Actor, Depends(actor)]

    def audit(
        session: Session,
        principal: Actor,
        business: str,
        phone: str,
        action: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        session.add(
            AuditEvent(
                business_id=business,
                phone_number=phone,
                profile=principal.profile,
                action=action,
                details=details or {},
            )
        )

    def conversation(
        session: Session, principal: Actor, business: str, phone: str, lock: bool = False
    ) -> tuple[SourceConversation, CRMConversation]:
        principal.authorize(business)
        query = select(CRMConversation).where(
            CRMConversation.business_id == business, CRMConversation.phone_number == phone
        )
        if lock:
            query = query.with_for_update()
        crm = session.scalar(query)
        source = session.get(SourceConversation, (business, phone))
        if not source or not crm:
            raise HTTPException(404, "Conversation not found")
        authorize_case(principal, crm)
        return source, crm

    def check_assignment(session: Session, principal: Actor, business: str, assignee: str | None) -> None:
        if assignee:
            agent = session.get(Agent, assignee)
            if not agent or business not in agent.allowed_businesses:
                raise HTTPException(422, "Assignee has no registered access to this business")

    def incoming_counts(
        session: Session, principal: Actor, keys: list[tuple[str, str]]
    ) -> dict[tuple[str, str], tuple[int, int]]:
        if not keys:
            return {}
        rows = session.execute(select(
            SourceMessage.business_id, SourceMessage.phone_number,
            func.max(SourceMessage.source_id),
            func.count(SourceMessage.source_id).filter(
                SourceMessage.source_id > func.coalesce(ReadState.last_message_id, 0)),
        ).outerjoin(ReadState, and_(
            ReadState.business_id == SourceMessage.business_id,
            ReadState.phone_number == SourceMessage.phone_number,
            ReadState.profile == principal.profile,
        )).where(
            tuple_(SourceMessage.business_id, SourceMessage.phone_number).in_(keys),
            SourceMessage.role == "user",
        ).group_by(SourceMessage.business_id, SourceMessage.phone_number))
        return {(business, phone): (int(latest), int(unread))
                for business, phone, latest, unread in rows}

    def display(
        session: Session, principal: Actor, source: SourceConversation, crm: CRMConversation,
        counts: tuple[int, int] | None = None,
        payment_review: dict[str, Any] | None = None,
        human_attention_list: bool = False,
    ) -> dict[str, Any]:
        classification = dict(crm.classification)
        if classification.get("bucket") == "human_active":
            classification.update(
                bucket="awaiting_human",
                priority=4,
                priority_reason="human_waiting_customer",
                attention_since=None,
            )
        quote = checkout_quote(source.state)
        if payment_review and payment_review.get("status") == "verified" and not payment_review.get("checkout_revision"):
            payment_review = {**payment_review, "dispatch_pending": not payment_review["order_registered"]}
        since = classification.get("attention_since")
        classification["waiting_seconds"] = (
            max(0, int((now() - timestamp(since)).total_seconds())) if since else 0
        )
        classification.pop("sort_key", None)
        classification.pop("classification_version", None)
        classification.pop("inbox_release", None)
        classification.pop("notification_events", None)
        classification.pop("checkout_customer_facts", None)
        key = (source.business_id, source.phone_number)
        latest_incoming, unread = counts if counts is not None else incoming_counts(
            session, principal, [key]).get(key, (0, 0))
        return {
            "business_id": source.business_id,
            "phone_number": source.phone_number,
            "name": source.name,
            **classification,
            "stage": crm.stage,
            "tags": crm.tags,
            "assigned_to": crm.assigned_to,
            "attention_queue": classification.get("attention_queue"),
            "queue_needs_classification": classification.get("queue_needs_classification", False),
            "version": crm.version,
            "read": unread == 0,
            "unread_incoming_count": unread,
            "last_incoming_message_id": latest_incoming,
            "payment_review": payment_review,
            "checkout_quote": {key: quote[key] for key in ("revision", "total_cop") if key in quote} if quote else None,
            "chatwoot_url": settings.businesses[source.business_id].deep_link(
                source.state.get("chatwoot_conversation_id")
            ),
        }

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "whatsapp-crm"}

    @app.get("/ready")
    def ready() -> dict[str, str]:
        try:
            with engine.connect() as conn:
                version = conn.scalar(text("SELECT version_num FROM alembic_version"))
                if version not in {"0004_delivery_receipts", "0005_central_config_usage", "0006_scoped_pilot", "0007_customer_insights", "0008_commercial_events"}:
                    raise HTTPException(503, "CRM migrations required")
                if settings.customer_insights_businesses and version != "0008_commercial_events":
                    raise HTTPException(503, "CRM migrations required")
                if settings.promotion_consent_businesses and version not in {"0007_customer_insights", "0008_commercial_events"}:
                    raise HTTPException(503, "CRM migrations required")
        except SQLAlchemyError:
            raise HTTPException(503, "CRM database unavailable or migrations required") from None
        return {"status": "ready"}

    @app.get("/v1/capabilities")
    def capabilities(principal: Auth) -> dict[str, Any]:
        enabled = [name for name in principal.businesses if settings.businesses[name].operations_enabled]
        bot_sources = [name for name in principal.businesses if settings.businesses[name].bot_api_enabled]
        media_businesses = []
        media_reasons: dict[str, str] = {}
        for name in principal.businesses:
            if not settings.media_allowed(name):
                continue
            gateway = None
            try:
                gateway = bot_gateway(principal, name)
                media = gateway.media_capabilities()
                if media["media_enabled"] and media["storage_ready"]:
                    media_businesses.append(name)
                else:
                    media_reasons[name] = "bot_media_storage_not_ready"
            except (BotGatewayError, HTTPException):
                media_reasons[name] = "bot_media_unavailable"
            finally:
                if gateway is not None:
                    gateway.close()
        return {
            "source_read_only": settings.source_mode == "bot_api" and bool(bot_sources),
            "source_methods_read_only": True,
            "source_credentials_verified": False,
            "production_sources_enabled": settings.source_mode == "bot_api" and bool(bot_sources),
            "source_access_mode": settings.source_mode,
            "sync_execution": "worker",
            "crm_updates": True,
            "manual_handoff_enabled": bool(enabled),
            "manual_handoff_contract": {
                "version": 1,
                "transport": "authenticated_bot_endpoint_only",
                "implemented": True,
            },
            "human_control_businesses": enabled,
            "send_transport": "authenticated_bot_endpoint_only",
            "send_messages": bool(enabled),
            "resolve_conversations": bool(enabled),
            "resume_bot": bool(enabled),
            "notifications_enabled": settings.notifications_enabled,
            "media_enabled": bool(media_businesses),
            "media_businesses": media_businesses,
            "media": {
                "enabled": bool(media_businesses),
                "storage_ready": bool(media_businesses),
                "unavailable_businesses": media_reasons,
                "max_upload_bytes": MAX_UPLOAD_BYTES,
                "limits_by_kind": LIMITS,
                "upload_mime_types": sorted(MIMES),
                "voice_note_input_mime_types": ["audio/webm", "audio/mp4", "audio/ogg"],
            },
        }

    @app.get("/v1/businesses")
    def businesses(principal: Auth) -> list[dict[str, str]]:
        return [{"business_id": name} for name in principal.businesses]

    def bot_gateway(principal: Actor, business_id: str, phone: str | None = None) -> BotGateway:
        principal.authorize(business_id)
        if phone and business_id == "memos" and not principal.is_admin:
            with sessions() as session:
                conversation(session, principal, business_id, phone)
        try:
            return BotGateway(
                settings.businesses[business_id],
                transport=app.state.bot_transport,
                timeout=settings.bot_timeout_seconds,
                test_mode=settings.bot_test_mode,
            )
        except BotGatewayError as error:
            raise HTTPException(error.status_code, error.code) from None

    @app.get("/v1/conversations/{business_id}/{phone_number}/control")
    def authoritative_control(business_id: str, phone_number: str, principal: Auth) -> dict[str, Any]:
        gateway = bot_gateway(principal, business_id, phone_number)
        try:
            return gateway.control(phone_number)
        except BotGatewayError as error:
            raise HTTPException(error.status_code, error.code) from None
        finally:
            gateway.close()

    def execute_bot_command(
        business_id: str, phone_number: str, operation: str, payload: dict[str, Any], principal: Actor
    ) -> JSONResponse:
        with sessions() as session:
            from crm_service.models import BotCommand
            known = session.get(BotCommand, (business_id, str(payload["command_id"])))
            replay = bool(known and known.profile == principal.profile and known.phone_number == phone_number and known.operation == operation)
        gateway = bot_gateway(principal, business_id, None if replay else phone_number)
        try:
            result, status = CommandCoordinator(sessions, gateway,
                analyze_return=business_id in settings.customer_insights_businesses).execute(
                principal, phone_number, operation, payload
            )
            return JSONResponse(content=result, status_code=status)
        except BotGatewayError as error:
            raise HTTPException(error.status_code, error.code) from None
        finally:
            gateway.close()

    @app.post("/v1/conversations/{business_id}/{phone_number}/take")
    def take_human_control(
        business_id: str, phone_number: str, body: TakeInput, principal: Auth
    ) -> JSONResponse:
        payload = body.model_dump(exclude={"take_over"} if not body.take_over else None)
        return execute_bot_command(business_id, phone_number, "take", payload, principal)

    @app.post("/v1/conversations/{business_id}/{phone_number}/transfer")
    def transfer_attention(business_id: str, phone_number: str, body: TransferInput, principal: Auth) -> JSONResponse:
        if business_id != "memos" or body.target_queue not in principal.queue_actors:
            principal.authorize(business_id)
            raise HTTPException(403, "Queue transfer is not authorized")
        return execute_bot_command(business_id, phone_number, "transfer", body.model_dump(), principal)

    @app.post("/v1/conversations/{business_id}/{phone_number}/messages")
    def human_message(
        business_id: str, phone_number: str, body: HumanMessageInput, principal: Auth
    ) -> JSONResponse:
        if body.attachment_id and not settings.media_allowed(business_id):
            principal.authorize(business_id)
            raise HTTPException(404, "CRM media is not enabled for this business")
        return execute_bot_command(
            business_id, phone_number, "messages", body.model_dump(exclude_none=True), principal
        )

    @app.get("/v1/conversations/{business_id}/{phone_number}/payment-reviews/{source_message_id}/receipt")
    def receipt_attachment(
        business_id: str, phone_number: str, source_message_id: Annotated[int, Path(ge=1, le=BIGINT_MAX)],
        principal: Auth, session: DB,
    ) -> dict[str, Any]:
        conversation(session, principal, business_id, phone_number)
        if settings.media_allowed(business_id):
            receipt = session.get(SourceMessage, (business_id, source_message_id))
            if receipt is not None and receipt.phone_number == phone_number and payment_candidate(receipt):
                for asset in receipt.message_metadata["attachments"]:
                    if not isinstance(asset, dict) or asset.get("kind") != "image" or asset.get("availability") != "ready":
                        continue
                    try:
                        id_value = attachment_id(str(asset.get("id") or ""))
                        return {"attachment": safe_attachment(asset, business_id, phone_number, id_value)}
                    except (HTTPException, ValueError):
                        continue
        raise HTTPException(404, "payment_review_receipt_not_found")

    @app.post("/v1/conversations/{business_id}/{phone_number}/payment-reviews/{source_message_id}")
    def decide_payment_review(
        business_id: str, phone_number: str, source_message_id: Annotated[int, Path(ge=1, le=BIGINT_MAX)],
        body: PaymentReviewInput, principal: Auth,
    ) -> dict[str, Any]:
        # Use the same tenant and queue checks as the conversation, with no pool
        # connection or control lock held while the bot records the decision.
        with sessions() as session:
            source, crm = conversation(session, principal, business_id, phone_number)
            if crm.assigned_to and not principal.is_admin and not principal.owns(crm.assigned_to):
                raise HTTPException(403, "conversation_owned_by_another_actor")
            receipt = session.get(SourceMessage, (business_id, source_message_id))
            if receipt is None or receipt.phone_number != phone_number or not payment_candidate(receipt):
                raise HTTPException(404, "payment_review_receipt_not_found")
            quote = checkout_quote(source.state)
            if body.decision == "verified" and quote and quote.get("method") != "cash" and body.amount_cop != quote["total_cop"]:
                raise HTTPException(409, "payment_amount_does_not_match_order")
        gateway = bot_gateway(principal, business_id)
        try:
            amount = {}
            if body.decision == "verified" and body.amount_cop is not None:
                amount["amount_cop"] = body.amount_cop
                if quote and quote.get("method") != "cash":
                    amount["checkout_revision"] = quote["revision"]
            result = gateway.payment_review(phone_number, source_message_id, body.decision, principal.profile, **amount)
        except BotGatewayError as error:
            if error.ambiguous:
                raise HTTPException(503, "payment_review_outcome_unknown") from None
            raise HTTPException(error.status_code, error.code) from None
        finally:
            gateway.close()
        try:
            with sessions.begin() as session:
                conversation(session, principal, business_id, phone_number)
                review = project_confirmed_review(session, business_id, phone_number, source_message_id,
                                                  body.decision, result)
                if amount and review.get("amount_cop") != body.amount_cop:
                    raise ValueError("payment_review_amount_mismatch")
                audit(session, principal, business_id, phone_number, "crm.payment_review",
                      {"source_message_id": source_message_id, "status": body.decision, **amount})
        except ValueError:
            raise HTTPException(502, "payment_review_bot_response_invalid") from None
        return {"payment_review": review}

    @app.post("/v1/conversations/{business_id}/{phone_number}/payment-reviews/{source_message_id}/order")
    def record_payment_order(
        business_id: str, phone_number: str, source_message_id: Annotated[int, Path(ge=1, le=BIGINT_MAX)],
        body: PaymentOrderInput, principal: Auth, session: DB,
    ) -> dict[str, Any]:
        _, crm = conversation(session, principal, business_id, phone_number)
        if crm.assigned_to and not principal.is_admin and not principal.owns(crm.assigned_to):
            raise HTTPException(403, "conversation_owned_by_another_actor")
        try:
            return register_payment_order(session, business_id, phone_number, source_message_id,
                                          principal.profile, body.order_reference)
        except ValueError as error:
            raise HTTPException(404 if str(error) == "payment_review_receipt_not_found" else 409, str(error)) from None

    @app.post("/v1/conversations/{business_id}/{phone_number}/checkout-orders/{revision}")
    def record_checkout_order(business_id: str, phone_number: str, revision: str,
                              body: PaymentOrderInput, principal: Auth, session: DB) -> dict[str, Any]:
        _, crm = conversation(session, principal, business_id, phone_number)
        crm = session.get(CRMConversation, (business_id, phone_number), with_for_update=True, populate_existing=True)
        if crm.assigned_to and not principal.is_admin and not principal.owns(crm.assigned_to):
            raise HTTPException(403, "conversation_owned_by_another_actor")
        try:
            return register_ready_order(session, crm, principal.profile, revision, body.order_reference)
        except ValueError as error:
            raise HTTPException(404 if str(error) == "order_registration_not_found" else 409, str(error)) from None

    @app.post("/v1/conversations/{business_id}/{phone_number}/checkout-orders/{revision}/close")
    def close_checkout_order(business_id: str, phone_number: str, revision: str,
                             body: CloseOrderInput, principal: Auth, session: DB) -> dict[str, Any]:
        conversation(session, principal, business_id, phone_number)
        crm = session.get(CRMConversation, (business_id, phone_number), with_for_update=True, populate_existing=True)
        if crm.assigned_to and not principal.is_admin and not principal.owns(crm.assigned_to):
            raise HTTPException(403, "conversation_owned_by_another_actor")
        try:
            return close_registered_order(session, crm, principal.profile, revision, body.outcome)
        except ValueError as error:
            raise HTTPException(404 if str(error) == "order_registration_not_found" else 409, str(error)) from None

    def media_gateway(principal: Actor, business_id: str, phone: str) -> BotGateway:
        principal.authorize(business_id)
        if not settings.media_allowed(business_id):
            raise HTTPException(404, "CRM media is not enabled for this business")
        return bot_gateway(principal, business_id, phone)

    def require_upload_control(gateway: BotGateway, phone: str, principal: Actor, version: int) -> str:
        control = gateway.control(phone)
        if (
            control["version"] != version
            or control["phase"] != "human"
            or not control["is_paused"]
            or not control["confirmed"]
            or not control["can_send"]
            or not principal.owns(control.get("owner"))
        ):
            raise BotGatewayError("confirmed_human_control_required", 409)
        return str(control["owner"])

    @app.post("/v1/conversations/{business_id}/{phone_number}/attachments")
    async def upload_attachment(
        business_id: str,
        phone_number: str,
        request: Request,
        principal: Auth,
        upload_id: str,
        filename: str,
        expected_version: int = Query(ge=0),
        voice_note: bool = False,
    ) -> dict[str, Any]:
        asset_id = attachment_id(upload_id)
        # Keep the wire filename as data; never treat it as a filesystem path.
        name = attachment_filename(filename)
        mime, size = upload_parameters(
            request.headers.get("content-type", ""), request.headers.get("x-upload-size", ""), voice_note
        )
        gateway = media_gateway(principal, business_id, phone_number)
        try:
            await run_in_threadpool(
                require_upload_control, gateway, phone_number, principal, expected_version
            )
            with SpooledTemporaryFile(max_size=1024**2, mode="w+b") as spool:
                actual = 0
                async for chunk in request.stream():
                    actual += len(chunk)
                    if actual > size:
                        raise HTTPException(413, "Attachment exceeds declared size")
                    spool.write(chunk)
                if actual != size:
                    raise HTTPException(422, "Attachment length differs from X-Upload-Size")
                spool.seek(0)
                # A completed upload is not authority to send; recheck after it took time.
                upload_actor = await run_in_threadpool(
                    require_upload_control, gateway, phone_number, principal, expected_version
                )
                result = await run_in_threadpool(
                    gateway.upload_attachment,
                    phone_number,
                    asset_id,
                    name,
                    expected_version,
                    upload_actor,
                    mime,
                    size,
                    voice_note,
                    spool,
                )
            with sessions.begin() as session:
                audit(
                    session,
                    principal,
                    business_id,
                    phone_number,
                    "media.upload",
                    {
                        "attachment_id": result["id"],
                        "size_bytes": result["size_bytes"],
                        "availability": result["availability"],
                    },
                )
            return result
        except BotGatewayError as error:
            raise HTTPException(error.status_code, error.code) from None
        finally:
            gateway.close()

    @app.get("/v1/conversations/{business_id}/{phone_number}/attachments/{asset_id}")
    def attachment_metadata(
        business_id: str,
        phone_number: str,
        asset_id: str,
        principal: Auth,
    ) -> dict[str, Any]:
        asset_id = attachment_id(asset_id)
        gateway = media_gateway(principal, business_id, phone_number)
        try:
            return gateway.attachment(phone_number, asset_id, principal.profile)
        except BotGatewayError as error:
            raise HTTPException(error.status_code, error.code) from None
        finally:
            gateway.close()

    @app.get("/v1/conversations/{business_id}/{phone_number}/attachments/{asset_id}/content")
    def attachment_download(
        business_id: str,
        phone_number: str,
        asset_id: str,
        request: Request,
        principal: Auth,
        variant: str = Query(default="original", pattern="^(original|playback)$"),
    ) -> StreamingResponse:
        asset_id = attachment_id(asset_id)
        headers = range_headers(request.headers)
        gateway = media_gateway(principal, business_id, phone_number)
        try:
            # Validate identity and safe media type before streaming any bytes.
            metadata = gateway.attachment(phone_number, asset_id, principal.profile)
            response = gateway.attachment_content(phone_number, asset_id, headers, variant)
        except BotGatewayError as error:
            gateway.close()
            raise HTTPException(error.status_code, error.code) from None
        except Exception:
            gateway.close()
            raise

        def close_download() -> None:
            response.close()
            gateway.close()

        def chunks() -> Iterator[bytes]:
            try:
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    yield chunk
            finally:
                close_download()

        safe_headers = {
            key: response.headers[key]
            for key in (
                "content-length",
                "content-range",
                "accept-ranges",
                "content-disposition",
                "etag",
                "last-modified",
            )
            if key in response.headers
        }
        safe_headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            }
        )
        mime = (
            metadata.get("playback_mime_type", "audio/mp4")
            if variant == "playback"
            else metadata["mime_type"]
        )
        return StreamingResponse(
            chunks(),
            status_code=response.status_code,
            headers=safe_headers,
            media_type=mime,
            background=BackgroundTask(close_download),
        )

    @app.post("/v1/conversations/{business_id}/{phone_number}/close")
    def close_human_case(
        business_id: str, phone_number: str, body: ControlInput, principal: Auth
    ) -> JSONResponse:
        return execute_bot_command(business_id, phone_number, "close", body.model_dump(), principal)

    @app.get("/v1/conversations/{business_id}/{phone_number}/commands/{command_id}")
    def bot_command_status(
        business_id: str, phone_number: str, command_id: str, principal: Auth
    ) -> JSONResponse:
        with sessions() as session:
            from crm_service.models import BotCommand
            known = session.get(BotCommand, (business_id, command_id))
            if not known or known.phone_number != phone_number or not principal.owns(known.profile):
                conversation(session, principal, business_id, phone_number)
        gateway = bot_gateway(principal, business_id)
        try:
            if not command_id or len(command_id) > 100 or any(c in "/\\" for c in command_id):
                raise HTTPException(422, "Invalid command identity")
            result, status = CommandCoordinator(sessions, gateway,
                analyze_return=business_id in settings.customer_insights_businesses).status(principal, phone_number, command_id)
            return JSONResponse(content=result, status_code=status)
        except BotGatewayError as error:
            raise HTTPException(error.status_code, error.code) from None
        finally:
            gateway.close()

    @app.post("/v1/conversations/{business_id}/{phone_number}/dismiss")
    def dismiss_historical_case(
        business_id: str, phone_number: str, body: HistoricalDismissInput, principal: Auth
    ) -> JSONResponse:
        gateway = bot_gateway(principal, business_id, phone_number)
        try:
            result, status = CommandCoordinator(sessions, gateway).dismiss(
                principal, phone_number, body.command_id, body.version
            )
            return JSONResponse(content=result, status_code=status)
        except BotGatewayError as error:
            raise HTTPException(error.status_code, error.code) from None
        finally:
            gateway.close()

    @app.get("/v1/agents")
    def agents(principal: Auth, session: DB) -> list[dict[str, Any]]:
        return [
            {
                "profile": a.profile,
                "businesses": sorted(set(a.allowed_businesses) & set(principal.businesses)),
            }
            for a in session.scalars(select(Agent))
            if set(a.allowed_businesses) & set(principal.businesses)
        ]

    @app.get("/v1/inbox")
    def inbox(
        request: Request,
        principal: Auth,
        session: DB,
        bucket: Bucket = "awaiting_human",
        business_id: Annotated[list[str] | None, Query()] = None,
        attention_queue: Literal["retail", "wholesale"] | None = None,
        search: str = Query(default="", max_length=300),
        priority: int | None = Query(default=None, ge=0, le=4),
        assigned_to: str | None = None,
        tag: str | None = None,
        stage: str | None = None,
        payment_pending: bool = False,
        cursor: str | None = None,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        if attention_queue is not None:
            if not principal.is_admin:
                raise HTTPException(403, "Only admins can filter by attention queue")
            if business_id != ["memos"] or len(request.query_params.getlist("attention_queue")) != 1:
                raise HTTPException(400, "Attention queue requires business_id=memos")
        requested = sorted(set(business_id or principal.businesses))
        for business in requested:
            principal.authorize(business)
        scope = hashlib.sha256(
            json.dumps(
                [
                    "real-message-v3" if not search else "normalized-search-v1",
                    principal.profile,
                    principal.businesses,
                    requested,
                    bucket,
                    search,
                    priority,
                    assigned_to,
                    tag,
                    stage,
                    *([attention_queue] if attention_queue is not None else []),
                    *(["payment_pending"] if payment_pending else []),
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        query = (
            select(SourceConversation, CRMConversation)
            .join(
                CRMConversation,
                and_(
                    SourceConversation.business_id == CRMConversation.business_id,
                    SourceConversation.phone_number == CRMConversation.phone_number,
                ),
            )
            .where(CRMConversation.business_id.in_(requested), queue_clause(principal))
        )
        if attention_queue is not None:
            query = query.where(attention_queue_expression() == attention_queue)
        if payment_pending or bucket == "pending":
            query = query.where(or_(pending_payment_clause(), dispatch_payment_clause(),
                                    CRMConversation.classification["operational_order_pending"].as_boolean().is_(True)))
        human_attention_list = bucket in {"awaiting_human", "human_active"}
        if human_attention_list:
            query = query.where(CRMConversation.bucket.in_(["awaiting_human", "human_active"]),
                                CRMConversation.classification["in_human_inbox"].as_boolean().is_distinct_from(False))
        elif bucket not in {"all", "pending"}:
            query = query.where(CRMConversation.bucket == bucket)
        activity = func.coalesce(
            select(SourceMessage.created_at)
            .where(
                SourceMessage.business_id == CRMConversation.business_id,
                SourceMessage.phone_number == CRMConversation.phone_number,
                SourceMessage.role.in_(["user", "model", "asesor"]),
            )
            .order_by(SourceMessage.created_at.desc(), SourceMessage.source_id.desc())
            .limit(1)
            .correlate(CRMConversation)
            .scalar_subquery(),
            timestamp(None),
        )
        if priority is not None:
            query = query.where(CRMConversation.classification["priority"].as_integer() == priority)
        if assigned_to is not None:
            query = query.where(
                CRMConversation.assigned_to.is_(None)
                if assigned_to == "unassigned"
                else CRMConversation.assigned_to == assigned_to
            )
        if stage:
            query = query.where(CRMConversation.stage == stage)
        if tag:
            # JSONB containment isn't portable to JSON; cast only the local PostgreSQL field.
            from sqlalchemy import cast
            from sqlalchemy.dialects.postgresql import JSONB

            query = query.where(cast(CRMConversation.tags, JSONB).contains([tag]))
        if search:
            query = query.where(inbox_search_clause(search, requested))
        if cursor:
            value = decode_cursor(cursor, scope, settings)
            try:
                key = (value["sort_key"], value["business_id"], value["phone_number"])
            except KeyError:
                raise HTTPException(400, "Invalid cursor fields") from None
            query = query.where(
                or_(
                    activity < timestamp(key[0]),
                    and_(
                        activity == timestamp(key[0]),
                        tuple_(CRMConversation.business_id, CRMConversation.phone_number) > key[1:],
                    ),
                )
            )
        rows = session.execute(
            query.add_columns(activity).order_by(
                activity.desc(), CRMConversation.business_id, CRMConversation.phone_number,
            ).limit(limit + 1)
        ).all()
        # Count visible page watermarks together, not two remote SQL round trips
        # per contact. Keys already passed business/queue authorization above.
        keys = [(source.business_id, source.phone_number) for source, _, _ in rows[:limit]]
        counts = incoming_counts(session, principal, keys)
        reviews = payment_reviews(session, keys)
        items = [
            {**display(session, principal, source, crm,
                       counts.get((source.business_id, source.phone_number), (0, 0)),
                       reviews.get((source.business_id, source.phone_number)), human_attention_list=human_attention_list),
             "last_activity_at": timestamp(activity_at).isoformat() if activity_at != timestamp(None) else None}
            for source, crm, activity_at in rows[:limit]
        ]
        next_cursor = None
        if len(rows) > limit:
            last = rows[limit - 1][1]
            next_cursor = encode_cursor(
                {
                    "sort_key": timestamp(rows[limit - 1][2]).isoformat(),
                    "business_id": last.business_id,
                    "phone_number": last.phone_number,
                },
                scope,
                settings,
            )
        return {"items": items, "next_cursor": next_cursor}

    @app.get("/v1/conversations/{business_id}/{phone_number}")
    def detail(
        business_id: str,
        phone_number: str,
        principal: Auth,
        session: DB,
        limit: int = Query(default=100, ge=1, le=200),
        cursor: str | None = None,
    ) -> dict[str, Any]:
        source, crm = conversation(session, principal, business_id, phone_number)
        updates_scope = f"message-updates:{principal.profile}:{','.join(principal.businesses)}:{business_id}:{phone_number}"
        watermark = delivery_watermark(session, business_id, phone_number)
        scope = f"messages:{principal.profile}:{','.join(principal.businesses)}:{business_id}:{phone_number}"
        query = select(SourceMessage).where(
            SourceMessage.business_id == business_id,
            SourceMessage.phone_number == phone_number,
            visible_message_clause(),
        )
        if cursor:
            data = decode_cursor(cursor, scope, settings)
            query = query.where(
                tuple_(SourceMessage.created_at, SourceMessage.source_id)
                < (timestamp(data["created_at"]), int(data["id"]))
            )
        rows = session.scalars(
            query.order_by(SourceMessage.created_at.desc(), SourceMessage.source_id.desc()).limit(limit + 1)
        ).all()
        next_cursor = (
            encode_cursor(
                {"created_at": rows[limit - 1].created_at.isoformat(), "id": rows[limit - 1].source_id},
                scope,
                settings,
            )
            if len(rows) > limit
            else None
        )
        extras = {}
        if business_id in settings.promotion_consent_businesses:
            from crm_service.models import PromotionPermission
            from crm_service.promotion_permissions import QUESTION
            sender_id = settings.businesses[business_id].channel_id
            permission = session.get(PromotionPermission, (business_id, sender_id, phone_number))
            unanswered = False
            if not permission:
                unanswered = session.scalar(select(SourceMessage.source_id).where(
                    SourceMessage.business_id == business_id, SourceMessage.phone_number == phone_number,
                    SourceMessage.role == "asesor", SourceMessage.content == QUESTION,
                    SourceMessage.delivery_status.in_(("accepted", "delivered", "read")),
                    SourceMessage.message_metadata["channel_id"].as_string() == sender_id,
                ).limit(1)) is not None
            extras["promotion_permission"] = {
                "status": permission.status if permission else "unknown", "question": QUESTION,
                "event_at": permission.event_at if permission else None, "unanswered": unanswered,
            }
        if business_id in settings.customer_insights_businesses:
            from crm_service.customer_analysis import latest_analysis
            from crm_service.commercial import customer_metrics, usage_metrics
            extras["customer_analysis"] = latest_analysis(session, business_id, phone_number)
            extras["commercial_history"] = customer_metrics(session, business_id, phone_number)
            present = now()
            extras["commercial_history"]["recent_usage"] = usage_metrics(session, business_id, present - timedelta(days=30), present, phone_number)
        messages = [serialize_message(m) for m in reversed(rows[:limit])]
        payment_review = payment_reviews(session, [(business_id, phone_number)]).get((business_id, phone_number))
        if payment_review and payment_review["status"] == "verified" and not payment_review["order_registered"]:
            payment_review["dispatch_pending"] = bool(session.scalar(select(dispatch_payment_clause()).where(
                CRMConversation.business_id == business_id, CRMConversation.phone_number == phone_number,
            )))
        if cursor is None:
            analysis = extras.get("customer_analysis") or {}
            customer_data = source.state.get("customer_data") or {}
            human_context = customer_data.get("_human_context") if isinstance(customer_data, dict) else None
            bot_order = human_context.get("current_order") if isinstance(human_context, dict) else None
            saved_order = max(
                (value for value in (analysis.get("current_order"), bot_order) if isinstance(value, dict)),
                key=lambda value: timestamp(value.get("updated_at")), default=None,
            )
            current_order = project_current_order(messages, saved_order, payment_review)
            if current_order:
                extras["customer_analysis"] = {**analysis, "current_order": current_order}
        checkout = crm.classification.get("checkout_customer_facts")
        source_state = source.state
        existing_data = source_state.get("customer_data") or {}
        if checkout and isinstance(existing_data, dict):
            source_state = {**source_state, "customer_data": checkout_data_with_facts(existing_data, checkout)}
        return {
            **display(session, principal, source, crm, payment_review=payment_review),
            **extras,
            "source_state": source_state,
            "customer": source.customer,
            "handoff_delivery": source.handoff,
            "messages": messages,
            "next_cursor": next_cursor,
            "delivery_cursor": encode_cursor({"revision": watermark}, updates_scope, settings),
        }

    @app.get("/v1/conversations/{business_id}/{phone_number}/message-updates")
    def delivery_updates(
        business_id: str,
        phone_number: str,
        principal: Auth,
        session: DB,
        after: str | None = None,
        limit: int = Query(default=200, ge=1, le=200),
    ) -> dict[str, Any]:
        conversation(session, principal, business_id, phone_number)
        scope = f"message-updates:{principal.profile}:{','.join(principal.businesses)}:{business_id}:{phone_number}"
        revision = 0
        if after:
            checkpoint = decode_cursor(after, scope, settings)
            revision = checkpoint.get("revision", -1)
            if type(revision) is not int or revision < 0:
                raise HTTPException(400, "Invalid message update cursor")
        rows, next_revision, has_more = message_updates(session, business_id, phone_number, revision, limit)
        return {
            "items": [serialize_message(row) for row in rows],
            "next_cursor": encode_cursor({"revision": next_revision}, scope, settings),
            "has_more": has_more,
        }

    @app.patch("/v1/conversations/{business_id}/{phone_number}/crm")
    def update_crm(
        business_id: str, phone_number: str, body: CRMUpdate, principal: Auth, session: DB
    ) -> dict[str, Any]:
        source, crm = conversation(session, principal, business_id, phone_number, True)
        if crm.version != body.version:
            raise HTTPException(409, "CRM version changed; reload before updating")
        values = body.model_dump(exclude_unset=True, exclude={"version"})
        if business_id == "memos" and "assigned_to" in values and values["assigned_to"] != crm.assigned_to:
            raise HTTPException(409, "Use the authoritative queue transfer operation")
        if any(values.get(k, "") is None for k in ("stage", "tags")):
            raise HTTPException(422, "Stage and tags cannot be null")
        check_assignment(session, principal, business_id, body.assigned_to)
        for key, value in values.items():
            setattr(crm, key, value)
        crm.version += 1
        audit(session, principal, business_id, phone_number, "crm.update", {"fields": sorted(values)})
        return display(session, principal, source, crm)

    @app.post("/v1/conversations/{business_id}/{phone_number}/read")
    def mark_read(
        business_id: str, phone_number: str, body: ReadInput, principal: Auth, session: DB
    ) -> dict[str, Any]:
        # Reading does not mutate ownership or the projection. Serialize only
        # this operator's read watermark, never block control/sync on the CRM row.
        _, crm = conversation(session, principal, business_id, phone_number)
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"),
                        {"key": lock_id(f"crm-read:{business_id}:{phone_number}:{principal.profile}")})
        row = session.get(ReadState, (business_id, phone_number, principal.profile))
        changed = False
        if body.read:
            if row is None:
                row = ReadState(business_id=business_id, phone_number=phone_number, profile=principal.profile)
                session.add(row)
                changed = True
            incoming = select(SourceMessage.source_id).where(
                SourceMessage.business_id == business_id, SourceMessage.phone_number == phone_number,
                SourceMessage.role == "user",
            )
            if body.last_message_id is not None:
                incoming = incoming.where(SourceMessage.source_id <= body.last_message_id)
            seen = session.scalar(select(func.max(incoming.subquery().c.source_id))) or 0
            if changed or seen > (row.last_message_id or 0):
                row.read_at, row.last_message_id = now(), max(row.last_message_id or 0, seen)
                changed = True
        elif row:
            session.delete(row)
            changed = True
        if changed:
            audit(session, principal, business_id, phone_number, "crm.read", {"read": body.read})
        source = session.get(SourceConversation, (business_id, phone_number))
        assert source is not None
        session.flush()
        view = display(session, principal, source, crm)
        return {**{key: view[key] for key in ("read", "unread_incoming_count", "last_incoming_message_id")},
                "acknowledged_message_id": row.last_message_id if body.read and row else 0}

    def note_response(row: Note) -> dict[str, Any]:
        return {"id": row.id, "body": row.body, "profile": row.profile, "updated_at": row.updated_at}

    def task_response(row: Task) -> dict[str, Any]:
        return {
            "id": row.id,
            "title": row.title,
            "profile": row.profile,
            "assigned_to": row.assigned_to,
            "due_at": row.due_at,
            "completed": row.completed,
        }

    @app.get("/v1/conversations/{business_id}/{phone_number}/notes")
    def notes(
        business_id: str,
        phone_number: str,
        principal: Auth,
        session: DB,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
    ) -> list[dict[str, Any]]:
        conversation(session, principal, business_id, phone_number)
        return [
            note_response(n)
            for n in session.scalars(
                select(Note)
                .where(Note.business_id == business_id, Note.phone_number == phone_number)
                .order_by(Note.updated_at.desc(), Note.id)
                .offset(offset)
                .limit(limit)
            )
        ]

    @app.post("/v1/conversations/{business_id}/{phone_number}/notes", status_code=201)
    def add_note(
        business_id: str, phone_number: str, body: NoteInput, principal: Auth, session: DB
    ) -> dict[str, Any]:
        conversation(session, principal, business_id, phone_number)
        row = Note(
            business_id=business_id, phone_number=phone_number, profile=principal.profile, body=body.body
        )
        session.add(row)
        session.flush()
        audit(session, principal, business_id, phone_number, "note.create", {"id": row.id})
        return note_response(row)

    def scoped_note(session: Session, principal: Actor, business: str, phone: str, item: str) -> Note:
        conversation(session, principal, business, phone)
        row = session.get(Note, item)
        if not row or (row.business_id, row.phone_number) != (business, phone):
            raise HTTPException(404, "Note not found")
        return row

    @app.get("/v1/conversations/{business_id}/{phone_number}/notes/{item_id}")
    def get_note(
        business_id: str, phone_number: str, item_id: str, principal: Auth, session: DB
    ) -> dict[str, Any]:
        return note_response(scoped_note(session, principal, business_id, phone_number, item_id))

    @app.patch("/v1/conversations/{business_id}/{phone_number}/notes/{item_id}")
    def edit_note(
        business_id: str, phone_number: str, item_id: str, body: NoteInput, principal: Auth, session: DB
    ) -> dict[str, Any]:
        row = scoped_note(session, principal, business_id, phone_number, item_id)
        row.body, row.updated_at = body.body, now()
        audit(session, principal, business_id, phone_number, "note.update", {"id": row.id})
        return note_response(row)

    @app.delete("/v1/conversations/{business_id}/{phone_number}/notes/{item_id}", status_code=204)
    def delete_note(business_id: str, phone_number: str, item_id: str, principal: Auth, session: DB) -> None:
        row = scoped_note(session, principal, business_id, phone_number, item_id)
        session.delete(row)
        audit(session, principal, business_id, phone_number, "note.delete", {"id": row.id})

    @app.get("/v1/conversations/{business_id}/{phone_number}/tasks")
    def tasks(
        business_id: str,
        phone_number: str,
        principal: Auth,
        session: DB,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
    ) -> list[dict[str, Any]]:
        conversation(session, principal, business_id, phone_number)
        return [
            task_response(t)
            for t in session.scalars(
                select(Task)
                .where(Task.business_id == business_id, Task.phone_number == phone_number)
                .order_by(Task.id)
                .offset(offset)
                .limit(limit)
            )
        ]

    @app.post("/v1/conversations/{business_id}/{phone_number}/tasks", status_code=201)
    def add_task(
        business_id: str, phone_number: str, body: TaskInput, principal: Auth, session: DB
    ) -> dict[str, Any]:
        conversation(session, principal, business_id, phone_number)
        check_assignment(session, principal, business_id, body.assigned_to)
        row = Task(
            business_id=business_id, phone_number=phone_number, profile=principal.profile, **body.model_dump()
        )
        session.add(row)
        session.flush()
        audit(session, principal, business_id, phone_number, "task.create", {"id": row.id})
        return task_response(row)

    def scoped_task(session: Session, principal: Actor, business: str, phone: str, item: str) -> Task:
        conversation(session, principal, business, phone)
        row = session.get(Task, item)
        if not row or (row.business_id, row.phone_number) != (business, phone):
            raise HTTPException(404, "Task not found")
        return row

    @app.get("/v1/conversations/{business_id}/{phone_number}/tasks/{item_id}")
    def get_task(
        business_id: str, phone_number: str, item_id: str, principal: Auth, session: DB
    ) -> dict[str, Any]:
        return task_response(scoped_task(session, principal, business_id, phone_number, item_id))

    @app.patch("/v1/conversations/{business_id}/{phone_number}/tasks/{item_id}")
    def edit_task(
        business_id: str, phone_number: str, item_id: str, body: TaskUpdate, principal: Auth, session: DB
    ) -> dict[str, Any]:
        row = scoped_task(session, principal, business_id, phone_number, item_id)
        check_assignment(session, principal, business_id, body.assigned_to)
        values = body.model_dump(exclude_unset=True)
        if any(values.get(key, "") is None for key in ("title", "completed")):
            raise HTTPException(422, "Title and completed cannot be null")
        for key, value in values.items():
            setattr(row, key, value)
        audit(session, principal, business_id, phone_number, "task.update", {"id": row.id})
        return task_response(row)

    @app.delete("/v1/conversations/{business_id}/{phone_number}/tasks/{item_id}", status_code=204)
    def delete_task(business_id: str, phone_number: str, item_id: str, principal: Auth, session: DB) -> None:
        row = scoped_task(session, principal, business_id, phone_number, item_id)
        session.delete(row)
        audit(session, principal, business_id, phone_number, "task.delete", {"id": row.id})

    @app.get("/v1/pipeline")
    def pipeline(principal: Auth, session: DB) -> dict[str, Any]:
        rows = session.execute(
            select(CRMConversation.business_id, CRMConversation.stage, func.count())
            .where(CRMConversation.business_id.in_(principal.businesses), queue_clause(principal))
            .group_by(CRMConversation.business_id, CRMConversation.stage)
        )
        return {"items": [{"business_id": b, "stage": s, "count": c} for b, s, c in rows]}

    @app.get("/v1/analytics")
    def analytics(principal: Auth, session: DB) -> dict[str, Any]:
        rows = session.execute(
            select(CRMConversation.business_id, CRMConversation.bucket, func.count())
            .where(CRMConversation.business_id.in_(principal.businesses), queue_clause(principal))
            .group_by(CRMConversation.business_id, CRMConversation.bucket)
        )
        return {
            "snapshot_at": now(),
            "items": [{"business_id": b, "bucket": s, "count": c} for b, s, c in rows],
        }

    @app.get("/v1/notifications")
    def notifications(
        principal: Auth, session: DB, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)
    ) -> dict[str, Any]:
        agent = session.get(Agent, principal.profile)
        allowed = [b for b in principal.businesses if agent and preference(agent, b, "in_app")]
        snapshot_kind = CRMConversation.classification["notification_events"][cast(NotificationEvent.transition, String)]["kind"].as_string()
        query = (
            select(NotificationEvent, CRMConversation, SourceConversation)
            .select_from(NotificationEvent)
            .join(CRMConversation, and_(CRMConversation.business_id == NotificationEvent.business_id,
                                       CRMConversation.phone_number == NotificationEvent.phone_number))
            .join(SourceConversation, and_(SourceConversation.business_id == NotificationEvent.business_id,
                                           SourceConversation.phone_number == NotificationEvent.phone_number))
            .where(NotificationEvent.business_id.in_(allowed))
            .where(or_(
                CRMConversation.transition == NotificationEvent.transition,
                snapshot_kind.is_not(None),
            ))
            .where(queue_clause(principal), or_(
                CRMConversation.classification["in_human_inbox"].as_boolean().is_distinct_from(False),
                snapshot_kind.in_(["payment_review", "order_registration"]),
            ))
            .where(NotificationEvent.created_at >= timestamp(agent.preferences.get("_crm_operator", {}).get("since") if agent else None))
            .order_by(NotificationEvent.created_at.desc(), NotificationEvent.id)
            .offset(offset)
            .limit(limit)
        )
        if not principal.is_admin:
            query = query.where(or_(CRMConversation.assigned_to.is_(None), CRMConversation.assigned_to.in_([principal.profile, *principal.aliases])))
        return {
            "snapshot_at": now(),
            "items": [
                {
                    **notice_content(session, e, crm, source),
                    "id": e.id,
                    "business_id": e.business_id,
                    "phone_number": e.phone_number,
                    "url": e.link,
                    "created_at": e.created_at,
                }
                for e, crm, source in session.execute(query)
                if agent and notification_allowed(session, e, agent, "in_app")
            ]
        }

    @app.get("/v1/me/preferences")
    def preferences(principal: Auth, session: DB) -> dict[str, Any]:
        row = session.get(Agent, principal.profile)
        return (
            {b: {channel: preference(row, b, channel) for channel in ("in_app", "web_push")} for b in principal.businesses}
            if row
            else {}
        )

    @app.patch("/v1/me/preferences")
    def update_preferences(body: PreferencesInput, principal: Auth, session: DB) -> dict[str, bool]:
        principal.authorize(body.business_id)
        row = session.get(Agent, principal.profile)
        assert row is not None
        row.preferences = {
            **row.preferences,
            body.business_id: {"in_app": body.in_app, "web_push": body.web_push},
        }
        if principal.is_admin:
            routing = row.preferences.get("_crm_operator", {})
            row.preferences = {**row.preferences, "_crm_operator": {**routing, "admin_opt_in": {
                **routing.get("admin_opt_in", {}), body.business_id: body.in_app or body.web_push,
            }}}
        audit(session, principal, body.business_id, "", "preferences.update")
        return {"ok": True}

    @app.get("/v1/push/config")
    def notification_config(principal: Auth, session: DB) -> dict[str, Any]:
        label = "Admin" if principal.is_admin else (
            "Tanaka / Velvet" if {"tanaka", "velvet"}.issubset(principal.businesses) else
            "Memo’s Mayoristas" if principal.attention_queue == "wholesale" else
            "Memo’s Detal" if "memos" in principal.businesses else ", ".join(principal.businesses)
        )
        subscriptions = session.scalars(select(PushSubscription).where(
            PushSubscription.profile == principal.profile,
        ).order_by(PushSubscription.active.desc(), PushSubscription.created_at.desc()).limit(20)).all()
        agent = session.get(Agent, principal.profile)
        outcomes: dict[str, dict[str, Any]] = {}
        for sub_id, state, count, changed_at in session.execute(
            select(PushDelivery.subscription_id, PushDelivery.status, func.count(), func.max(PushDelivery.retry_at))
            .where(PushDelivery.subscription_id.in_([s.id for s in subscriptions]))
            .group_by(PushDelivery.subscription_id, PushDelivery.status)
        ):
            outcomes.setdefault(sub_id, {})[state] = {"count": count, "last_at": changed_at}
        return {**push_config(settings), "allowed_businesses": list(principal.businesses),
                "server_time": now(),
                "operator": principal.profile, "operator_label": label,
                "preferences": {b: {c: bool(agent and preference(agent, b, c)) for c in ("in_app", "web_push")}
                                for b in principal.businesses},
                "subscriptions": [{"id": s.id, "active": s.active,
                                   "device_label": s.subscription.get("_device_label", "Dispositivo sin nombre"),
                                   "last_seen_at": s.subscription.get("_last_seen_at"),
                                   "outcomes": outcomes.get(s.id, {})} for s in subscriptions]}

    @app.post("/v1/push/receipt")
    def push_receipt(body: PushReceipt, session: DB) -> dict[str, bool]:
        if not push_config(settings)["configured"] or not receipt_valid(
            settings, body.event_id, body.subscription_id, body.expires, body.token
        ):
            raise HTTPException(401, "invalid_push_receipt")
        delivery = session.get(PushDelivery, (body.event_id, body.subscription_id), with_for_update=True)
        sub = session.get(PushSubscription, body.subscription_id)
        if not delivery or not sub or not sub.active:
            raise HTTPException(404, "push_delivery_not_available")
        # Receipt token authorizes only this outbox pair, never read/control/send.
        rank = {"pending": 0, "sent": 1, "superseded": 2, "presented": 3, "opened": 4}
        if rank.get(body.stage, -1) > rank.get(delivery.status, -1):
            delivery.status, delivery.retry_at = body.stage, now()
        return {"ok": True}

    @app.post("/v1/push/subscriptions", status_code=201)
    def subscribe(body: PushInput, principal: Auth, session: DB) -> dict[str, str]:
        try:
            allowed = endpoint_allowed(body.endpoint, settings)
        except ValueError:
            allowed = False
        if not allowed:
            raise HTTPException(422, "Push endpoint is not an allowed push provider")
        digest = endpoint_hash(body.endpoint)
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_id("push:" + digest)})
        # Endpoint belongs to one actor, no cross-profile subscription takeover.
        row = session.scalar(
            select(PushSubscription).where(PushSubscription.endpoint_hash == digest).with_for_update()
        )
        if row and row.profile != principal.profile and not (row.profile in principal.retired_profiles and not row.active):
            raise HTTPException(409, "Subscription already registered to another profile")
        if row is None:
            row = PushSubscription(profile=principal.profile, endpoint_hash=digest)
            session.add(row)
        elif not row.active:
            row.created_at = now()
        row.profile = principal.profile
        previous_subscription = row.subscription or {}
        receipt_since = previous_subscription.get("_receipt_since") if previous_subscription.get("_receipt_version") == 1 else None
        row.subscription, row.active = {"endpoint": body.endpoint, "keys": body.keys.model_dump(),
                                        "_device_label": body.device_label, "_last_seen_at": now().isoformat(),
                                        "_receipt_version": body.receipt_version, "_receipt_since": receipt_since or now().isoformat(),
                                        "_login_profile": principal.login_profile or principal.profile}, True
        session.flush()
        audit(session, principal, "", "", "push.subscribe", {"id": row.id})
        return {"id": row.id, "operator": principal.profile}

    @app.delete("/v1/push/subscriptions/{item_id}", status_code=204)
    def unsubscribe(item_id: str, principal: Auth, session: DB) -> None:
        row = session.get(PushSubscription, item_id)
        if not row or row.profile != principal.profile:
            raise HTTPException(404, "Subscription not found")
        row.active = False
        audit(session, principal, "", "", "push.unsubscribe", {"id": row.id})

    @app.get("/v1/sync-status")
    def sync_status(principal: Auth, session: DB) -> dict[str, Any]:
        items = []
        for business in principal.businesses:
            row = session.get(SyncStatus, business)
            items.append(
                {
                    "business_id": business,
                    "baseline_complete": bool(row and row.baseline_complete),
                    "last_success": row.last_success if row else None,
                    "last_error": row.last_error if row else None,
                    "data_quality_warnings": row.warnings if row else [],
                    "run_state": row.run_state if row else "pending",
                    "next_retry_at": row.next_retry_at if row else None,
                    "metrics": row.metrics if row else {},
                    "stale": not row
                    or not row.last_success
                    or row.last_success < now() - timedelta(minutes=5),
                }
            )
        return {"items": items}

    def internal_auth(request: Request) -> None:
        if (
            request.headers.get("origin")
            or request.headers.get("sec-fetch-site")
            or not hmac.compare_digest(request.headers.get("x-crm-sync-secret", ""), settings.sync_secret)
        ):
            raise HTTPException(401, "Internal authentication required")

    @app.post("/internal/sync", status_code=202, dependencies=[Depends(internal_auth)])
    def run_sync(request: Request, body: SyncInput, session: DB) -> dict[str, Any]:
        internal_auth(request)
        if body.business_id not in settings.businesses:
            raise HTTPException(422, "Unknown business")
        session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": lock_id("job:" + body.business_id + ":" + body.idempotency_key)},
        )
        row = session.scalar(
            select(SyncRequest).where(
                SyncRequest.business_id == body.business_id,
                SyncRequest.idempotency_key == body.idempotency_key,
            )
        )
        if row is None:
            row = SyncRequest(business_id=body.business_id, idempotency_key=body.idempotency_key)
            session.add(row)
            session.flush()
        return job_response(row)

    @app.get("/internal/sync/{request_id}", dependencies=[Depends(internal_auth)])
    def get_sync(request_id: str, request: Request, session: DB) -> dict[str, Any]:
        internal_auth(request)
        row = session.get(SyncRequest, request_id)
        if row is None:
            raise HTTPException(404, "Sync request not found")
        return job_response(row)

    app.include_router(create_admin_router(settings, actor, db))
    from crm_service.bot_management import create_router as create_management_router
    app.include_router(create_management_router(settings, actor, sessions))
    # Explicit opt-in only: the legacy commercial API does not acquire a new
    # dependency just because this code is present in the shared repository.
    if __import__("os").environ.get("CHATTY_RUNTIME_REGISTRY_ENABLED") == "true":
        from crm_service.runtime_registry import create_runtime_router
        app.include_router(create_runtime_router(settings, sessions))
    from crm_service.runtime_service import install
    install(app)
    return app

