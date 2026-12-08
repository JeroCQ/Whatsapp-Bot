#!/usr/bin/env python3
"""Publish only the byte-verified original Tanaka PDF at a separate URL."""

from hashlib import sha256
import os
import sys

import requests
from supabase import create_client
from supabase.lib.client_options import SyncClientOptions

from seed_tanaka_portfolio import BUSINESS, BUCKET, PDF_SIZE, PROJECT_URL, PUBLIC_URL
from seed_tanaka_portfolio import SeedError, deployment_key

PRIVATE_BUCKET = "crm-private-media"
FILENAME = "tanaka/portafolio_tanaka_original.pdf"
MIME = "application/pdf"
PDF_SHA256 = "a29d26e35b5c8657cd96fe32ea423f7b14cf6f878cce2b8e48a3b42e8c2490e8"


def original_bytes(content: bytes) -> bool:
    return (
        len(content) == PDF_SIZE
        and content.startswith(b"%PDF-")
        and sha256(content).hexdigest() == PDF_SHA256
    )


def public_original(*, versioned=False) -> bool:
    url = f"{PUBLIC_URL}/{FILENAME}"
    params = {"v": PDF_SHA256} if versioned else None
    with requests.get(url, params=params, stream=True, timeout=(5, 45)) as response:
        if response.status_code == 404 or (
            response.status_code == 400 and response.json().get("code") == "NoSuchKey"
        ):
            return False
        if (response.status_code != 200 or response.headers.get("Content-Type") != MIME
                or not original_bytes(response.raw.read(PDF_SIZE + 1, decode_content=True))):
            raise SeedError("El archivo público de destino es diferente o no se pudo verificar.")
        return True


def publish() -> None:
    key = deployment_key()
    if os.getenv("CRM_MEDIA_BUCKET", PRIVATE_BUCKET) != PRIVATE_BUCKET:
        raise SeedError("El bucket privado de Tanaka no coincide con el configurado para esta operación.")
    if public_original():
        print(f"Tanaka: el PDF original ya está publicado y verificado. Tamaño {PDF_SIZE} bytes.")
        return

    client = create_client(PROJECT_URL, key, options=SyncClientOptions(
        postgrest_client_timeout=20, storage_client_timeout=90,
    ))
    rows = (client.table("crm_media_assets").select("storage_key").eq("business_id", BUSINESS)
            .eq("direction", "outbound").eq("kind", "document").eq("status", "ready")
            .eq("mime_type", MIME).eq("size_bytes", PDF_SIZE).eq("sha256", PDF_SHA256)
            .order("created_at", desc=True).limit(1).execute().data)
    if not rows or not rows[0].get("storage_key"):
        raise SeedError("No se encontró un respaldo del PDF original con la evidencia esperada.")
    content = client.storage.from_(PRIVATE_BUCKET).download(rows[0]["storage_key"])
    if not original_bytes(content):
        raise SeedError("El respaldo no coincide con el PDF original verificado.")

    client.storage.from_(BUCKET).upload(FILENAME, content, {
        "content-type": MIME, "cache-control": "300", "upsert": "false",
    })
    if not public_original(versioned=True):
        raise SeedError("Storage no confirmó la publicación del PDF original.")
    print(f"Tanaka: PDF original publicado y verificado. Tamaño {PDF_SIZE} bytes.")


if __name__ == "__main__":
    try:
        publish()
    except SeedError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"No se pudo publicar el PDF original de Tanaka ({type(exc).__name__}).")
