#!/usr/bin/env python3
"""Replace only the known full Tanaka PDF with its verified smaller copy."""

from hashlib import sha256
from pathlib import Path
import re
import sys

import requests
from supabase import create_client
from supabase.lib.client_options import SyncClientOptions

from seed_tanaka_portfolio import BUSINESS, BUCKET, PDF_ETAG, PDF_PATH, PDF_SIZE, PROJECT_URL, PUBLIC_URL
from seed_tanaka_portfolio import SeedError, deployment_key

CATALOG_ID = "catalogo_tanaka"
MIME = "application/pdf"
ORIGINAL_SHA256 = "a29d26e35b5c8657cd96fe32ea423f7b14cf6f878cce2b8e48a3b42e8c2490e8"
OPTIMIZED_SHA256 = "5cec728928abc64276d074204dd0f4c7bd4b3b56295a36e6e333fe0a7be52876"
OPTIMIZED_SIZE = 2966707
OPTIMIZED_FILE = Path(__file__).resolve().parents[1] / "public" / "catalogos" / "tanaka_catalogo.pdf"


def expected_catalog(client):
    return (client.table("catalog_assets").select("size_bytes").eq("business_id", BUSINESS)
            .eq("catalog_id", CATALOG_ID).eq("filename", PDF_PATH).eq("media_type", "document")
            .eq("content_type", MIME).in_("size_bytes", [PDF_SIZE, OPTIMIZED_SIZE]).limit(1).execute().data)


def verify_public_pdf():
    with requests.get(f"{PUBLIC_URL}/{PDF_PATH}", params={"v": OPTIMIZED_SHA256},
                      timeout=(5, 30)) as response:
        if (response.status_code != 200 or response.headers.get("Content-Type") != MIME
                or len(response.content) != OPTIMIZED_SIZE
                or sha256(response.content).hexdigest() != OPTIMIZED_SHA256):
            raise SeedError("La descarga pública no coincide con el portafolio liviano verificado.")


def replace() -> None:
    client = create_client(
        PROJECT_URL, deployment_key(),
        options=SyncClientOptions(postgrest_client_timeout=20, storage_client_timeout=45),
    )
    replacement = OPTIMIZED_FILE.read_bytes()
    if len(replacement) != OPTIMIZED_SIZE or sha256(replacement).hexdigest() != OPTIMIZED_SHA256:
        raise SeedError("El PDF liviano empaquetado no coincide con la versión verificada.")

    if not expected_catalog(client):
        print("Tanaka: el catálogo vigente cambió. Se conserva la versión seleccionada en Catálogos.")
        return
    bucket = client.storage.from_(BUCKET)
    info = bucket.info(PDF_PATH)
    if info.get("content_type") != MIME or info.get("size") not in {PDF_SIZE, OPTIMIZED_SIZE}:
        print("Tanaka: el objeto vigente es otro archivo. Se conserva la versión actual.")
        return
    original = bucket.download(PDF_PATH)
    original_hash = sha256(original).hexdigest()
    if original_hash == OPTIMIZED_SHA256:
        result = "ya estaba activo"
    elif len(original) != PDF_SIZE or original_hash != ORIGINAL_SHA256 or info.get("etag") != PDF_ETAG:
        print("Tanaka: el PDF vigente no coincide con el original respaldado. Se conserva la versión actual.")
        return
    else:
        cache = re.fullmatch(r"max-age=(\d+)", info.get("cache_control") or "")
        if not cache or info.get("content_encoding"):
            raise SeedError("El caché o codificación del catálogo cambió. Se requiere revisión.")
        options = {"content-type": MIME, "cache-control": cache[1]}
        if info.get("metadata"):
            options["metadata"] = info["metadata"]
        # Recheck the public asset and its dashboard record before the write.
        if bucket.info(PDF_PATH) != info or not expected_catalog(client):
            print("Tanaka: el PDF cambió durante la revisión. Se conserva la versión más reciente.")
            return
        bucket.update(PDF_PATH, replacement, options)
        updated = bucket.info(PDF_PATH)
        if (updated.get("content_type") != MIME or updated.get("size") != OPTIMIZED_SIZE
                or updated.get("cache_control") != info.get("cache_control")
                or updated.get("metadata") != info.get("metadata")):
            raise SeedError("La metadata de Storage no coincide con la del PDF esperado.")
        result = "reemplazado"

    verify_public_pdf()
    (client.table("catalog_assets").update({"size_bytes": OPTIMIZED_SIZE}).eq("business_id", BUSINESS)
     .eq("catalog_id", CATALOG_ID).eq("filename", PDF_PATH).eq("media_type", "document")
     .eq("content_type", MIME).eq("size_bytes", PDF_SIZE).execute())
    print(f"Tanaka: PDF {result} y verificado en Storage. Tamaño final {OPTIMIZED_SIZE} bytes.")


if __name__ == "__main__":
    try:
        replace()
    except SeedError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"No se pudo actualizar el PDF liviano de Tanaka ({type(exc).__name__}).")
