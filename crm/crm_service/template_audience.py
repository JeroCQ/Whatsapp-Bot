"""Build a Meta audience from one business's contacts and current consent."""

import re
from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import DateTime, String, cast, literal, select, union_all
from sqlalchemy.orm import Session

from crm_service.models import PromotionPermission, SourceConversation


TemplateAudience = Literal["granted", "unknown", "both"]
_PHONE = re.compile(
    r"573[0-9]{9}|5760[1245678][0-9]{7}|1[2-9][0-9]{2}[2-9][0-9]{6}|34[6789][0-9]{8}"
    r"|56[2-9][0-9]{8}|58[24][0-9]{9}|5939[0-9]{8}"
)
_NO_CONSENT = {"denied", "revoked"}
_EARLIEST = datetime.min.replace(tzinfo=timezone.utc)


def template_audience_phones(session: Session, business_id: str, sender_id: str,
                             audience: TemplateAudience) -> list[str]:
    """Read one snapshot and resolve equivalent international numbers before filtering."""
    contacts = select(
        SourceConversation.phone_number, cast(literal(None), String), cast(literal(None), DateTime(timezone=True)),
    ).where(SourceConversation.business_id == business_id)
    permissions = select(
        PromotionPermission.phone_number, PromotionPermission.status, PromotionPermission.event_at,
    ).where(PromotionPermission.business_id == business_id, PromotionPermission.sender_id == sender_id)
    phones: set[str] = set()
    latest: dict[str, tuple[datetime, bool]] = {}
    for raw, status, event_at in session.execute(union_all(contacts, permissions)):
        # Same international format as the previous Meta exports.
        compact = re.sub(r"[\s().-]", "", raw)
        digits = compact.removeprefix("+") if compact.startswith("+") else compact.removeprefix("00")
        if not _PHONE.fullmatch(digits):
            continue
        phone = "+" + digits
        phones.add(phone)
        if status == "granted" or status in _NO_CONSENT:
            candidate = (event_at or _EARLIEST, status in _NO_CONSENT)
            if phone not in latest or candidate > latest[phone]:
                latest[phone] = candidate

    if audience == "granted":
        return sorted(phone for phone, (_, declined) in latest.items() if not declined)
    if audience == "unknown":
        return sorted(phones - latest.keys())
    return sorted(phone for phone in phones if phone not in latest or not latest[phone][1])
