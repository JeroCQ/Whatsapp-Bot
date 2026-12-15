from datetime import datetime, timedelta, timezone
import hashlib
import uuid

from supabase import create_client
from config import config
from observability import message_metadata, message_event_key, operational_event
from human_support import human_handoffs_enabled, human_support_provider, uses_crm

from chatty_context import ScopedStorage

class BusinessStorage:
    """Keep existing table/RPC contracts and IDs while sharing one project.

    The prefix is server-configured, never a chat/browser parameter. Storage
    object keys already carry the business and retain their original paths.
    """
    def __init__(self, client, prefix):
        self.client, self.prefix = client, prefix

    def table(self, name):
        if self.prefix and name not in {
            "customers", "conversation_states", "message_logs", "processed_webhook_events",
            "dashboard_admins", "catalog_assets", "handoff_deliveries", "crm_control_commands",
            "crm_send_attempts", "crm_media_assets", "orders",
        }:
            raise ValueError("Unknown central business table")
        return self.client.table(self.prefix + name)

    def rpc(self, name, params):
        if self.prefix and name not in {"crm_control_dispatch", "crm_control_view"}:
            raise ValueError("Unknown central business operation")
        return self.client.rpc(self.prefix + name, params)

    def __getattr__(self, name):
        return getattr(self.client, name)


client = create_client(config.SUPABASE_URL, config.SUPABASE_KEY)
supabase = ScopedStorage(
    BusinessStorage(client, config.SUPABASE_TABLE_PREFIX) if config.SUPABASE_TABLE_PREFIX else client
)


def get_catalog_assets(*, raise_on_error=False):
    """Return this isolated deployment's active dashboard-managed catalogs."""
    try:
        return (
            supabase.table("catalog_assets")
            .select("*")
            .eq("business_id", config.BUSINESS_ID)
            .order("created_at")
            .execute()
            .data
            or []
        )
    except Exception:
        if raise_on_error:
            raise
        # Rolling upgrades keep the legacy Railway catalog working until the
        # canonical existing-brand SQL has been applied.
        return []


def _first(data):
    return data[0] if data else None


def get_or_create_customer_state(phone_number: str, name: str = "Cliente"):
    """Create customer/state rows safely and return the current state."""
    try:
        state = _first(supabase.table("conversation_states").select("*").eq(
            "phone_number", phone_number).execute().data)
        if state is None:
            supabase.table("customers").upsert(
                {"phone_number": phone_number, "name": name},
                on_conflict="phone_number",
                ignore_duplicates=True,
            ).execute()
        # Control/handoff recovery can create the contact before Meta supplies
        # its profile. Replace only that placeholder, never an existing name.
        actual_name = name.strip() if isinstance(name, str) else ""
        if actual_name and actual_name.casefold() not in {"cliente", "client", "customer"}:
            try:
                supabase.table("customers").update({"name": actual_name}).eq(
                    "phone_number", phone_number
                ).or_('name.is.null,name.eq."",name.ilike.cliente,name.ilike.client,name.ilike.customer').execute()
            except Exception:
                print("[CUSTOMER_PROFILE] Placeholder update unavailable", flush=True)
        if state is not None:
            return state
        supabase.table("conversation_states").upsert(
            {
                "phone_number": phone_number,
                "current_state": "GREETING",
                "is_paused": False,
            },
            on_conflict="phone_number",
            ignore_duplicates=True,
        ).execute()
        state_res = supabase.table("conversation_states").select("*").eq("phone_number", phone_number).execute()
        return _first(state_res.data)
    except Exception as e:
        print(f"Error en DB (get_or_create): {e}")
        return None


def update_bot_state(phone_number: str, new_state: str):
    supabase.table("conversation_states").update({"current_state": new_state}).eq("phone_number", phone_number).execute()


def pause_bot_for_handoff(phone_number: str, reason: str):
    if not human_handoffs_enabled(config):
        return
    if uses_crm(config):
        # The bot, not the CRM mirror, owns this atomic state transition.
        # Lazy imports preserve the existing database/observability dependency graph.
        from human_control_store import apply_control
        from observability import current_trace

        source_event_id = current_trace().get("source_event_id")
        source_id = source_event_id or uuid.uuid4().hex
        outcome = apply_control(
            phone_number, "handoff", command_id=f"handoff:{source_id}", actor="bot",
            expected_version=None, payload={"reason": reason},
        )
        if source_event_id and outcome.get("control", {}).get("phase") == "waiting":
            operational_event("TURN_OUTCOME", phone=phone_number, stage="HANDOFF",
                              reason="awaiting_advisor", result="waiting")
        return outcome
    supabase.table("conversation_states").update({
        "current_state": "HUMAN_HANDOFF",
        "is_paused": True,
        "handoff_reason": reason,
    }).eq("phone_number", phone_number).execute()


def ensure_bot_only_state(phone_number: str, state: dict | None):
    """Release this deployment's stale Chatwoot handoff after disabling it.

    Bot-only mode deliberately returns local Chatwoot cases to the bot. A bare
    pause without a handoff state or linked case is preserved, as are history,
    checkout memory, and every unrelated state/preference. The observed fields
    form a conditional update so a concurrent state change is never overwritten.
    """
    if human_support_provider(config) != "bot_only" or not state:
        return state
    if state.get("crm_control_phase") in {"waiting", "pausing", "human"}:
        # Changing a provider flag is not a substitute for the bot's close command.
        return state
    if state.get("current_state") != "HUMAN_HANDOFF" and not state.get("chatwoot_conversation_id"):
        return state
    values = {"is_paused": False, "chatwoot_conversation_id": None, "handoff_reason": None}
    if state.get("current_state") == "HUMAN_HANDOFF":
        # GREETING is the existing active enum value in fresh and upgraded DBs.
        values["current_state"] = "GREETING"
    query = supabase.table("conversation_states").update(values).eq("phone_number", phone_number)
    for key in ("current_state", "is_paused", "chatwoot_conversation_id", "handoff_reason"):
        observed = state.get(key)
        query = query.is_(key, "null") if observed is None else query.eq(key, observed)
    result = query.execute()
    if result.data:
        return {**state, **values, **result.data[0]}
    # A concurrent change won the conditional update; use its actual state.
    latest = supabase.table("conversation_states").select("*").eq("phone_number", phone_number).execute()
    return _first(latest.data) or state


def pause_bot_for_human_activity(phone_number: str, conversation_id: int):
    """Preserve the original reason while restoring human control for this case."""
    return supabase.table("conversation_states").update({"current_state": "HUMAN_HANDOFF", "is_paused": True}).eq(
        "phone_number", phone_number).eq("chatwoot_conversation_id", conversation_id).execute()


def update_chatwoot_conversation_id(phone_number: str, conv_id: int):
    """Guarda el ID del ticket de Chatwoot en el usuario."""
    supabase.table("conversation_states").update({"chatwoot_conversation_id": conv_id}).eq("phone_number", phone_number).execute()


def recover_failed_handoff(phone_number: str):
    """Legacy callers must keep human control; recovery lives in handoff_delivery."""
    return supabase.table("conversation_states").update({
        "current_state": "HUMAN_HANDOFF", "is_paused": True,
    }).eq("phone_number", phone_number).eq("is_paused", True).is_("chatwoot_conversation_id", "null").execute()


def get_phone_by_chatwoot_id(conv_id: int):
    """Busca el número de WhatsApp usando el ID del ticket de Chatwoot."""
    res = supabase.table("conversation_states").select("phone_number").eq("chatwoot_conversation_id", conv_id).execute()
    row = _first(res.data)
    return row["phone_number"] if row else None


def claim_webhook_event(source: str, event_id: str, phone_number: str = None) -> bool:
    """Return True only the first time a webhook event is seen."""
    if not event_id:
        return True
    try:
        result = supabase.table("processed_webhook_events").upsert(
            {
                "source": source,
                "event_id": event_id,
                "phone_number": phone_number,
                "status": "received",
            },
            on_conflict="source,event_id",
            ignore_duplicates=True,
        ).execute()
        return bool(result.data)
    except Exception as e:
        print(f"[DB WARN] No se pudo registrar idempotencia {source}:{event_id}: {e}")
        return True


def mark_webhook_event_processed(source: str, event_id: str, status: str = "processed", error: str = None):
    if not event_id:
        return
    try:
        supabase.table("processed_webhook_events").update({
            "status": status,
            "processed_at": datetime.now(timezone.utc).isoformat(),
            "error": error,
        }).eq("source", source).eq("event_id", event_id).execute()
    except Exception as e:
        print(f"[DB WARN] No se pudo actualizar idempotencia {source}:{event_id}: {e}")


def save_message_log(phone_number: str, role: str, content: str, *, metadata=None, event_key=None):
    """Guarda un mensaje en el historial."""
    if content is None:
        content = ""
    try:
        details = message_metadata(role)
        details.update(metadata or {})
        if details.get("source") in {"bot_response", "human"}:
            details["inbound_message_ids"] = unanswered_inbound_message_ids(phone_number, details.get("inbound_message_ids", []))
        row = {
            "phone_number": phone_number,
            "role": role,
            "content": content,
            "metadata": details,
            "event_key": event_key or message_event_key(phone_number, role, content, details),
        }
        if row["event_key"]:
            supabase.table("message_logs").upsert(row, on_conflict="event_key", ignore_duplicates=True).execute()
        else:
            supabase.table("message_logs").insert(row).execute()
    except Exception as e:
        print(f"Error guardando log de mensaje: {e}")


_ACCEPTED_QUESTION_STATUSES = ("accepted", "delivered", "read")
_PLANNED_QUESTION_STATUSES = ("sending", "unknown", *_ACCEPTED_QUESTION_STATUSES)


def _promotion_question_attempt(phone_number, statuses):
    from promotion_permission import QUESTION

    value = '"' + QUESTION.replace('\\', '\\\\').replace('"', '\\"') + '"'
    return (supabase.table("crm_send_attempts").select("attempt_id").eq("business_id", config.BUSINESS_ID)
            .eq("phone_number", phone_number).in_("status", statuses).or_(
                f"request->payload->>text.eq.{value},request->payload->text->>body.eq.{value},"
                f"request->payload->interactive->body->>text.eq.{value}"))


def _promotion_question_log(phone_number):
    from promotion_permission import QUESTION

    return supabase.table("message_logs").select("id").eq("phone_number", phone_number).eq("content", QUESTION)


def promotion_question_exists(phone_number, provider_id, *, at=None, after=None):
    if not provider_id:
        return False
    logged = (_promotion_question_log(phone_number).eq("metadata->>provider_message_id", provider_id)
              .or_(f"role.eq.asesor,and(role.eq.model,metadata->>business_id.eq.{config.BUSINESS_ID})"))
    attempted = _promotion_question_attempt(phone_number, _ACCEPTED_QUESTION_STATUSES).eq("provider_message_id", provider_id)
    if at is not None:
        latest = (at + timedelta(minutes=1)).isoformat()
        logged, attempted = logged.lte("created_at", latest), attempted.lte("created_at", latest)
    if after is not None:
        since = after.isoformat()
        logged, attempted = logged.gt("created_at", since), attempted.gt("created_at", since)
    return bool(logged.limit(1).execute().data or attempted.limit(1).execute().data)


def promotion_question_available(phone_number):
    asked = _promotion_question_attempt(phone_number, _PLANNED_QUESTION_STATUSES).limit(1).execute()
    if asked.data:
        return False
    sent = (_promotion_question_log(phone_number).eq("role", "model")
            .eq("metadata->>business_id", config.BUSINESS_ID)
            .neq("metadata->>provider_message_id", "").limit(1).execute())
    if sent.data:
        return False
    answered = supabase.table("message_logs").select("id").eq("phone_number", phone_number).eq(
        "metadata->>source", "promotion_permission").limit(1).execute()
    return not answered.data


def _verified_promotion_event(phone_number, row):
    from black_week import ACTIONS, OFFERS, TANAKA_ACTIONS, VERSION as BLACK_WEEK_VERSION, message_id
    from promotion_permission import VERSION, choice_from_message

    meta = row["metadata"]
    status, version = meta["permission_status"], meta["permission_version"]
    inbound = meta["source_event_id"]
    question = meta.get("permission_question_id")
    at = datetime.fromisoformat(meta["received_at"].replace("Z", "+00:00"))
    if (at.tzinfo is None or not message_id(inbound) or status not in {"granted", "denied", "revoked"}
            or (question is not None and (not message_id(question) or question == inbound))):
        raise ValueError("Invalid promotion evidence")
    if version == BLACK_WEEK_VERSION:
        choices = TANAKA_ACTIONS if config.BUSINESS_ID == "tanaka" else ACTIONS
        if ((config.BUSINESS_ID, str(config.WA_PHONE_NUMBER_ID)) not in OFFERS
                or not question or choices.get(row["content"]) != status):
            raise ValueError("Unverified campaign permission")
    elif version == VERSION:
        evidence = {"type": "text", "text": {"body": row["content"]}, "context": {"id": question}}
        if (choice_from_message(evidence) != (status, question)
                or (question and not promotion_question_exists(phone_number, question, at=at))):
            raise ValueError("Unverified promotion permission")
    else:
        raise ValueError("Unknown promotion evidence version")
    return status, version, question, at


def promotion_permission_status(phone_number):
    """Read verified local webhook evidence for the current business and sender."""
    from black_week import VERSION as BLACK_WEEK_VERSION

    def latest_event():
        return (supabase.table("message_logs").select("id,content,metadata").eq("phone_number", phone_number)
                .eq("role", "system").eq("metadata->>source", "promotion_permission")
                .eq("metadata->>business_id", config.BUSINESS_ID)
                .eq("metadata->>channel_id", str(config.WA_PHONE_NUMBER_ID))
                .order("metadata->>received_at", desc=True).order("id", desc=True).limit(1))

    try:
        rows = latest_event().execute().data
        if not rows:
            return "unknown"
        status, version, question, at = _verified_promotion_event(phone_number, rows[0])
        if status != "granted":
            return status

        # The same stale-grant protection used by the CRM consent projection.
        previous = latest_event().in_("metadata->>permission_status", ("denied", "revoked")).execute().data
        if previous:
            previous_status, _, _, previous_at = _verified_promotion_event(phone_number, previous[0])
            if (at <= previous_at or version == BLACK_WEEK_VERSION
                    or (question and not promotion_question_exists(phone_number, question, at=at, after=previous_at))):
                return previous_status
        return status
    except Exception:
        return "unavailable"


def store_promotion_answer(phone_number, inbound_id, received_at, answer, question_id, evidence, *, version=None):
    from promotion_permission import VERSION

    # Unlike the best-effort conversational log, a failed consent write must
    # fail the webhook so Meta can redeliver the same signed event.
    supabase.table("message_logs").upsert({
        "phone_number": phone_number, "role": "system", "content": evidence[:160],
        "event_key": f"promotion:{config.WA_PHONE_NUMBER_ID}:{inbound_id}",
        "metadata": {"business_id": config.BUSINESS_ID, "channel_id": str(config.WA_PHONE_NUMBER_ID),
                     "source": "promotion_permission", "source_event_id": inbound_id,
                     "received_at": received_at.isoformat(), "permission_status": answer,
                     "permission_question_id": question_id, "permission_version": version or VERSION},
    }, on_conflict="event_key", ignore_duplicates=True).execute()


def store_campaign_exposure(phone_number, provider_id, observed_at, evidence, *, sent_at=None):
    from black_week import CAMPAIGN_SOURCE, VERSION, campaign_summary, message_id

    channel_id = str(config.WA_PHONE_NUMBER_ID)
    summary = campaign_summary(config.BUSINESS_ID, channel_id)
    if summary is None or (not message_id(provider_id) and not (provider_id is None and evidence == "reported_send" and sent_at)):
        raise ValueError("Invalid Black Week sender or message identity")
    identity = provider_id or "report:" + hashlib.sha256(f"{phone_number}:{sent_at.isoformat()}".encode()).hexdigest()
    row = {
        "phone_number": phone_number, "role": "system", "content": summary,
        "event_key": f"campaign:{VERSION}:{channel_id}:{identity}",
        "metadata": {"source": CAMPAIGN_SOURCE, "campaign_version": VERSION, "campaign_evidence": evidence,
                     "business_id": config.BUSINESS_ID, "channel_id": channel_id,
                     "provider_message_id": provider_id, "observed_at": observed_at.isoformat()},
    }
    if sent_at is not None:
        row["created_at"] = sent_at.isoformat()
    supabase.table("message_logs").upsert(row, on_conflict="event_key", ignore_duplicates=True).execute()


def store_campaign_button(phone_number, inbound_id, original_id, received_at, label, payload, action):
    from black_week import VERSION

    channel = str(config.WA_PHONE_NUMBER_ID)
    event = {
        "source": "campaign_button", "business_id": config.BUSINESS_ID, "channel_id": channel,
        "campaign_version": VERSION, "source_event_id": inbound_id, "original_message_id": original_id,
        "received_at": received_at.isoformat(), "action": action, "button_label": label,
    }
    if isinstance(payload, str) and 0 < len(payload) <= 256 and payload.isprintable():
        event["button_payload"] = payload
    supabase.table("message_logs").upsert({
        "phone_number": phone_number, "role": "system", "content": "Respuesta a plantilla registrada.",
        "event_key": f"campaign-button:{channel}:{inbound_id}", "metadata": event,
    }, on_conflict="event_key", ignore_duplicates=True).execute()


def unanswered_inbound_message_ids(phone_number, current_ids=()):
    """Link a direct reply to unanswered incoming IDs; notes/follow-ups don't count."""
    try:
        rows = supabase.table("message_logs").select("role,content,metadata").eq("phone_number", phone_number).order("created_at", desc=True).order("id", desc=True).limit(50).execute().data or []
        answered, pending = set(), []
        for row in rows:
            data = row.get("metadata") or {}
            if data.get("business_id") not in (None, config.BUSINESS_ID):
                continue
            if data.get("source") in {"bot_response", "human"}:
                answered.update(data.get("inbound_message_ids") or [])
                break
            if row.get("role") == "system" and str(row.get("content", "")).startswith("RESOLVED:"):
                break
            elif row.get("role") == "user" and data.get("source_event_id"):
                identifier = data["source_event_id"]
                if identifier not in answered:
                    pending.append(identifier)
        return list(dict.fromkeys([*reversed(pending), *current_ids]))
    except Exception:
        return list(current_ids)


def update_inbound_transcript(phone_number, event_id, transcript):
    if not event_id:
        return
    rows = supabase.table("message_logs").select("id,metadata").eq("phone_number", phone_number).eq(
        "role", "user").eq("metadata->>source_event_id", event_id).execute().data or []
    for row in rows:
        stored_metadata = row.get("metadata")
        stored_metadata = stored_metadata if isinstance(stored_metadata, dict) else {}
        metadata = {
            **message_metadata("user"),
            **stored_metadata,
            "source_event_id": event_id,
            "input_type": "audio",
            "is_transcription": True,
        }
        # Preserve the original incoming timestamp and correlation metadata, and
        # update only its existing row rather than logging a second user message.
        supabase.table("message_logs").update({"content": transcript, "metadata": metadata}).eq(
            "id", row["id"]).eq("phone_number", phone_number).eq("role", "user").eq(
            "metadata->>source_event_id", event_id).execute()


def update_follow_up_preferences(phone_number, values):
    allowed = {key: value for key, value in values.items() if key in {
        "follow_up_not_before", "follow_up_suppressed", "follow_up_suppression_reason"}}
    if allowed:
        supabase.table("conversation_states").update(allowed).eq("phone_number", phone_number).execute()


def update_conversation_memory(phone_number: str, customer_data: dict, order_summary: str, *, control_version=None,
                               control_phase="ai"):
    """Persist checkout facts so they survive context windows and handoffs."""
    try:
        query = supabase.table("conversation_states").update({
            "customer_data": customer_data or {},
            "order_summary": order_summary or None,
        }).eq("phone_number", phone_number)
        if type(control_version) is int:
            query = query.eq("crm_control_version", control_version).eq("crm_control_phase", control_phase).eq(
                "is_paused", control_phase != "ai")
        query.execute()
    except Exception as e:
        print(f"[MEMORY WARN] No se pudo guardar memoria estructurada: {e}")


def has_successful_file_delivery(phone_number: str, file_id: str) -> bool:
    """Check the durable success marker instead of a limited prompt window."""
    try:
        result = supabase.table("message_logs").select("id").eq(
            "phone_number", phone_number
        ).eq("role", "system").ilike("content", f"Archivos enviados:%{file_id}%").limit(1).execute()
        return bool(result.data)
    except Exception as e:
        print(f"[FILE DELIVERY WARN] No se pudo consultar entrega previa: {e}")
        return False


def register_follow_up(phone_number: str) -> str:
    """Replace any pending follow-up and return its one-time token."""
    token = uuid.uuid4().hex
    supabase.table("conversation_states").update({"follow_up_token": token}).eq("phone_number", phone_number).execute()
    return token


def invalidate_follow_up(phone_number: str):
    """Cancel a pending follow-up when the customer writes again."""
    try:
        supabase.table("conversation_states").update({"follow_up_token": None}).eq("phone_number", phone_number).execute()
    except Exception as e:
        print(f"[FOLLOW UP WARN] No se pudo cancelar el follow up de {phone_number}: {e}")


def claim_follow_up(phone_number: str, token: str) -> bool:
    """Atomically consume a still-current follow-up token."""
    try:
        result = supabase.table("conversation_states").update({"follow_up_token": None}).eq(
            "phone_number", phone_number
        ).eq("follow_up_token", token).eq("is_paused", False).execute()
        return bool(result.data)
    except Exception as e:
        print(f"[FOLLOW UP WARN] No se pudo validar el follow up de {phone_number}: {e}")
        return False


def get_message_logs(phone_number: str, limit: int = 6, *, reply_context=False):
    """Recupera los últimos N mensajes para darle contexto a Gemini."""
    try:
        bounded_limit = max(1, min(int(limit), 50))
        query = supabase.table("message_logs").select("role,content,created_at,id,metadata").eq("phone_number", phone_number)
        if reply_context:
            query = query.or_("metadata->>source.is.null,metadata->>source.neq.crm_delivery")
        res = query.order("created_at", desc=True).order("id", desc=True).limit(bounded_limit).execute()
        rows = list(reversed(res.data)) if res.data else []
        # A CRM reset keeps source/audit rows intact but starts new bot context.
        reset = max((i for i, row in enumerate(rows)
                     if isinstance(row.get("metadata"), dict)
                     and row["metadata"].get("source") == "crm_reset"), default=-1)
        return rows[reset + 1:]
    except Exception as e:
        print(f"Error obteniendo logs de mensajes: {e}")
        return []


def resume_bot_state(conv_id: int):
    """Cuando el asesor cierra el ticket, reiniciamos el bot y conservamos su memoria."""
    try:
        phone = get_phone_by_chatwoot_id(conv_id)
        if not phone:
            return None
        print(f"[DEBUG DB] Ticket resuelto para {phone}. Conservando historial de mensajes.")
        result = supabase.table("conversation_states").update({
            "current_state": "GREETING",
            "is_paused": False,
            "chatwoot_conversation_id": None,
            "handoff_reason": None,
            "follow_up_suppressed": True,
            "follow_up_suppression_reason": "conversation_closed",
        }).eq("phone_number", phone).eq("chatwoot_conversation_id", conv_id).execute()
        return phone if result.data else None
    except Exception as e:
        print(f"Error al actualizar estado en resume_bot_state: {e}")
        return None


def reset_client_history(phone: str):
    """Borra el historial de mensajes y resetea el estado del cliente para pruebas."""
    try:
        rows = supabase.table("conversation_states").select("*").eq("phone_number", phone).limit(1).execute().data
        if rows and rows[0].get("crm_control_phase") in {"waiting", "pausing", "human"}:
            return False
        supabase.table("message_logs").delete().eq("phone_number", phone).execute()
        supabase.table("conversation_states").update({
            "current_state": "GREETING",
            "is_paused": False,
            "handoff_reason": None,
            "chatwoot_conversation_id": None,
            "follow_up_not_before": None,
        }).eq("phone_number", phone).execute()
        return True
    except Exception as e:
        print(f"[DB ERROR] Falló el reset de historial para {phone}: {e}")
        return False
