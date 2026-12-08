"""Deterministic commercial intent and follow-up policy shared by every brand."""

import re
import unicodedata
from dataclasses import dataclass


def _normal(text: str) -> str:
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()


_STORE_QUESTION = re.compile(
    r"(?:(?:hola|buenas)\s*,?\s*)?(?:(?:me\s+)?(?:puedes?\s+)?(?:dar|das?|dame|envia(?:me|s|r)?|manda(?:me|s|r)?|compart(?:e(?:me|s)?|ir))\s+)?"
    r"(?:(?:la\s+)?(?:direccion|ubicacion)(?:\s+(?:de (?:tanaka|la bodega|la sede)|del punto de venta))?|"
    r"donde\s+(?:(?:estan|esta)(?:\s+ubicad[oa]s?)?|quedan?|los encuentro|puedo recoger(?: el pedido)?))(?:\s+por favor)?"
)


def asks_storefront(text: str) -> bool:
    return bool(_STORE_QUESTION.fullmatch(_normal(text).strip(" .¿?¡!,")))


TANAKA_PRODUCTS_OFFER = "¿Te gustaría ver nuestros productos?"
TANAKA_PORTFOLIO_REMINDER = "¿Te gustaría que te comparta el portafolio en fotos?"
TANAKA_PORTFOLIO_NEXT_STEP = "¿Te gustaría que te ayude a armar tu pedido saludable?"
TANAKA_PORTFOLIO_TODAY = "¿Te gustaría que te ayude a armar tu pedido saludable y revisamos si hay entrega para hoy?"


def tanaka_cali_question(text: str) -> bool:
    return bool(re.fullmatch(
        r"(?:(?:hola+|buenas(?: tardes)?|buenos dias)[\s,!]+)?(?:(?:ustedes|tanaka)\s+)?"
        r"(?:estan|esta|queda[n]?|se encuentran)(?: ubicad[oa]s?)? en (?:santiago de )?cali",
        _normal(text).strip(" .¿?¡!,"),
    ))


def tanaka_generic_intro(text: str) -> bool:
    """An unqualified greeting or ad opener does not request an attachment."""
    return bool(re.fullmatch(
        r"(?:(?:hola+|buenas(?: tardes| noches)?|buenos dias)[\s,!]+)?"
        r"(?:(?:quiero|quisiera|me gustaria (?:recibir|tener)|deseo)\s+)?(?:mas\s+)?(?:informacion|info)"
        r"(?:\s+por favor)?|hola+|buenas(?: tardes| noches)?|buenos dias",
        _normal(text).strip(" .¿?¡!,"),
    ))


def tanaka_portfolio_answer(text: str, history: list[dict]) -> bool | None:
    """Interpret a short answer only when it addresses the last portfolio offer."""
    answer = _normal(text).strip(" .¿?¡!,")
    last_inbound = history[-1] if history else {}
    if last_inbound.get("role") == "user" and answer == _normal(last_inbound.get("content")).strip(" .¿?¡!,"):
        history = history[:-1]
    previous = next((row for row in reversed(history) if row.get("role") in {"user", "model", "asesor"}), {})
    if previous.get("role") != "model" or not (previous.get("content") or "").strip().endswith(
        (TANAKA_PRODUCTS_OFFER, TANAKA_PORTFOLIO_REMINDER),
    ) or (previous.get("metadata") or {}).get("delivery_status") in {"failed", "unknown", "cancelled"}:
        return None
    if re.fullmatch(r"(?:ahora )?no(?:[,\s]+(?:gracias|por ahora|por el momento))?", answer):
        return False
    if answer not in {"", "gracias"} and re.fullmatch(
        r"(?:(?:si+(?: quiero| me interesa)?|claro(?: que si)?|dale|de una|por favor|listo|bueno)(?:[\s,]+|$))?"
        r"(?:(?:envia|manda|muestra|comparte|pasa)me(?:l[oa]s?)?(?:[\s,]+|$))?"
        r"(?:(?:porfa(?:vor)?|por favor)(?:[\s,]+|$))?(?:gracias)?", answer,
    ):
        return True
    return None


def requests_tanaka_product_photos(text: str) -> bool:
    return bool(re.fullmatch(
        r"(?:(?:hola+|buenas|si+|claro)[\s,!]+)?"
        r"(?:(?:me |puedes |me puedes )?(?:envia\w*|manda\w*|muestra\w*|comparte\w*|pasa\w*|regala\w*)|"
        r"(?:quiero|quisiera) ver)\s+(?:(?:las?|los|el)\s+)?"
        r"(?:fotos(?: del (?:catalogo|portafolio))?|(?:lista de )?(?:productos|precios)|catalogo|portafolio)(?:\s+por favor)?",
        _normal(text).strip(" .¿?¡!,"),
    ))


def ad_topic(referral) -> str:
    """Use only a known topic from the signed Meta referral, never copy ad text into a prompt."""
    if not isinstance(referral, dict) or referral.get("source_type") != "ad":
        return ""
    source_id = referral.get("source_id")
    if not isinstance(source_id, str) or not source_id.isascii() or not source_id.isdigit() or len(source_id) > 32:
        return ""
    copy = " ".join(str(referral.get(key) or "")[:400] for key in ("headline", "body"))
    return "postres_keto" if re.search(r"\b(?:postres? keto|tanaketo)\b", _normal(copy)) else "general"


_QUICK_PRICE = re.compile(
    r"(?:(?:hola|buenas)\s*,?\s*)?(?:me (?:das|envias|dices) (?:el )?)?"
    r"(?:precios?(?:\s+(?:de|del|de la|de los))?|cuanto (?:cuesta|cuestan|vale|valen))\s+"
    r"(?:el |la |los |las )?(brownie(?: keto)?|galleta(?: keto| con proteina)?|fitbonos?|pan de yuca(?: fit)?|almojabanas?)"
    r"(?:\s+(?:de |x\s*)?(\d{1,3})(?:\s*(?:g(?:r|ramos?)?|unidades?))?)?(?:\s+por favor)?"
)


def tanaka_retail_reply(text: str, approved_instruction: str, referral_topic: str) -> str:
    """Answer bounded queries from the active retail price table, without duplicating prices."""
    normalized = _normal(text).strip(" .¿?¡!,")
    price = _QUICK_PRICE.fullmatch(normalized)
    ad_intro = bool(re.fullmatch(
        r"(?:(?:hola|buenas)[\s,!]+)?(?:(?:quiero|quisiera|me gustaria recibir)\s+)?"
        r"(?:(?:mas\s+)?(?:informacion|info)(?:\s+(?:de|sobre)\s+(?:los\s+)?postres keto(?: de tanaka)?)?|"
        r"me interesan los postres keto(?: de tanaka)?)", normalized
    ))
    keto = ad_intro and (referral_topic == "postres_keto" or "postres keto" in normalized)
    if ad_intro and referral_topic == "general" and not keto:
        return "¡Hola! Soy Alexandra, asesora de Tanaka 😊 ¿Qué producto te interesa conocer?"
    if not price and not keto:
        return ""
    rows = []
    product = price[1].split()[0].rstrip("s") if price else ""
    requested_size = price[2] if price else None
    if product == "brownie" and requested_size == "80":
        requested_size = "120"
    for line in approved_instruction.splitlines():
        fields = [f.strip() for f in line.strip().strip("|").split("|")]
        if not line.startswith("|") or len(fields) != 4 or not re.fullmatch(r"\$\d{1,3}(?:\.\d{3})+", fields[2]):
            continue
        name = _normal(fields[1])
        if re.search(r"granel|para negocios|alfajor", name):
            continue
        if keto:
            selected = name.startswith("galleta keto") or re.search(r"^brownie keto.*\b120gr\b", name)
        elif product == "brownie":
            selected = name.startswith("brownie keto") and re.search(r"\b120\s*(?:g|gr|gramos?)\b", name)
        elif product == "pan":
            selected = name.startswith("pan de yuca fit")
        else:
            selected = name.startswith(product)
        if selected and (not requested_size or re.search(rf"(?<!\d){requested_size}\s*(?:und|gr|g)\b", name)):
            label = "Brownie keto de 120 g" if name.startswith("brownie keto") else fields[1]
            rows.append(f"{label} · {fields[2]}")
    if not rows or len(rows) > 3:
        return ""
    greeting = "¡Hola! Soy Alexandra, asesora de Tanaka 😊\n" if keto else ""
    question = "¿Te gustaría pedirlo?" if len(rows) == 1 else "¿Cuál te gustaría pedir?"
    return greeting + "\n".join(rows) + "\n" + question


def human_handoff_reason(text: str, keywords: tuple[str, ...]) -> str | None:
    """Match only explicitly configured whole words in the current inbound text."""
    normalized = _normal(text)
    for keyword in keywords:
        word = _normal(keyword).strip()
        if word and re.search(rf"(?<!\w){re.escape(word)}(?!\w)", normalized):
            return f"HUMAN_REQUEST: palabra clave {keyword}"
    return None


_B2B_PATTERNS = (
    (r"\bmaquil(?:a|ar|an|amos|ado|adora)?\b", "maquila"),
    (r"\b(?:fabricacion|produccion)\s+para\s+terceros\b", "fabricación para terceros"),
    (r"\bmarca\s+blanca\b|\bprivate\s+label\b", "marca blanca/private label"),
    (r"\bdistribu(?:idor(?:a|es)?|cion|ir)\b", "distribución"),
    (r"\bmayorista(?:s)?\b|\bal\s+por\s+mayor\b", "venta al por mayor"),
    (r"\brevendedor(?:a|es)?\b", "reventa"),
    (r"\bcompra\s+empresarial\b", "compra empresarial"),
    (r"\bgrandes\s+cantidades?\s+para\s+(?:mi\s+)?negocio\b", "grandes cantidades para negocio"),
)


def b2b_reason(text: str, *, standard_wholesale_self_service: bool = False) -> str | None:
    """Return a specific, stable reason for high-value commercial opportunities."""
    normalized = _normal(text)
    for pattern, label in _B2B_PATTERNS:
        if re.search(pattern, normalized):
            if standard_wholesale_self_service and label in {"venta al por mayor", "distribución", "reventa", "grandes cantidades para negocio"}:
                continue
            return f"B2B_HIGH_VALUE: interés en {label}"
    return None


def b2b_actions(text: str, available_file_ids, *, standard_wholesale_self_service: bool = False) -> tuple[str | None, list[str]]:
    """Return the single structured handoff reason and existing distributor asset."""
    reason = b2b_reason(text, standard_wholesale_self_service=standard_wholesale_self_service)
    files = ["catalogo_distibuidores"] if reason and "catalogo_distibuidores" in available_file_ids else []
    return reason, files


@dataclass(frozen=True)
class FollowUpPlan:
    stage: str
    delays_minutes: tuple[int, ...]
    messages: tuple[str, ...]
    contextual_close_attempt: int = 0
    payment_quote_id: str | None = None


DEFAULT_CATALOG_FOLLOW_UP_MESSAGE = (
    "¿Pudiste revisar las opciones que te compartí? "
    "Cuéntame cuál te interesa y te ayudo a continuar 😊"
)
_LEGACY_CATALOG_FOLLOW_UP_MESSAGE = (
    "¿Viste alguna opción que te gustara? Dime si prefieres panadería o postres "
    "y te recomiendo dos opciones con precio 😊"
)
_TANAKA_DISCOVERY_FOLLOW_UP = "¿Se te antoja algo dulce listo para comer o prefieres algo para el desayuno? 😊"
_TANAKA_AREPA_FOLLOW_UP = "Para acompañar los FitBonos, ¿te provoca más una arepa de yuca o de plátano maduro? 😊"
_TANAKA_PAYMENT_PENDING = re.compile(
    r"\b(?:tu total es|total (?:del pedido|a pagar|de tu compra)|total\s*:\s*\$|"
    r"como (?:deseas|quieres|prefieres) pagar|"
    r"(?:envia\w*|comparte\w*|manda\w*|adjunta\w*|falta|pendiente de)\s+(?:(?:el|tu|de)\s+)?"
    r"(?:comprobante|pago|transferencia))\b"
)
_TANAKA_CHECKOUT_DETAIL = re.compile(
    r"\b(?:en que (?:barrio|ciudad)|cual es (?:tu|la) (?:direccion|barrio)|"
    r"(?:confirma\w*|comparte\w*|envia\w*|falta)\s+"
    r"(?:(?:tu|el|la|los datos de)\s+)?(?:barrio|direccion|documento|cedula|correo|telefono|"
    r"nombre completo|datos de (?:entrega|facturacion))|"
    r"(?:prefieres|eliges)\s+(?:domicilio|recogida)|domicilio o recogida)\b"
)
TANAKA_CONTEXTUAL_CLOSE_MINUTES = 235
TANAKA_COMMERCIAL_WINDOW_MINUTES = 240
TANAKA_REMINDER_MINUTES = 120
COMMERCIAL_FOLLOW_UP_STAGES = frozenset({"FIRST_RESPONSE", "CATALOG_SENT", "INCOMPLETE_INTENT", "PAYMENT_PENDING"})
_STANDARD_REMINDER_OFFSETS = (TANAKA_REMINDER_MINUTES, TANAKA_CONTEXTUAL_CLOSE_MINUTES)
_FOLLOW_UP_PAYMENT_COPY = re.compile(r"[$€]|\b(?:pago|pagar|abono|cobro|transferir|transferencia|comprobante|total|llave|nequi|bancolombia)\b")
_STANDARD_CLOSE = "Si quieres retomar tu consulta, escríbenos y seguimos desde donde quedamos 😊"


def tanaka_contextual_close_only(stage="CATALOG_SENT") -> FollowUpPlan:
    return FollowUpPlan(stage, (TANAKA_CONTEXTUAL_CLOSE_MINUTES,), ("",), contextual_close_attempt=1)


def normalize_follow_up_message(message: str) -> str:
    """Replace the obsolete shared template, including text in existing RQ jobs."""
    if message.strip() == _LEGACY_CATALOG_FOLLOW_UP_MESSAGE:
        return DEFAULT_CATALOG_FOLLOW_UP_MESSAGE
    return message


def follow_up_delivery_text(message: str, *, business_id: str, stage: str, attempt: int) -> str:
    """Bound commercial follow-ups, including jobs queued on an older release."""
    message = normalize_follow_up_message(message)
    if stage in COMMERCIAL_FOLLOW_UP_STAGES and attempt > 2:
        return ""
    if business_id != "tanaka" or not message.strip() or attempt == 1:
        return message
    if stage in {"INCOMPLETE_INTENT", "PAYMENT_PENDING"}:
        return _STANDARD_CLOSE
    if stage in {"FIRST_RESPONSE", "CATALOG_SENT"}:
        if attempt == 2:
            return _TANAKA_AREPA_FOLLOW_UP if message == _TANAKA_AREPA_FOLLOW_UP else _TANAKA_DISCOVERY_FOLLOW_UP
        return ""
    return message


def human_control_active(state):
    if not state:
        return False
    # The bot's control RPC binds CRM conversations to their business. An old
    # Chatwoot ticket can survive a migration/CRM close; it is history, not a
    # current pause. Fresh legacy deployments have the same phase column with a
    # default of 'ai', so that column alone must never bypass Chatwoot control.
    crm_bound = bool(state.get("crm_control_business_id")) and state.get(
        "crm_control_phase"
    ) in {"ai", "waiting", "pausing", "human"}
    return bool(
        state.get("is_paused")
        or state.get("current_state") == "HUMAN_HANDOFF"
        or (crm_bound and state.get("crm_control_phase") != "ai")
        or (not crm_bound and state.get("chatwoot_conversation_id"))
    )


def customer_closes_without_pending_request(customer_message, state=None):
    """Only a standalone closing acknowledgement can end an idle conversation."""
    state = state or {}
    if human_control_active(state):
        return False
    pending = state.get("current_state") in {"PRODUCT_SELECTION", "FORMAT_SELECTION", "QUANTITY_SELECTION", "PAYMENT_PENDING", "PICKUP_INSTRUCTIONS"} or bool(state.get("pending_order"))
    summary = _normal(str(state.get("order_summary") or ""))
    pending = pending or bool(summary and "sin productos confirmados" not in summary)
    text = _normal(customer_message).strip(" ¡!¿?.,")
    acknowledgement = re.fullmatch(
        r"(?:(?:ok|listo|perfecto)[,\s]+)?(?:muchas\s+)?gracias"
        r"(?:\s+por\s+(?:(?:la|tu|su)\s+)?(?:informacion|ayuda|atencion|todo))?"
        r"|hasta luego|chao|adios", text)
    return bool(acknowledgement and not pending)


def follow_up_suppression_reason(customer_message="", *, state=None, handoff_requested=False, model_message=None):
    state = state or {}
    if handoff_requested or human_control_active(state):
        return "human_control"
    if state.get("follow_up_suppressed"):
        return state.get("follow_up_suppression_reason") or "contact_suppressed"
    text = _normal(customer_message).strip(" ¡!¿?.,")
    if is_terminal_customer_message(customer_message):
        return "terminal_customer_signal"
    if re.search(r"\b(?:yo\s+)?(?:te|les|le)\s+(?:aviso|escribo|confirmo)\b|\bno\s+insistas?\b", text):
        return "customer_will_initiate"
    if model_message is not None and not str(model_message).strip():
        return "explicit_empty_follow_up"
    if customer_closes_without_pending_request(customer_message, state):
        return "conversation_closed"
    return None


def follow_up_preference_patch(text, state):
    """Keep explicit contact decisions across acknowledgements and worker restarts."""
    normalized = _normal(text)
    if re.search(r"\bno[,\s]+gracias\b|\bno\s+me\s+interesa\b", normalized):
        return {"follow_up_suppressed": True, "follow_up_suppression_reason": "customer_rejected"}
    if normalized.strip(" ¡!¿?.,") in {"hasta luego", "chao", "adios"}:
        return {"follow_up_suppressed": True, "follow_up_suppression_reason": "conversation_closed"}
    if re.search(r"\b(?:no\s+(?:me\s+)?(?:escriban|contacten)|deja\s+de\s+(?:escribir|contactar)|no\s+insistas?)\b", normalized):
        return {"follow_up_suppressed": True, "follow_up_suppression_reason": "no_contact_requested"}
    if re.search(r"\b(?:yo\s+)?(?:te|les|le)\s+(?:aviso|escribo|confirmo)\b", normalized):
        return {"follow_up_suppressed": True, "follow_up_suppression_reason": "customer_will_initiate"}
    if state.get("follow_up_suppressed"):
        consent = re.search(r"\b(?:puedes|pueden)\s+(?:escribirme|contactarme|avisarme)|\b(?:avisame|recuerdame|retomemos)\b", normalized)
        active_purchase = re.search(r"\b(?:quiero|necesito|comprar|pido|cotiza(?:me)?|tienes|tienen|precio|catalogo)\b", normalized)
        if consent or (state.get("follow_up_suppression_reason") != "no_contact_requested" and active_purchase):
            return {"follow_up_suppressed": False, "follow_up_suppression_reason": None}
    return {}


def requests_photo_portfolio(text: str) -> bool:
    """Match a request for the whole portfolio, without picking up product questions."""
    normalized = _normal(text).strip(" .¿?¡!,")
    return bool(re.fullmatch(
        r"(?:(?:hola|buenas)[\s,!]+)?(?:(?:me|nos)\s+)?"
        r"(?:(?:puedes|podrias|pueden|podrian|por favor)\s+(?:(?:me|nos)\s+)?)?"
        r"(?:(?:envia(?:rme|rnos|me|nos|r|s)?|manda(?:rme|rnos|me|nos|r|s)?|"
        r"comparte(?:me|nos|s)?|compartir(?:me|nos)?|pasa(?:rme|rnos|me|nos|r|s)?|"
        r"quiero|necesito|ver|tienes|tienen|dame)\s+)*"
        r"(?:(?:el|un|tu|su)\s+)?(?:catalogo|portafolio)(?:\s+(?:general|completo))?"
        r"(?:\s+en\s+fotos)?(?:\s+por\s+favor)?",
        normalized,
    ))


def requests_full_catalog_pdf(text: str) -> bool:
    """Keep the complete catalog available on an unmistakable retail request."""
    normalized = _normal(text).strip(" .¿?¡!,")
    if requests_photo_portfolio(text) and re.search(r"\bcompleto\b", normalized) and "en fotos" not in normalized:
        return True
    return bool(re.fullmatch(
        r"(?:(?:hola|buenas)[\s,!]+)?(?:(?:me|nos)\s+)?"
        r"(?:(?:puedes|podrias|pueden|podrian)\s+(?:(?:me|nos)\s+)?)?"
        r"(?:(?:quiero(?: ver)?|necesito|dame|envia\w*|manda\w*|pas[ae]\w*|compart\w*)\s+)?"
        r"(?:(?:el\s+)?(?:catalogo|portafolio)(?:\s+completo)?\s+(?:en\s+)?pdf|"
        r"(?:el\s+)?pdf(?:\s+(?:del catalogo|completo))?|"
        r"mas\s+(?:opciones|productos)(?:\s+(?:tienen|venden|ofrecen))?|"
        r"que\s+mas\s+(?:tienen|venden|ofrecen)|"
        r"muestr(?:a|e)(?:me|nos)\s+mas)(?:\s+por favor)?",
        normalized,
    ))


def requests_general_products(text: str) -> bool:
    normalized = _normal(text).strip(" .¿?¡!,")
    return bool(re.fullmatch(
        r"(?:(?:hola|buenas)[\s,!]+)?(?:que\s+(?:(?:productos|opciones)\s+)?(?:tienen|tienes|venden|vendes|ofrecen|ofreces|manejan|manejas)|"
        r"(?:(?:me|nos)\s+)?(?:pueden\s+)?(?:envia\w*\s+|manda\w*\s+|ver\s+)?"
        r"(?:la\s+)?lista\s+de\s+(?:productos|precios))(?:\s+por favor)?",
        normalized,
    ))


def catalog_may_suppress_handoff(text, *, deterministic_handoff_reason=None, model_reason=""):
    """Only a simple catalog request can replace an unnecessary model handoff."""
    if deterministic_handoff_reason or b2b_reason(text):
        return False
    if model_reason and model_reason != "Transferencia por IA" and not re.search(r"catalogo|archivo|lista de precios", _normal(model_reason)):
        return False
    normalized = _normal(text)
    if re.search(r"\b(asesor|humano|reclamo|comprobante|pague|bloques?|libras?|kilos?|personaliz|validar)\b", normalized):
        return False
    return bool(re.fullmatch(r"[\s¿?¡!.,]*(?:(?:hola|buenas)[\s,]*)?(?:(?:me|nos)\s+)?(?:(?:envia(?:me)?|manda(?:me)?|comparte(?:me)?|quiero|necesito|ver|tienes|tienen|dame|por favor)\s+)*(?:el\s+|un\s+|tu\s+|su\s+)?(?:catalogo|catalogos|lista de precios)(?:\s+(?:por favor|otra vez|de nuevo|actualizado))?[\s¿?¡!.,]*", normalized))


def unregistered_presentation_reason(text, approved_instruction):
    """Unknown packaged formats need validation; quantity alone is not B2B."""
    normalized = _normal(text)
    requested = re.search(r"\b(bloques?|bultos?|presentacion(?:es)?)\s+(?:de\s+)?(\d+(?:[.,]\d+)?|cinco)\s*(libras?|lb|kilos?|kg)\b", normalized)
    if not requested:
        return None
    number = "5" if requested[2] == "cinco" else requested[2].replace(",", ".")
    unit = r"(?:libras?|lb)" if requested[3].startswith(("libra", "lb")) else r"(?:kilos?|kg)"
    registered = any(re.search(rf"\b{re.escape(number)}\s*{unit}\b", _normal(line)) for line in approved_instruction.splitlines() if "$" in line and re.search(r"bloque|bulto|presentacion", _normal(line)))
    if not registered:
        return "INFORMATION_VALIDATION: presentación solicitada no registrada; confirmar con el equipo sin afirmar falta de disponibilidad"
    return None


def follow_up_plan(response: str, requested_files: list[str], model_message: str | None = None, *, customer_message="", state=None, handoff_requested=False, not_before=None, business_id="", payment_quote_id=None) -> FollowUpPlan | None:
    """Choose a stage while keeping business-authored text or neutral defaults."""
    if follow_up_suppression_reason(customer_message, state=state, handoff_requested=handoff_requested, model_message=model_message):
        return None
    model_message = normalize_follow_up_message((model_message or "").strip())
    if _FOLLOW_UP_PAYMENT_COPY.search(_normal(model_message)):
        model_message = ""
    text = _normal(f"{response} {model_message}")
    if not_before is not None:
        message = model_message or "Hola 😊 Retomamos en la fecha que acordamos. ¿Te ayudo a continuar con tu pedido?"
        return FollowUpPlan("DEFERRED_DELIVERY", (-1,), (message,))
    if payment_quote_id:
        return FollowUpPlan(
            "PAYMENT_PENDING", _STANDARD_REMINDER_OFFSETS,
            ("¿Necesitas ayuda con las instrucciones de pago que te compartimos? 😊", _STANDARD_CLOSE),
            payment_quote_id=payment_quote_id,
        )
    if _TANAKA_CHECKOUT_DETAIL.search(text) or _TANAKA_PAYMENT_PENDING.search(text):
        message = model_message or "¿Te ayudo a completar el dato que falta para tu pedido? 😊"
        return FollowUpPlan("INCOMPLETE_INTENT", _STANDARD_REMINDER_OFFSETS, (message, _STANDARD_CLOSE))
    if business_id == "tanaka":
        interest = _normal(customer_message)
        reminder = ("¿Algún producto del portafolio te llamó la atención? 😊" if requested_files else _TANAKA_DISCOVERY_FOLLOW_UP)
        if response.strip().endswith(TANAKA_PRODUCTS_OFFER):
            reminder = TANAKA_PORTFOLIO_REMINDER
        elif re.search(r"\barepas?\b", interest) and re.search(r"\b(?:fitbonos?|pandebonos?)\b", interest):
            reminder = _TANAKA_AREPA_FOLLOW_UP
        return FollowUpPlan(
            "CATALOG_SENT" if requested_files else "FIRST_RESPONSE",
            _STANDARD_REMINDER_OFFSETS,
            (model_message or reminder, ""),
            contextual_close_attempt=2,
        )
    if requested_files:
        message = model_message or DEFAULT_CATALOG_FOLLOW_UP_MESSAGE
        return FollowUpPlan("CATALOG_SENT", _STANDARD_REMINDER_OFFSETS, (message, _STANDARD_CLOSE))
    if model_message or re.search(r"\b(barrio|ciudad|domicilio|recog(?:er|ida)|cantidad|producto|combo)\b", text):
        message = model_message or "Te dejo adelantado lo que elegiste 😊 Solo me falta el siguiente dato para confirmar el total. ¿Me lo compartes?"
        return FollowUpPlan("INCOMPLETE_INTENT", _STANDARD_REMINDER_OFFSETS, (message, _STANDARD_CLOSE))
    message = model_message or "Hola 😊 ¿Quieres que te ayude a elegir la opción que mejor se ajuste a lo que buscas?"
    return FollowUpPlan("FIRST_RESPONSE", _STANDARD_REMINDER_OFFSETS, (message, _STANDARD_CLOSE))


def is_terminal_customer_message(text: str) -> bool:
    """Recognize explicit opt-out/rejection and sale-completion signals."""
    return bool(re.search(
        r"\b(no[,\s]+gracias|no\s+me\s+interesa|no\s+(?:me\s+)?(?:escriban|contacten)|"
        r"deja\s+de\s+(?:escribir|contactar)|(?:ya\s+)?pague|pago\s+realizado|"
        r"(?:envio|adjunto|mando|comparto).{0,20}comprobante|hice\s+la\s+transferencia|pedido\s+confirmado|"
        r"compra\s+confirmada|venta\s+cerrada)\b",
        _normal(text),
    ))
