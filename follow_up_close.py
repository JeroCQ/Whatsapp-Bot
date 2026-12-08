"""Choose the final Tanaka follow-up from current evidence and approved prices."""

from datetime import timedelta
from pathlib import Path
import re

from black_week import CAMPAIGN_SOURCE, END, START, VERSION, message_id
from commercial_intents import _normal, b2b_reason, follow_up_suppression_reason
from config import config
from customer_insights import recorded_order_count, tanaka_confirmed_purchase_count
from database import promotion_permission_status, promotion_question_available, supabase
from follow_up_policy import parse_timestamp
from payment_reviews import SEPARATE_ORDER, payment_review_context
from promotion_permission import QUESTION

THANKS = "Gracias por tu pedido y por elegir Tanaka. 💗"
_CATALOG = Path(__file__).parent / "src" / "clients" / "tanaka" / "system_instruction.txt"
_ACCEPTED = {"accepted", "delivered", "read"}
_INTEREST = re.compile(
    r"\b(?:catalogo|portafolio|precios?|opciones|promos?|promociones?|descuentos?|black week|"
    r"brownies?|galletas?|keto|postres?|tortas?|red velvet|amapola|dulces?|vegan[oa]s?|"
    r"mermeladas?|yogures?|yogurts?|almojabana[s]?|fitbono[s]?|pandebono[s]?|"
    r"pan de yuca|arepas?|empanadas?|desayunos?|congelados?)\b"
)
_CARE = re.compile(
    r"\b(?:reclamo|queja|reembolso|devolucion|acidez|alergia[s]?|alergico[s]?|"
    r"diabetes|diabetico[s]?|glucosa|celiac[oa]s?|medicamento[s]?|embaraz[oa]|"
    r"no (?:llego|recibi)|producto (?:danado|vencido)|pedido (?:cancelado|anulado))\b"
)
_FATIGUE = re.compile(r"\b(?:muchos mensajes|ya me (?:dijeron|escribieron)|ya te (?:dije|respondi)|me repites)\b")
_PAYMENT_SIGNAL = re.compile(
    r"\b(?:pague|pago realizado|comprobante|hice la transferencia|pedido confirmado|compra confirmada|venta cerrada)\b"
)
_NO_CONTACT = re.compile(
    r"\b(?:no gracias|no me interesa|baja promociones|no quiero recibir (?:mas )?promociones|"
    r"no (?:me )?(?:escriban|contacten|escribas|contactes)|deja de (?:escribir|contactar)(?:me)?)\b"
)
_PRIOR_THANKS = re.compile(r"\bgracias por (?:tu|su|el) (?:pedido|compra)\b")
_HOURS = timedelta(hours=4)
_CLOSE_ACTIONS = {"thanks", "promotion_question", "post_purchase_suggestion", "black_week", "evergreen"}
_AFFIRMED_ORDER = re.compile(
    r"(?:^|[.!\n])\s*(?:(?:listo|perfecto|gracias|si)[,! ]+)?"
    r"(?:ya\s+)?(?:(?:verifique|valide|validamos|verificamos|confirmamos|recibimos|"
    r"hemos (?:confirmado|verificado|validado))\s+(?:tu|el)\s+(?:pago|abono)|"
    r"(?:tu |el )?(?:pago|abono|pedido)\s+(?:(?:esta|quedo|fue|ha quedado|se ha)\s+)?"
    r"(?:validado|verificado|confirmado|recibido|pagado|entregado))\b"
)
_UNRESOLVED = re.compile(
    r"\b(?:pendiente de|esperando (?:el |tu )?(?:pago|comprobante)|"
    r"transfiere|envia(?:me|nos)? (?:el |tu )?comprobante|total a pagar|"
    r"ya pague|hice la transferencia|adjunto el comprobante|pago realizado|"
    r"quiero hacer mi pedido|hazme el pedido|te confirmo el pedido)\b"
)
_BLACK_WEEK_MENTION = re.compile(r"\b(?:black week|black friday)\b|(?:15|20|25)\s*%\s+desde")


def _accepted_adviser(row):
    meta = row.get("metadata") or {}
    return (row.get("role") == "asesor" and meta.get("source") == "human"
            and meta.get("business_id") == "tanaka" and meta.get("delivery_status") in _ACCEPTED
            and message_id(meta.get("provider_message_id")))


def _context_text(rows):
    return "\n".join(map(lambda row: _normal(str(row.get("content") or "")), rows))


def _purchase_status(phone, rows):
    separate = next(filter(lambda row: row.get("role") == "user" and
                           SEPARATE_ORDER.search(str(row.get("content") or "")), reversed(rows)), None)
    started = parse_timestamp(separate.get("created_at")) if separate else None

    def current_order(row):
        at = parse_timestamp(row.get("created_at"))
        return at and (started is None or at >= started)

    current = list(filter(current_order, rows))
    review = payment_review_context(phone, current)
    if review:
        return review.get("status")
    if any(map(lambda row: bool(_accepted_adviser(row) and _AFFIRMED_ORDER.search(
            _normal(str(row.get("content") or "")))), current)):
        return "verified"
    if any(map(lambda row: bool((row.get("metadata") or {}).get("payment_review_required")), current)):
        return "pending"
    return None


def _repeat_with_checkout(phone, data, reference):
    if not (data.get("Nombre") and (data.get("Dirección") or data.get("Documento"))):
        return False
    try:
        cutoff = (reference - _HOURS).isoformat()
        confirmed = tanaka_confirmed_purchase_count(supabase, phone, cutoff)
        if confirmed is not None:
            return confirmed > 0
        rows = supabase.table("customers").select("id").eq("phone_number", phone).limit(1).execute().data
        return bool(rows and (recorded_order_count(supabase, rows[0], cutoff) or 0))
    except Exception:
        # Storage uncertainty should lead to a restrained purchase close.
        return True


def _approved_suggestion(interest, seen):
    if re.search(r"\b(?:vegan[oa]s?|mermeladas?|yogures?|yogurts?)\b", interest):
        choices = (
            (r"mermeladas? (?:de )?frutos rojos", r"Mermelada Frutos Rojos Sin Azúcar", "la mermelada de frutos rojos sin azúcar de 250 g"),
            (r"yogur(?:t|es|ts)?", r"Yogur Vegano Frutos Rojos Sin Azúcar Con Probióticos Tamaño Personal", "el yogur vegano de frutos rojos de 250 ml"),
        )
    elif re.search(r"\b(?:postres?|dulces?|keto|tortas?|brownies?|galletas?|amapola|red velvet)\b", interest):
        choices = (
            (r"brownies?", r"Brownie Keto sin azucar 120gr", "el brownie keto de 120 g"),
            (r"galletas?", r"Galleta Keto con Proteina limpia peso 80gr", "la galleta keto con proteína de 80 g"),
        )
    elif re.search(r"\b(?:desayunos?|congelados?|empanadas?|arepas?|almojabana[s]?|pandebono[s]?|fitbono[s]?|pan de yuca)\b", interest):
        choices = (
            (r"fitbonos?|pandebonos?", r"Fitbono: Pandebono Saludable Con Chia x 10und", "los FitBonos en paquete de 10"),
            (r"almojabanas?", r"Almojabana Saludable x 10 und", "las almojábanas en paquete de 10"),
        )
    else:
        return None
    approved = _CATALOG.read_text(encoding="utf-8")

    def describe(choice):
        aliases, catalog_name, label = choice
        if re.search(rf"\b(?:{aliases})\b", seen):
            return None
        match = re.search(rf"^\|[^|\n]+\|\s*{re.escape(catalog_name)}\s*\|\s*(\$[0-9]{{1,3}}(?:\.[0-9]{{3}})+)\s*\|", approved, re.M)
        return f"{label} por {match[1]} COP" if match else None

    return describe(choices[0]) or describe(choices[1])


def choose_tanaka_close(phone, state, logs, *, reference, now) -> tuple[str, str] | None:
    """Select a single message at dispatch time, after the normal contact guards."""
    reference = parse_timestamp(reference)
    now = parse_timestamp(now)
    if not reference or not now or config.BUSINESS_ID != "tanaka":
        return None
    thread_start = reference - _HOURS
    recent = list(filter(lambda row: (parse_timestamp(row.get("created_at")) or thread_start) >= thread_start, logs[-50:]))
    customers = list(filter(lambda row: row.get("role") == "user", recent))
    if not customers:
        return None
    latest = str(customers[-1].get("content") or "")
    latest_text = _normal(latest)
    data = state.get("customer_data") or {}
    suppressed = follow_up_suppression_reason(latest, state=state)
    reconsider_payment = suppressed == "terminal_customer_signal" and _PAYMENT_SIGNAL.search(latest_text)
    if ((suppressed and not reconsider_payment) or _NO_CONTACT.search(latest_text)
            or _CARE.search(latest_text) or b2b_reason(latest) or data.get("tipo_cliente") == "mayorista"):
        return None

    def prior_follow_up(row):
        meta = row.get("metadata") or {}
        return (row.get("role") == "model" and meta.get("source") == "follow_up"
                and meta.get("delivery_status") != "failed")

    prior = list(filter(prior_follow_up, recent))
    if any(map(lambda row: (row.get("metadata") or {}).get("follow_up_action") in _CLOSE_ACTIONS
               or row.get("content") == THANKS, prior)):
        return None
    purchase = _purchase_status(phone, recent)
    bought = purchase == "verified"
    if purchase in {"pending", "dismissed"} or (reconsider_payment and not bought):
        return None
    outbound = list(filter(lambda row: row.get("role") == "model" or _accepted_adviser(row), recent))
    if bought and _PRIOR_THANKS.search(_context_text(outbound)):
        return None
    order = ((data.get("_human_context") or {}).get("current_order") or {})
    open_checkout = (state.get("current_state") in {"PAYMENT_PENDING", "PICKUP_INSTRUCTIONS", "QUANTITY_SELECTION", "FORMAT_SELECTION"}
                     or state.get("pending_order") or order.get("status") in {"in_progress", "awaiting_payment", "needs_review"}
                     or _UNRESOLVED.search(latest_text) or _UNRESOLVED.search(_context_text(outbound[-1:])))
    if not bought and open_checkout:
        return None
    fatigue = len(prior) >= 3 or _FATIGUE.search(latest_text)
    if fatigue or (bought and _repeat_with_checkout(phone, data, reference)):
        return ("thanks", THANKS) if bought else None
    interested = next(filter(lambda row: _INTEREST.search(_normal(str(row.get("content") or ""))), reversed(customers)), None)
    if not interested:
        return ("thanks", THANKS) if bought else None
    interest = _normal(str(interested.get("content") or ""))
    if _CARE.search(interest) or b2b_reason(interest):
        return None
    consent = promotion_permission_status(phone)
    if consent == "unknown" and config.CRM_PROMOTION_CONSENT_ENABLED:
        try:
            if promotion_question_available(phone):
                return "promotion_question", QUESTION
        except Exception:
            pass
    if consent != "granted":
        return ("thanks", THANKS) if bought else None

    prior_campaign = any(map(lambda row: (row.get("metadata") or {}).get("source") == CAMPAIGN_SOURCE
                             and (row.get("metadata") or {}).get("campaign_version") == VERSION, logs[-50:]))
    if not bought and START <= now < END and not prior_campaign and not _BLACK_WEEK_MENTION.search(_context_text(outbound)):
        return "black_week", (
            "En Black Week puedes ahorrar desde el 15% en productos elegibles a partir de $70.000 COP, "
            "hasta el 5 de diciembre a las 6:00 p. m. de Colombia. "
            "El domicilio se cotiza aparte. No aplica en combos ni se acumula con otras promociones."
        )
    suggestion = _approved_suggestion(interest, _context_text(logs[-50:]))
    if bought:
        if suggestion:
            return "post_purchase_suggestion", f"{THANKS} Para otra ocasión, también tenemos {suggestion}."
        return "thanks", THANKS
    return ("evergreen", f"También tenemos {suggestion}. Si te interesa, te ayudo a elegir. 😊") if suggestion else None
