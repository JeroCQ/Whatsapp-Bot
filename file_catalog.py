"""Configuration and prompt helpers for files the AI may send to customers."""

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Callable, Optional


SUPPORTED_MEDIA_TYPES = {"audio", "document", "image", "video"}
MAX_PORTFOLIO_PHOTOS = 10


def promises_file(text: str) -> bool:
    normalized = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return bool(
        re.search(r"\b(?:catalogo|archivo|pdf|adjunto)\b", normalized)
        and (re.search(r"\b(?:te\s+(?:comparto|envio|mando|adjunto|dejo)|aqui\s+tienes|he\s+enviado)\b", normalized)
             or re.match(r"^\s*adjunto\b", normalized))
    )


def without_unsent_file_claims(text: str) -> str:
    """Keep business answers, removing only claims for an attachment not sent."""
    if not promises_file(text):
        return text
    sentences = re.split(r"(?<=[.!?])\s+|\n+|(?=¿)", text or "")
    kept = [sentence for sentence in sentences if not promises_file(sentence)]
    return " ".join(kept).strip() or "¿Qué producto te interesa o qué te gustaría conocer?"


def is_explicit_file_resend_request(text: str) -> bool:
    """Recognize a customer's direct request to retry a previously offered file."""
    normalized = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return bool(re.search(
        r"\b(reenvia(?:me|s|r)?|vuelve\s+a\s+(?:enviar|mandar)|"
        # Keep the verb inflection separate from the optional intervening words.
        # This preserves the previously working "envias de nuevo" form while also
        # accepting "envias el catalogo de nuevo" without matching an unbounded
        # amount of unrelated text.
        r"(?:envia|manda)\w*(?:\s+\w+){0,5}\s+(?:de\s+nuevo|otra\s+vez)|"
        r"no\s+(?:me\s+)?(?:llego|recibi))\b",
        normalized,
    ))


def advisor_catalog_command(text: str | None) -> str | None:
    """Parse the safe Chatwoot command used to send an already-managed catalog."""
    match = re.fullmatch(r"\s*/catalogo\s+(catalogo_[a-z0-9_]{1,52})\s*", text or "", re.IGNORECASE)
    return match.group(1).lower() if match else None


def advisor_file_command(text: str | None) -> tuple[str, str | None] | None:
    """Reserve internal file commands, including typos in their arguments."""
    if not isinstance(text, str):
        return None
    match = re.match(r"^\s*/(archivos|catalogo)(?=\s|$)", text, re.IGNORECASE)
    if not match:
        return None
    catalog_id = advisor_catalog_command(text)
    if catalog_id:
        return "send", catalog_id
    if not text[match.end():].strip():
        return "list", None
    return "help", None


def advisor_file_notes(catalog: dict[str, "PresavedFile"]) -> list[str]:
    """Build bounded private lists without exposing storage links or media IDs."""
    entries = []
    for file_id, item in catalog.items():
        if advisor_catalog_command(f"/catalogo {file_id}") != file_id:
            continue
        name = " ".join((item.default_caption or item.filename or file_id).split())[:160]
        entries.append(f"• {name}\n/catalogo {file_id}")
    if not entries:
        return ["No hay archivos disponibles para enviar. Completa la carga en Lovable y vuelve a escribir /archivos."]
    # Keep each Chatwoot note small even when a business adds many files.
    batches = [entries[index:index + 20] for index in range(0, len(entries), 20)]
    return [
        f"Archivos disponibles ({index}/{len(batches)}):\n\n" + "\n\n".join(batch)
        + "\n\nPara enviar uno, copia su comando en una nueva nota privada. "
          "El cliente recibe el archivo; los comandos y esta lista quedan internos. "
          "Escribe /archivos de nuevo después de actualizar Lovable."
        for index, batch in enumerate(batches, 1)
    ]


def last_delivered_file(history: list[dict], available_ids: set[str]) -> str | None:
    """Find the most recently logged successful file that is still available."""
    marker = "Archivos enviados:"
    for message in reversed(history):
        content = str(message.get("content") or "")
        if message.get("role") != "system" or marker not in content:
            continue
        delivered = [item.strip() for item in content.split(marker, 1)[1].split(",")]
        matches = [file_id for file_id in delivered if file_id in available_ids]
        if matches:
            return matches[-1]
    return None


def catalogs_for_customer_request(
    text: str,
    catalog: dict[str, "PresavedFile"],
    history: list[dict] | None = None,
    *, primary_catalog_id: str = "", general_fallback: bool = True,
) -> list[str]:
    """Resolve explicit catalog requests without asking the model to know deployment IDs.

    Dashboard catalog IDs are deliberately brand-scoped and can change independently
    from the instruction text.  Customer-facing catalog requests therefore need a
    deterministic fallback after model output validation.  A retry targets the last
    successfully delivered file; ingredient requests prefer an ingredient-specific
    asset; all other catalog/price/product-list requests prefer the least specialised
    asset.
    """
    if not catalog:
        return []
    normalized = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    if is_explicit_file_resend_request(text):
        previous = last_delivered_file(history or [], set(catalog))
        if previous:
            return [previous]

    catalog_intent = re.search(
        r"\b(catalogos?|portafolio|lista\s+de\s+(?:productos|precios)|"
        r"precios?|productos|opciones|presentaciones|sabores)\b",
        normalized,
    )
    ingredient_intent = re.search(r"\b(ingredientes?|alergenos?|composicion|ficha\s+tecnica)\b", normalized)
    wholesale_intent = bool(re.search(r"mayorista|mayoreo|por\s+mayor|distrib|distibu|b2b|maquila", normalized))
    if not catalog_intent and not ingredient_intent:
        return []
    if not general_fallback and not wholesale_intent and not ingredient_intent:
        return []
    if primary_catalog_id in catalog and not wholesale_intent and not ingredient_intent:
        return [primary_catalog_id]

    def specialization(item: PresavedFile) -> tuple[int, int, int, str]:
        metadata = f"{item.id} {item.description} {item.filename or ''} {item.default_caption or ''}"
        metadata = unicodedata.normalize("NFKD", metadata).encode("ascii", "ignore").decode().lower()
        ingredient_asset = bool(re.search(r"ingred|alergen|composicion|ficha", metadata))
        wholesale_asset = bool(re.search(r"mayorista|mayoreo|por\s+mayor|distrib|distibu|b2b|maquila", metadata))
        # Prefer a specialised asset only when the customer explicitly asks for it.
        mismatch = int(ingredient_asset != bool(ingredient_intent))
        return mismatch, int(wholesale_asset != wholesale_intent), len(metadata), item.id

    return [min(catalog.values(), key=specialization).id]


@dataclass(frozen=True)
class PresavedFile:
    id: str
    description: str
    media_type: str
    link: Optional[str] = None
    media_id: Optional[str] = None
    filename: Optional[str] = None
    default_caption: Optional[str] = None
    portfolio_photo_ids: tuple[str, ...] = ()


def active_photo_portfolio(catalog: dict[str, PresavedFile], primary_id: str) -> tuple[str, ...]:
    primary = catalog.get(primary_id)
    if not primary:
        return ()
    ids = primary.portfolio_photo_ids
    if not 1 <= len(ids) <= MAX_PORTFOLIO_PHOTOS or len(set(ids)) != len(ids):
        return ()
    if any(file_id == primary_id or file_id not in catalog or catalog[file_id].media_type != "image" for file_id in ids):
        return ()
    return ids


def load_file_catalog(raw_json: str, variable_name: str = "PRESAVED_FILES_JSON") -> dict[str, PresavedFile]:
    """Parse and validate a file-catalog variable, returning files keyed by safe AI id."""
    if not raw_json or not raw_json.strip():
        return {}
    try:
        entries = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{variable_name} is not valid JSON: {exc}") from exc
    if not isinstance(entries, list):
        raise ValueError(f"{variable_name} must be a JSON array")

    result = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"File entry {index} must be an object")
        file_id = str(entry.get("id", "")).strip()
        description = str(entry.get("description", "")).strip()
        link = str(entry.get("link", "")).strip() or None
        media_id = str(entry.get("media_id", "")).strip() or None
        media_type = str(entry.get("type", "document")).strip().lower()
        if not file_id or not description:
            raise ValueError(f"File entry {index} requires id and description")
        if file_id in result:
            raise ValueError(f"Duplicate presaved file id: {file_id}")
        # The dashboard-managed catalog is resolved from this deployment's
        # Supabase bucket at send time. It needs metadata for Gemini, but no
        # duplicate external URL. Other allow-listed files still need exactly
        # one concrete source.
        storage_managed_catalog = file_id.startswith("catalogo_") and not link and not media_id
        if not storage_managed_catalog and bool(link) == bool(media_id):
            raise ValueError(f"File '{file_id}' must define exactly one of link or media_id")
        if link and not link.startswith("https://"):
            raise ValueError(f"File '{file_id}' link must use HTTPS")
        if media_type not in SUPPORTED_MEDIA_TYPES:
            raise ValueError(f"File '{file_id}' has unsupported type '{media_type}'")
        result[file_id] = PresavedFile(
            id=file_id,
            description=description,
            media_type=media_type,
            link=link,
            media_id=media_id,
            filename=str(entry.get("filename", "")).strip() or None,
            default_caption=str(entry.get("caption", "")).strip() or None,
        )
    return result


def catalog_prompt(catalog: dict[str, PresavedFile], *, primary_catalog_id: str = "",
                   photo_portfolio_pdf_fallback: bool = False, offer_photo_portfolio_first: bool = False) -> str:
    """Expose only the configured file choices and their intended use to Gemini."""
    if not catalog:
        return "No hay archivos preguardados configurados. Devuelve requested_files=[] siempre."
    lines = [
        "ARCHIVOS PREGUARDADOS DISPONIBLES:",
        "Solicita archivos solo por su ID exacto en requested_files. Nunca inventes un ID.",
        "Decide cuándo enviarlos usando estas descripciones y las reglas del prompt:",
        "Si un archivo específico responde la petición, priorízalo sobre un catálogo general.",
        "No copies en el chat listas extensas que ya están en un archivo: usa una introducción de máximo dos líneas y solicita el archivo.",
        "Cuando la respuesta depende principalmente del archivo, usa send_files_before_response=true para entregar primero el adjunto.",
        "La introducción breve puede conservar un único siguiente paso comercial si ya existe una compra activa; no conviertas una consulta informativa aislada en presión de venta.",
    ]
    portfolio = active_photo_portfolio(catalog, primary_catalog_id)
    if portfolio and photo_portfolio_pdf_fallback:
        selection = ("Envía el portafolio completo solo si el cliente lo solicita o acepta que se lo muestres"
                     if offer_photo_portfolio_first else "Para una consulta general incluye el portafolio inicial completo")
        lines.append(
            f"{selection}, en este orden: "
            f"{', '.join(portfolio)}. Para una consulta específica, "
            f"envía solo las fichas pertinentes del portafolio si muestran la referencia solicitada. "
            f"Si pide ver más opciones, solicita el catálogo completo/PDF o consulta un producto "
            f"del catálogo sin una ficha que muestre esa referencia, usa {primary_catalog_id!r} (PDF completo)."
        )
    elif portfolio:
        lines.append(
            "El bot envía el portafolio en fotos al recibir una petición del catálogo completo. "
            "En consultas de productos, responde la pregunta y adjunta hasta dos fotos pertinentes. "
            "Si la consulta es general, resume las categorías y pregunta cuál interesa."
        )
    for item in catalog.values():
        if portfolio and item.id == primary_catalog_id and not photo_portfolio_pdf_fallback:
            continue
        extras = f"; texto predeterminado: {item.default_caption}" if item.default_caption else ""
        lines.append(f"- ID {item.id!r} ({item.media_type}): {item.description}{extras}")
    lines.extend([
        "Incluye cada ID como máximo una vez.",
        "send_files_before_response indica si los archivos deben llegar antes del texto.",
        "No afirmes que un archivo fue enviado si su ID no aparece arriba.",
    ])
    return "\n".join(lines)


def merge_managed_catalogs(
    catalog: dict[str, PresavedFile],
    rows: list[dict],
    public_url: Callable[[str], str],
) -> dict[str, PresavedFile]:
    """Apply dashboard-managed rows using the same rules in runtime and preview APIs."""
    if not rows:
        return catalog
    managed_ids = {row["catalog_id"] for row in rows}
    for file_id in list(catalog):
        if file_id.startswith("catalogo_") and file_id not in managed_ids:
            del catalog[file_id]
    for row in rows:
        # A metadata-only catalog remains editable in Lovable but must not be
        # offered to Gemini until there is a file the sender can deliver.
        if not row.get("filename"):
            catalog.pop(row["catalog_id"], None)
            continue
        file_id = row["catalog_id"]
        catalog[file_id] = PresavedFile(
            id=file_id,
            description=row.get("description") or f"Catálogo público {row['public_name']}",
            media_type=row.get("media_type") or "document",
            link=public_url(file_id),
            filename=row.get("public_name") or row.get("filename"),
            default_caption=row.get("public_name"),
            portfolio_photo_ids=tuple(row.get("portfolio_photo_ids") or ()),
        )
    return catalog


def extend_system_instruction(base_instruction: str, catalog: dict[str, PresavedFile], *, primary_catalog_id: str = "",
                              photo_portfolio_pdf_fallback: bool = False, offer_photo_portfolio_first: bool = False) -> str:
    """Append file capabilities without editing or replacing the business prompt."""
    file_instructions = catalog_prompt(catalog, primary_catalog_id=primary_catalog_id,
                                       photo_portfolio_pdf_fallback=photo_portfolio_pdf_fallback,
                                       offer_photo_portfolio_first=offer_photo_portfolio_first)
    return f"{base_instruction.rstrip()}\n\n{file_instructions}\n"
