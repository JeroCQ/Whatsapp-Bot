import os
import logging
import math
import sys
from central_runtime_client import bootstrap_environment
from chatwoot_security import normalize_chatwoot_root
from human_support import human_support_provider

bootstrap_environment()

logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

GEMINI_DASHBOARD_DEFAULT_MODEL = "gemini-3.6-flash"
GEMINI_MODEL_ALIASES = {
    # Older aliases and 2.5 IDs can return 404 for new Gemini Developer API
    # projects. Normalize dashboard calls to the current concrete Flash model.
    "gemini-1.5-flash-latest": GEMINI_DASHBOARD_DEFAULT_MODEL,
    "gemini-1.5-pro-latest": GEMINI_DASHBOARD_DEFAULT_MODEL,
    "gemini-2.5-flash": GEMINI_DASHBOARD_DEFAULT_MODEL,
    "gemini-2.5-pro": GEMINI_DASHBOARD_DEFAULT_MODEL,
}


def normalize_gemini_model(model_name: str | None) -> str:
    selected = (model_name or GEMINI_DASHBOARD_DEFAULT_MODEL).strip()
    return GEMINI_MODEL_ALIASES.get(selected, selected)


def parse_gemini_model_list(raw_models: str | None, primary_model: str) -> list[str]:
    configured = [normalize_gemini_model(item) for item in (raw_models or "").split(",") if item.strip()]
    candidates = [primary_model, *configured, GEMINI_DASHBOARD_DEFAULT_MODEL, "gemini-3.5-flash", "gemini-3.1-flash-lite"]
    unique = []
    for model in candidates:
        if model and model not in unique:
            unique.append(model)
    return unique


def parse_boolean_env(name: str, *, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"true", "1", "yes", "on"}:
        return True
    if normalized in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true/false, 1/0, yes/no, or on/off")


class Settings:
    # One deployment serves exactly one business. Use the same code in separate
    # Railway projects and select the business only through this identifier.
    BUSINESS_ID = os.getenv("BUSINESS_ID", "").strip().lower()
    SUPABASE_URL = os.getenv("SUPABASE_URL")
    # Database access runs only on the server. Prefer the service-role secret so
    # message history is not silently hidden by RLS when SUPABASE_KEY contains a
    # publishable/anon key. Keep the old variable as a deployment-compatible
    # fallback.
    SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_KEY")
    SUPABASE_TABLE_PREFIX = os.getenv("SUPABASE_TABLE_PREFIX", "")
    SUPABASE_SCHEMA = os.getenv("SUPABASE_SCHEMA", "public")

    WA_VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN")
    WA_TOKEN = os.getenv("WA_TOKEN")
    WA_PHONE_NUMBER_ID = os.getenv("WA_PHONE_NUMBER_ID")
    WA_APP_SECRET = os.getenv("WA_APP_SECRET", "")

    CHATWOOT_BASE_URL = os.getenv("CHATWOOT_BASE_URL")
    CHATWOOT_API_TOKEN = os.getenv("CHATWOOT_API_TOKEN")
    CHATWOOT_ACCOUNT_ID = os.getenv("CHATWOOT_ACCOUNT_ID")
    CHATWOOT_INBOX_ID = os.getenv("CHATWOOT_INBOX_ID")
    # Configured brands retain their handoffs. An omitted Chatwoot block runs
    # bot-only; explicit false also ignores copied, unused Chatwoot placeholders.
    CHATWOOT_ENABLED = parse_boolean_env("CHATWOOT_ENABLED", default=any((
        CHATWOOT_BASE_URL, CHATWOOT_API_TOKEN, CHATWOOT_ACCOUNT_ID, CHATWOOT_INBOX_ID,
    )))
    # Omitted means the exact legacy Chatwoot/bot-only decision. CRM is opt-in.
    HUMAN_SUPPORT_PROVIDER = os.getenv("HUMAN_SUPPORT_PROVIDER", "").strip().lower()
    CRM_CONTROL_ENABLED = parse_boolean_env("CRM_CONTROL_ENABLED", default=False)
    CRM_PROMOTION_CONSENT_ENABLED = parse_boolean_env("CRM_PROMOTION_CONSENT_ENABLED", default=False)
    CRM_CUSTOMER_INSIGHTS_ENABLED = parse_boolean_env("CRM_CUSTOMER_INSIGHTS_ENABLED", default=False)
    CRM_PAYMENT_REVIEW_ENABLED = parse_boolean_env("CRM_PAYMENT_REVIEW_ENABLED", default=CRM_CONTROL_ENABLED)
    CRM_BOT_CONTROL_SECRET = os.getenv("CRM_BOT_CONTROL_SECRET", "")
    CRM_SOURCE_READ_ENABLED = parse_boolean_env("CRM_SOURCE_READ_ENABLED", default=False)
    CRM_SOURCE_READ_SECRET = os.getenv("CRM_SOURCE_READ_SECRET", "")
    CRM_MEDIA_ENABLED = parse_boolean_env("CRM_MEDIA_ENABLED", default=False)
    # Optional narrowing only; each bot still serves its own BUSINESS_ID. Media
    # remains disabled until explicitly enabled and private storage is ready.
    CRM_MEDIA_ALLOWED_BUSINESSES = os.getenv("CRM_MEDIA_ALLOWED_BUSINESSES", "")
    CRM_MEDIA_BUCKET = os.getenv("CRM_MEDIA_BUCKET", "crm-private-media")
    # Retained in automatic mode only as an immediate rollback value. It is
    # included in creation requests exclusively when the mode is fixed.
    CHATWOOT_ASSIGNEE_ID = os.getenv("CHATWOOT_ASSIGNEE_ID")
    # Preserve existing fixed-assignee deployments during rolling deploys where
    # the code may start before the new variable is added. New configurations
    # without an assignee safely default to Chatwoot-managed assignment.
    CHATWOOT_ASSIGNMENT_MODE = (
        os.getenv("CHATWOOT_ASSIGNMENT_MODE")
        or ("fixed" if CHATWOOT_ASSIGNEE_ID else "automatic")
    ).strip().lower()
    CHATWOOT_WEBHOOK_SECRET = os.getenv("CHATWOOT_WEBHOOK_SECRET")
    # API inbox delivery webhooks use the channel's own signing secret, which is
    # distinct from an optional account webhook secret. Accept both at the shared
    # callback while keeping each deployment scoped to one account/inbox.
    CHATWOOT_API_INBOX_WEBHOOK_SECRET = os.getenv("CHATWOOT_API_INBOX_WEBHOOK_SECRET")
    # Bound transport resources without a local decoder/format gate. Explicit
    # operator limits remain honored; the general default covers large media.
    CHATWOOT_MAX_ATTACHMENT_BYTES = int(os.getenv("CHATWOOT_MAX_ATTACHMENT_BYTES", str(100 * 1024 * 1024)))
    # All outgoing documents share this cap, rather than only PDFs.
    CHATWOOT_MAX_DOCUMENT_BYTES = int(os.getenv("CHATWOOT_MAX_DOCUMENT_BYTES", str(100 * 1024 * 1024)))
    APP_ENV = os.getenv("APP_ENV", "production").strip().lower()

    # Backwards-compatible aliases for older helper code/deployments.
    # The canonical names used by this codebase are CHATWOOT_BASE_URL and
    # CHATWOOT_API_TOKEN, but these aliases prevent the audio relay from
    # crashing with AttributeError if an old call path is still imported.
    CHATWOOT_API_URL = os.getenv("CHATWOOT_API_URL") or CHATWOOT_BASE_URL
    CHATWOOT_ACCESS_TOKEN = os.getenv("CHATWOOT_ACCESS_TOKEN") or CHATWOOT_API_TOKEN

    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
    GEMINI_MESSAGE_MODEL = normalize_gemini_model(os.getenv("GEMINI_MESSAGE_MODEL", "gemini-3.8-flash"))
    GEMINI_DASHBOARD_MODEL = normalize_gemini_model(os.getenv("GEMINI_DASHBOARD_MODEL"))
    GEMINI_DASHBOARD_MODELS = parse_gemini_model_list(os.getenv("GEMINI_DASHBOARD_FALLBACK_MODELS"), GEMINI_DASHBOARD_MODEL)

    GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
    # Explicit dashboard settings take precedence. Railway's deployment branch
    # can differ from the branch where the dashboard-managed SI is stored.
    GITHUB_OWNER = os.getenv("GITHUB_OWNER") or os.getenv("RAILWAY_GIT_REPO_OWNER")
    GITHUB_REPO = os.getenv("GITHUB_REPO") or os.getenv("RAILWAY_GIT_REPO_NAME")
    GITHUB_BRANCH = os.getenv("GITHUB_BRANCH") or os.getenv("RAILWAY_GIT_BRANCH") or "main"
    if (BUSINESS_ID == "memos" and GITHUB_OWNER == os.getenv("RAILWAY_GIT_REPO_OWNER")
            and GITHUB_REPO == os.getenv("RAILWAY_GIT_REPO_NAME")):
        # The Memo's checkout loads the wholesale tariff from the deployed file.
        GITHUB_BRANCH = os.getenv("RAILWAY_GIT_BRANCH") or GITHUB_BRANCH
    GITHUB_SI_PATH = os.getenv("GITHUB_SI_PATH")
    DASHBOARD_API_KEY = os.getenv("DASHBOARD_API_KEY")
    DASHBOARD_CORS_ORIGINS = [
        origin.strip()
        for origin in os.getenv("DASHBOARD_CORS_ORIGINS", "").split(",")
        if origin.strip()
    ]
    DASHBOARD_REQUESTS_PER_MINUTE = int(os.getenv("DASHBOARD_REQUESTS_PER_MINUTE", "30"))
    DASHBOARD_MAX_TEXT_CHARS = int(os.getenv("DASHBOARD_MAX_TEXT_CHARS", "100000"))
    DASHBOARD_MAX_PDF_BYTES = int(os.getenv("DASHBOARD_MAX_PDF_BYTES", str(100 * 1024 * 1024)))
    DASHBOARD_MAX_CATALOG_MB = int(os.getenv("DASHBOARD_MAX_CATALOG_MB", "100"))
    DASHBOARD_EXTERNAL_TIMEOUT_SECONDS = float(os.getenv("DASHBOARD_EXTERNAL_TIMEOUT_SECONDS", "30"))
    GITHUB_TIMEOUT_SECONDS = float(os.getenv("GITHUB_TIMEOUT_SECONDS", "10"))
    # Stay below Railway's proxy deadline so asynchronous jobs retain a useful error.
    DASHBOARD_FORMAT_TIMEOUT_SECONDS = float(os.getenv("DASHBOARD_FORMAT_TIMEOUT_SECONDS", "45"))
    DASHBOARD_STORAGE_TIMEOUT_SECONDS = float(os.getenv("DASHBOARD_STORAGE_TIMEOUT_SECONDS", "300"))
    DASHBOARD_HISTORY_MAX_PAGE_SIZE = int(os.getenv("DASHBOARD_HISTORY_MAX_PAGE_SIZE", "50"))
    CATALOG_STORAGE_BUCKET = os.getenv("CATALOG_STORAGE_BUCKET", "catalogos")

    REDIS_URL = os.getenv("REDIS_URL")
    QUEUE_NAME = os.getenv("QUEUE_NAME", "whatsapp-events")
    GEMINI_MAX_CONCURRENT = int(os.getenv("GEMINI_MAX_CONCURRENT", "8"))
    # SDK timeouts use milliseconds; these operator settings use seconds.
    # Keep normal inference well below the default 180-second RQ/lock limits.
    GEMINI_REQUEST_TIMEOUT_SECONDS = float(os.getenv("GEMINI_REQUEST_TIMEOUT_SECONDS", "20"))
    GEMINI_OPERATION_TIMEOUT_SECONDS = float(os.getenv("GEMINI_OPERATION_TIMEOUT_SECONDS", "60"))
    # Total provider attempts for transient Gemini failures. Delays happen
    # outside the concurrency semaphore so an overloaded request never blocks
    # another brand-local worker slot while it waits to retry.
    GEMINI_RETRY_ATTEMPTS = max(1, int(os.getenv("GEMINI_RETRY_ATTEMPTS", "3")))
    GEMINI_RETRY_BASE_SECONDS = max(0.0, float(os.getenv("GEMINI_RETRY_BASE_SECONDS", "1")))
    GEMINI_RETRY_MAX_SECONDS = max(
        GEMINI_RETRY_BASE_SECONDS,
        float(os.getenv("GEMINI_RETRY_MAX_SECONDS", "8")),
    )
    GEMINI_RETRY_JITTER_SECONDS = max(0.0, float(os.getenv("GEMINI_RETRY_JITTER_SECONDS", "0.5")))
    # Optional one-time Railway repair. When set to the outage start timestamp,
    # deployment startup creates Chatwoot handoffs for still-unanswered turns.
    GEMINI_OUTAGE_RECOVERY_SINCE = os.getenv("GEMINI_OUTAGE_RECOVERY_SINCE", "").strip()
    PHONE_LOCK_TTL_SECONDS = int(os.getenv("PHONE_LOCK_TTL_SECONDS", "180"))
    # JSON array of customer-facing files the model is allowed to request.
    PRESAVED_FILES_JSON = os.getenv("PRESAVED_FILES_JSON", "[]")

    @classmethod
    def catalog_storage_key(cls, client_name: str | None = None, extension: str = "pdf", catalog_id: str = "catalogo_pdf") -> str:
        business = client_name or cls.BUSINESS_ID
        suffix = extension.lstrip(".").lower()
        # Preserve the legacy universal-catalog path while allowing any business
        # to own multiple independently replaceable catalog objects.
        return f"{business}.{suffix}" if catalog_id == "catalogo_pdf" else f"{business}/{catalog_id}.{suffix}"

    @classmethod
    def catalog_public_url(cls, client_name: str | None = None, extension: str = "pdf", catalog_id: str = "catalogo_pdf") -> str:
        base_url = (cls.SUPABASE_URL or "").rstrip("/")
        return f"{base_url}/storage/v1/object/public/{cls.CATALOG_STORAGE_BUCKET}/{cls.catalog_storage_key(client_name, extension, catalog_id)}"
    
    @classmethod
    def validate(cls):
        if cls.SUPABASE_SCHEMA != "public":
            raise ValueError("This consolidation preserves the public schema and business table prefixes")
        if cls.SUPABASE_TABLE_PREFIX not in {"", f"chatty_{cls.BUSINESS_ID}_"}:
            raise ValueError("SUPABASE_TABLE_PREFIX must belong to this BUSINESS_ID")
        if (cls.SUPABASE_TABLE_PREFIX and
                (cls.SUPABASE_URL or "").rstrip("/") != "https://tbvcvqddpppqlwuehdaf.supabase.co"):
            raise ValueError("The reviewed table prefixes belong to the central Supabase project")
        critical_vars = [
            "BUSINESS_ID",
            "SUPABASE_URL", "SUPABASE_KEY", 
            "WA_VERIFY_TOKEN", "WA_TOKEN", "WA_PHONE_NUMBER_ID",
            "GEMINI_API_KEY"
        ]
        missing = [var for var in critical_vars if not getattr(cls, var)]
        if missing:
            error_msg = f"FALTAN VARIABLES DE ENTORNO CRÍTICAS: {', '.join(missing)}"
            logger.error(error_msg)
            raise ValueError(error_msg)
        for name in ("GEMINI_REQUEST_TIMEOUT_SECONDS", "GEMINI_OPERATION_TIMEOUT_SECONDS"):
            value = getattr(cls, name)
            if not math.isfinite(value) or value < 0.001:
                raise ValueError(f"{name} must be a finite positive timeout of at least 0.001 seconds")
        provider = human_support_provider(cls)
        if cls.HUMAN_SUPPORT_PROVIDER:
            # Ignore copied Chatwoot placeholders for an explicitly selected CRM.
            cls.CHATWOOT_ENABLED = provider == "chatwoot"
        if provider == "crm" and not cls.CRM_CONTROL_ENABLED:
            raise ValueError("HUMAN_SUPPORT_PROVIDER=crm requires CRM_CONTROL_ENABLED=true")
        if cls.CRM_CONTROL_ENABLED:
            if provider != "crm":
                raise ValueError("CRM_CONTROL_ENABLED requires HUMAN_SUPPORT_PROVIDER=crm")
            if len(cls.CRM_BOT_CONTROL_SECRET.strip()) < 32:
                raise ValueError("CRM_BOT_CONTROL_SECRET must contain at least 32 characters")
            if len(cls.WA_APP_SECRET.strip()) < 32:
                raise ValueError("WA_APP_SECRET must contain at least 32 characters in CRM mode")
        if cls.CRM_SOURCE_READ_ENABLED:
            if len(cls.CRM_SOURCE_READ_SECRET.strip()) < 32:
                raise ValueError("CRM_SOURCE_READ_SECRET must contain at least 32 characters")
            if cls.CRM_SOURCE_READ_SECRET == cls.CRM_BOT_CONTROL_SECRET:
                raise ValueError("CRM source and control secrets must be different")
        chatwoot_values = [cls.CHATWOOT_BASE_URL, cls.CHATWOOT_API_TOKEN, cls.CHATWOOT_ACCOUNT_ID, cls.CHATWOOT_INBOX_ID]
        if cls.CHATWOOT_ENABLED:
            if not all(chatwoot_values) or not (
                cls.CHATWOOT_WEBHOOK_SECRET or cls.CHATWOOT_API_INBOX_WEBHOOK_SECRET
            ):
                raise ValueError(
                    "Chatwoot requires BASE_URL, API_TOKEN, ACCOUNT_ID, INBOX_ID "
                    "and at least one webhook signing secret"
                )
            cls.CHATWOOT_BASE_URL = normalize_chatwoot_root(cls.CHATWOOT_BASE_URL, production=cls.APP_ENV not in {"development", "test"})
            cls.CHATWOOT_API_URL = cls.CHATWOOT_BASE_URL
            cls.CHATWOOT_ACCESS_TOKEN = cls.CHATWOOT_API_TOKEN
            for name in ("CHATWOOT_ACCOUNT_ID", "CHATWOOT_INBOX_ID"):
                if not str(getattr(cls, name)).isdigit() or int(getattr(cls, name)) <= 0:
                    raise ValueError(f"{name} must be a positive integer")
            if cls.CHATWOOT_ASSIGNMENT_MODE not in {"automatic", "fixed"}:
                raise ValueError("CHATWOOT_ASSIGNMENT_MODE must be 'automatic' or 'fixed'")
            if cls.CHATWOOT_ASSIGNEE_ID and (
                not str(cls.CHATWOOT_ASSIGNEE_ID).isdigit()
                or int(cls.CHATWOOT_ASSIGNEE_ID) <= 0
            ):
                raise ValueError("CHATWOOT_ASSIGNEE_ID must be a positive integer")
            if cls.CHATWOOT_ASSIGNMENT_MODE == "fixed" and not cls.CHATWOOT_ASSIGNEE_ID:
                raise ValueError("CHATWOOT_ASSIGNEE_ID is required when CHATWOOT_ASSIGNMENT_MODE=fixed")
            if cls.CHATWOOT_MAX_ATTACHMENT_BYTES <= 0:
                raise ValueError("CHATWOOT_MAX_ATTACHMENT_BYTES must be positive")
            if not 0 < cls.CHATWOOT_MAX_DOCUMENT_BYTES <= 100 * 1024 * 1024:
                raise ValueError("CHATWOOT_MAX_DOCUMENT_BYTES must be positive and at most 104857600 (100 MiB)")

config = Settings()
config.validate()
