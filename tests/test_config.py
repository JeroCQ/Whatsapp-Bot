import importlib.util
import os
from pathlib import Path
from unittest import TestCase, mock


CONFIG_PATH = Path(__file__).resolve().parents[1] / "config.py"
REQUIRED_ENV = {
    "BUSINESS_ID": "memos",
    "SUPABASE_URL": "https://example.supabase.co",
    "SUPABASE_KEY": "legacy-key",
    "WA_VERIFY_TOKEN": "verify",
    "WA_TOKEN": "whatsapp",
    "WA_PHONE_NUMBER_ID": "phone-id",
    "GEMINI_API_KEY": "gemini",
}


def load_config():
    spec = importlib.util.spec_from_file_location("config_under_test", CONFIG_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.config


class SupabaseKeyConfigTests(TestCase):
    def test_prefers_service_role_key(self):
        env = {**REQUIRED_ENV, "SUPABASE_SERVICE_ROLE_KEY": "service-role-key"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_config().SUPABASE_KEY, "service-role-key")

    def test_keeps_legacy_key_fallback(self):
        with mock.patch.dict(os.environ, REQUIRED_ENV, clear=True):
            self.assertEqual(load_config().SUPABASE_KEY, "legacy-key")

    def test_prefers_explicit_dashboard_github_values_over_railway_metadata(self):
        env = {
            **REQUIRED_ENV,
            "RAILWAY_GIT_REPO_OWNER": "railway-owner",
            "RAILWAY_GIT_REPO_NAME": "railway-repo",
            "RAILWAY_GIT_BRANCH": "feature-branch",
            "GITHUB_OWNER": "manual-owner",
            "GITHUB_REPO": "manual-repo",
            "GITHUB_BRANCH": "manual-branch",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            config = load_config()
            self.assertEqual(config.GITHUB_OWNER, "manual-owner")
            self.assertEqual(config.GITHUB_REPO, "manual-repo")
            self.assertEqual(config.GITHUB_BRANCH, "manual-branch")

    def test_keeps_manual_github_metadata_fallbacks(self):
        env = {
            **REQUIRED_ENV,
            "GITHUB_OWNER": "manual-owner",
            "GITHUB_REPO": "manual-repo",
            "GITHUB_BRANCH": "manual-branch",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            config = load_config()
            self.assertEqual(config.GITHUB_OWNER, "manual-owner")
            self.assertEqual(config.GITHUB_REPO, "manual-repo")
            self.assertEqual(config.GITHUB_BRANCH, "manual-branch")

    def test_memos_same_repo_dashboard_writes_the_branch_that_deploys(self):
        env = {
            **REQUIRED_ENV,
            "RAILWAY_GIT_REPO_OWNER": "railway-owner",
            "RAILWAY_GIT_REPO_NAME": "railway-repo",
            "RAILWAY_GIT_BRANCH": "deployed-branch",
            "GITHUB_BRANCH": "previous-editor-branch",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_config().GITHUB_BRANCH, "deployed-branch")

    def test_normalizes_unsupported_gemini_latest_alias(self):
        env = {**REQUIRED_ENV, "GEMINI_DASHBOARD_MODEL": "gemini-1.5-flash-latest"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_config().GEMINI_DASHBOARD_MODEL, "gemini-3.6-flash")

    def test_dashboard_model_defaults_to_flash(self):
        with mock.patch.dict(os.environ, REQUIRED_ENV, clear=True):
            self.assertEqual(load_config().GEMINI_DASHBOARD_MODEL, "gemini-3.6-flash")

    def test_dashboard_models_include_unique_fallbacks(self):
        env = {
            **REQUIRED_ENV,
            "GEMINI_DASHBOARD_MODEL": "gemini-2.5-flash",
            "GEMINI_DASHBOARD_FALLBACK_MODELS": "gemini-3.5-flash,gemini-3.6-flash",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                load_config().GEMINI_DASHBOARD_MODELS,
                ["gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.1-flash-lite"],
            )


    def test_dashboard_format_timeout_default(self):
        with mock.patch.dict(os.environ, REQUIRED_ENV, clear=True):
            self.assertEqual(load_config().DASHBOARD_FORMAT_TIMEOUT_SECONDS, 45)

    def test_dashboard_storage_timeout_default_supports_large_catalogs(self):
        with mock.patch.dict(os.environ, REQUIRED_ENV, clear=True):
            self.assertEqual(load_config().DASHBOARD_STORAGE_TIMEOUT_SECONDS, 300)

    def test_gemini_retry_defaults_are_bounded(self):
        with mock.patch.dict(os.environ, REQUIRED_ENV, clear=True):
            config = load_config()
            self.assertEqual(config.GEMINI_RETRY_ATTEMPTS, 3)
            self.assertEqual(config.GEMINI_RETRY_BASE_SECONDS, 1)
            self.assertEqual(config.GEMINI_RETRY_MAX_SECONDS, 8)
            self.assertEqual(config.GEMINI_RETRY_JITTER_SECONDS, 0.5)
            self.assertEqual(config.GEMINI_REQUEST_TIMEOUT_SECONDS, 20)
            self.assertEqual(config.GEMINI_OPERATION_TIMEOUT_SECONDS, 60)

    def test_gemini_retry_settings_can_be_tuned_per_isolated_deployment(self):
        env = {
            **REQUIRED_ENV,
            "GEMINI_RETRY_ATTEMPTS": "4",
            "GEMINI_RETRY_BASE_SECONDS": "0.25",
            "GEMINI_RETRY_MAX_SECONDS": "3",
            "GEMINI_RETRY_JITTER_SECONDS": "0.1",
            "GEMINI_REQUEST_TIMEOUT_SECONDS": "12.5",
            "GEMINI_OPERATION_TIMEOUT_SECONDS": "45",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            config = load_config()
            self.assertEqual(config.GEMINI_RETRY_ATTEMPTS, 4)
            self.assertEqual(config.GEMINI_RETRY_BASE_SECONDS, 0.25)
            self.assertEqual(config.GEMINI_RETRY_MAX_SECONDS, 3)
            self.assertEqual(config.GEMINI_RETRY_JITTER_SECONDS, 0.1)
            self.assertEqual(config.GEMINI_REQUEST_TIMEOUT_SECONDS, 12.5)
            self.assertEqual(config.GEMINI_OPERATION_TIMEOUT_SECONDS, 45)

    def test_gemini_timeouts_reject_invalid_values(self):
        for name in ("GEMINI_REQUEST_TIMEOUT_SECONDS", "GEMINI_OPERATION_TIMEOUT_SECONDS"):
            for value in ("0", "-1", "nan", "inf"):
                with self.subTest(name=name, value=value), mock.patch.dict(
                    os.environ, {**REQUIRED_ENV, name: value}, clear=True
                ):
                    with self.assertRaisesRegex(ValueError, name):
                        load_config()


class ChatwootAssignmentConfigTests(TestCase):
    CHATWOOT_ENV = {
        **REQUIRED_ENV,
        "CHATWOOT_BASE_URL": "https://chatwoot.example.com",
        "CHATWOOT_API_TOKEN": "secret",
        "CHATWOOT_ACCOUNT_ID": "2",
        "CHATWOOT_INBOX_ID": "2",
        "CHATWOOT_WEBHOOK_SECRET": "webhook-secret",
    }

    def test_outgoing_pdf_defaults_work_for_existing_and_new_brands(self):
        for business in ("tanaka", "memos", "velvet", "future_brand"):
            with self.subTest(business=business), mock.patch.dict(
                os.environ, {**self.CHATWOOT_ENV, "BUSINESS_ID": business}, clear=True
            ):
                config = load_config()
                self.assertEqual(config.CHATWOOT_MAX_DOCUMENT_BYTES, 100 * 1024 * 1024)
                self.assertEqual(config.CHATWOOT_MAX_ATTACHMENT_BYTES, 100 * 1024 * 1024)

    def test_pdf_limit_does_not_override_existing_other_media_guard(self):
        env = {**self.CHATWOOT_ENV, "CHATWOOT_MAX_DOCUMENT_BYTES": "52428800",
               "CHATWOOT_MAX_ATTACHMENT_BYTES": "10485760"}
        with mock.patch.dict(os.environ, env, clear=True):
            config = load_config()
            self.assertEqual(config.CHATWOOT_MAX_DOCUMENT_BYTES, 50 * 1024 * 1024)
            self.assertEqual(config.CHATWOOT_MAX_ATTACHMENT_BYTES, 10 * 1024 * 1024)

    def test_pdf_limit_rejects_unbounded_or_invalid_values(self):
        for value in ("0", "-1", "104857601"):
            with self.subTest(value=value), mock.patch.dict(
                os.environ, {**self.CHATWOOT_ENV, "CHATWOOT_MAX_DOCUMENT_BYTES": value}, clear=True
            ):
                with self.assertRaisesRegex(ValueError, "CHATWOOT_MAX_DOCUMENT_BYTES"):
                    load_config()

    def test_automatic_mode_accepts_missing_assignee(self):
        with mock.patch.dict(os.environ, {**self.CHATWOOT_ENV, "CHATWOOT_ASSIGNMENT_MODE": "automatic"}, clear=True):
            self.assertIsNone(load_config().CHATWOOT_ASSIGNEE_ID)

    def test_api_inbox_secret_can_secure_webhook_without_account_webhook(self):
        env = {
            **self.CHATWOOT_ENV,
            "CHATWOOT_WEBHOOK_SECRET": "",
            "CHATWOOT_API_INBOX_WEBHOOK_SECRET": "api-inbox-secret",
            "CHATWOOT_ASSIGNMENT_MODE": "automatic",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            config = load_config()
            self.assertEqual(config.CHATWOOT_API_INBOX_WEBHOOK_SECRET, "api-inbox-secret")
            self.assertIsNone(config.CHATWOOT_ASSIGNEE_ID)

    def test_automatic_mode_retains_rollback_assignee(self):
        env = {**self.CHATWOOT_ENV, "CHATWOOT_ASSIGNMENT_MODE": " Automatic ", "CHATWOOT_ASSIGNEE_ID": "4"}
        with mock.patch.dict(os.environ, env, clear=True):
            config = load_config()
            self.assertEqual(config.CHATWOOT_ASSIGNMENT_MODE, "automatic")
            self.assertEqual(config.CHATWOOT_ASSIGNEE_ID, "4")

    def test_fixed_mode_requires_assignee(self):
        with mock.patch.dict(os.environ, {**self.CHATWOOT_ENV, "CHATWOOT_ASSIGNMENT_MODE": "fixed"}, clear=True):
            with self.assertRaisesRegex(ValueError, "required.*fixed"):
                load_config()

    def test_fixed_mode_accepts_positive_assignee(self):
        env = {**self.CHATWOOT_ENV, "CHATWOOT_ASSIGNMENT_MODE": "fixed", "CHATWOOT_ASSIGNEE_ID": "4"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_config().CHATWOOT_ASSIGNEE_ID, "4")

    def test_rejects_invalid_assignee_in_every_mode(self):
        for assignee in ("0", "-1", "agent-four"):
            env = {**self.CHATWOOT_ENV, "CHATWOOT_ASSIGNMENT_MODE": "automatic", "CHATWOOT_ASSIGNEE_ID": assignee}
            with self.subTest(assignee=assignee), mock.patch.dict(os.environ, env, clear=True):
                with self.assertRaisesRegex(ValueError, "positive integer"):
                    load_config()

    def test_missing_mode_preserves_legacy_fixed_assignee(self):
        env = {**self.CHATWOOT_ENV, "CHATWOOT_ASSIGNEE_ID": "4"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_config().CHATWOOT_ASSIGNMENT_MODE, "fixed")

    def test_missing_mode_without_assignee_defaults_to_automatic(self):
        with mock.patch.dict(os.environ, self.CHATWOOT_ENV, clear=True):
            self.assertEqual(load_config().CHATWOOT_ASSIGNMENT_MODE, "automatic")

    def test_blank_mode_uses_compatibility_default(self):
        env = {**self.CHATWOOT_ENV, "CHATWOOT_ASSIGNMENT_MODE": "", "CHATWOOT_ASSIGNEE_ID": "4"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_config().CHATWOOT_ASSIGNMENT_MODE, "fixed")

    def test_rejects_invalid_assignment_mode(self):
        env = {**self.CHATWOOT_ENV, "CHATWOOT_ASSIGNMENT_MODE": "round-robin"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "automatic.*fixed"):
                load_config()
