"""Tolerant search over the conversation inbox and its message history."""

import re
from unicodedata import normalize

from sqlalchemy import and_, func, literal_column, or_, select, tuple_

from crm_service.models import SourceConversation, SourceMessage


def normalized_search_value(column):
    """Use the same immutable PostgreSQL expression in queries and indexes."""
    decomposed = func.normalize(func.lower(column), literal_column("NFKD"))
    unaccented = func.regexp_replace(decomposed, literal_column(r"U&'[\0300-\036f]'"),
                                     literal_column("''"), literal_column("'g'"))
    return func.btrim(func.regexp_replace(unaccented, literal_column("'[^[:alnum:]]+'"),
                                        literal_column("' '"), literal_column("'g'")))


def _words(value):
    decomposed = normalize("NFKD", value.lower())
    unaccented = "".join(char for char in decomposed if not "\u0300" <= char <= "\u036f")
    return "".join(char if char.isalnum() else " " for char in unaccented).split()


def _literal_contains(value):
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def inbox_search_clause(search, businesses):
    literal_pattern = _literal_contains(search)
    words = _words(search)
    phone = SourceConversation.phone_number
    phone_match = phone.ilike(literal_pattern, escape="\\")
    digits = re.sub(r"[^0-9]", "", search)
    if len(digits) >= 3 and digits != search and re.fullmatch(r"[+0-9().\s-]+", search):
        # The digit-only comparison is for phone numbers, never opaque IDs.
        phone_match = or_(phone_match, and_(
            phone.op("~")(r"^[+0-9().[:space:]-]+$"),
            func.regexp_replace(phone, "[^0-9]", "", "g").like(f"%{digits}%"),
        ))
    if words:
        # Match ordered fragments even when the message contains extra words.
        pattern = "%" + "%".join(words) + "%"
        name_match = normalized_search_value(SourceConversation.name).like(pattern)
        content_match = normalized_search_value(SourceMessage.content).like(pattern)
    else:
        # Preserve a literal search such as an emoji with no searchable words.
        name_match = SourceConversation.name.ilike(literal_pattern, escape="\\")
        content_match = SourceMessage.content.ilike(literal_pattern, escape="\\")

    matching_messages = select(SourceMessage.business_id, SourceMessage.phone_number).where(
        SourceMessage.business_id.in_(businesses), content_match,
    )
    return or_(name_match, phone_match, tuple_(SourceConversation.business_id, phone).in_(matching_messages))
