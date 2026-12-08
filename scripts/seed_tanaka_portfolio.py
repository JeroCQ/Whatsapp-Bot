#!/usr/bin/env python3
"""Load Tanaka's five approved catalog pages without enabling their portfolio."""

import os
from pathlib import Path
import sys

import requests
from supabase import create_client
from supabase.lib.client_options import SyncClientOptions

BUSINESS = "tanaka"
PROJECT_URL = "https://tbvcvqddpppqlwuehdaf.supabase.co"
BUCKET = "catalogos"
PUBLIC_URL = f"{PROJECT_URL}/storage/v1/object/public/{BUCKET}"
PDF_PATH = "tanaka/catalogo_tanaka.pdf"
PDF_ETAG = '"995454aa365a0217922f52df765bf700-7"'
PDF_SIZE = 39332973
TIMEOUT = (5, 20)
PHOTOS = (
    (
        "empanadas",
        "Empanadas congeladas Tanaka",
        "Empanada de plátano maduro con chía y linaza, rellena de queso, guayaba y arequipe sin azúcar, paquete de 8"
        " | Empanada de Cambray con chía y linaza, queso y arequipe sin azúcar, paquete de 8",
    ),
    (
        "arepas_veganas",
        "Arepas veganas Tanaka",
        "Arepa de plátano maduro con queso vegano de almendras, chía y linaza, paquete de 5"
        " | Arepa de yuca con queso vegano de almendras, chía y linaza, paquete de 5",
    ),
    (
        "arepas_queso",
        "Arepas con queso bajo en grasa Tanaka",
        "Arepa de plátano maduro con queso bajo en grasa, chía y linaza, paquete de 5"
        " | Mini arepa de plátano maduro con queso bajo en grasa, chía y linaza, paquete de 10"
        " | Arepa de yuca con queso bajo en grasa, chía y linaza, paquete de 5",
    ),
    (
        "postres_keto",
        "Postres keto personales Tanaka",
        "Red Velvet Keto personal de 150 g | Brownie sin azúcar Keto de 120 g"
        " | Torta de naranja con amapola Keto personal de 150 g",
    ),
    (
        "panaderia",
        "Panadería congelada Tanaka",
        "FitBonos, pandebonos con chía, paquetes de 10 o 20"
        " | Pan de yuca Fit con chía y cúrcuma, paquetes de 10 o 20"
        " | Almojábanas saludables, paquetes de 10 o 20",
    ),
)


class SeedError(RuntimeError):
    pass


def deployment_key() -> str:
    if (
        os.getenv("BUSINESS_ID") != BUSINESS
        or os.getenv("SUPABASE_URL", "").rstrip("/") != PROJECT_URL
        or os.getenv("SUPABASE_SCHEMA", "public") != "public"
        or os.getenv("SUPABASE_TABLE_PREFIX", "")
        or os.getenv("CATALOG_STORAGE_BUCKET", BUCKET) != BUCKET
    ):
        raise SeedError("El cargador solo se puede ejecutar en el despliegue original de Tanaka.")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise SeedError("Falta la credencial de servicio de Tanaka en el despliegue.")
    return key


def verify_source_catalog(rows: list[dict]) -> None:
    if len(rows) != 1 or rows[0]["filename"] != PDF_PATH or rows[0]["media_type"] != "document":
        raise SeedError("No se encontró el catálogo general esperado para Tanaka.")
    response = requests.head(f"{PUBLIC_URL}/{PDF_PATH}", timeout=TIMEOUT)
    if (
        response.status_code != 200
        or response.headers.get("Content-Type") != "application/pdf"
        or response.headers.get("Content-Length") != str(PDF_SIZE)
        or response.headers.get("ETag") != PDF_ETAG
    ):
        raise SeedError("El PDF vigente ya no coincide con el PDF de origen de las cinco fichas.")


def photo_matches(filename: str, content: bytes) -> bool:
    with requests.get(f"{PUBLIC_URL}/{filename}", stream=True, timeout=TIMEOUT) as response:
        if response.status_code == 404 or (
            response.status_code == 400 and response.json().get("code") == "NoSuchKey"
        ):
            return False
        if (
            response.status_code != 200
            or response.headers.get("Content-Type") != "image/jpeg"
            or response.raw.read(len(content) + 1, decode_content=True) != content
        ):
            raise SeedError(f"La ficha {filename} existe con otro contenido o no se pudo verificar.")
        return True


def seed() -> None:
    client = create_client(
        PROJECT_URL,
        deployment_key(),
        options=SyncClientOptions(postgrest_client_timeout=20, storage_client_timeout=20),
    )
    primary = client.table("catalog_assets").select("filename,media_type").eq(
        "business_id", BUSINESS,
    ).eq("catalog_id", "catalogo_tanaka").execute().data
    verify_source_catalog(primary)

    catalog_ids = [f"catalogo_ficha_tanaka_{name}" for name, _, _ in PHOTOS]
    existing = {
        row["catalog_id"]: row
        for row in client.table("catalog_assets").select("*").eq(
            "business_id", BUSINESS,
        ).in_("catalog_id", catalog_ids).execute().data
    }
    folder = Path(__file__).resolve().parent / "tanaka_portfolio"
    uploads = []
    inserts = []
    for (name, public_name, description), catalog_id in zip(PHOTOS, catalog_ids):
        content = (folder / f"{name}.jpg").read_bytes()
        if not content.startswith(b"\xff\xd8\xff") or len(content) > 5 * 1024 * 1024:
            raise SeedError(f"El archivo local {name}.jpg no es un JPEG válido para WhatsApp.")
        filename = f"{BUSINESS}/{catalog_id}.jpg"
        row = {
            "business_id": BUSINESS,
            "catalog_id": catalog_id,
            "public_name": public_name,
            "description": f"Productos: {description}",
            "media_type": "image",
            "filename": filename,
            "content_type": "image/jpeg",
            "size_bytes": len(content),
        }
        already_uploaded = photo_matches(filename, content)
        saved = existing.get(catalog_id)
        if saved:
            if not already_uploaded or any(saved.get(field) != value for field, value in row.items()):
                raise SeedError(f"La ficha registrada {catalog_id} cambió y se conservará tal como está.")
            continue
        if not already_uploaded:
            uploads.append((filename, content))
        inserts.append(row)

    bucket = client.storage.from_(BUCKET)
    for filename, content in uploads:
        bucket.upload(filename, content, {"content-type": "image/jpeg", "upsert": "false"})
        if not photo_matches(filename, content):
            raise SeedError(f"No se pudo verificar la carga de {filename}.")
    if inserts:
        client.table("catalog_assets").insert(inserts).execute()
    print(f"Tanaka: {len(uploads)} archivos cargados y {len(inserts)} fichas registradas. Portafolio sin activar.")


if __name__ == "__main__":
    try:
        seed()
    except SeedError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"No se pudieron registrar las fichas de Tanaka ({type(exc).__name__}).")
