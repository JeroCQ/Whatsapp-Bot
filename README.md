# Chatty: WhatsApp Sales and Support

[![Chatty backend checks](https://github.com/JeroCQ/Whatsapp-Bot/actions/workflows/backend-checks.yml/badge.svg?branch=main)](https://github.com/JeroCQ/Whatsapp-Bot/actions/workflows/backend-checks.yml)

A conversational AI assistant for businesses on WhatsApp. It answers catalog questions, handles voice messages and follow-ups, and hands conversations to a human operator when needed.

**Deployed for multiple businesses.** I built the FastAPI and WhatsApp Business API integration, catalog workflows, and human handoff, and supported the system after launch.

[Example conversations](docs/PORTFOLIO_DEMO.md) · [Failure-path test](tests/test_chatwoot_integration.py#L204-L238) · [Automated checks](https://github.com/JeroCQ/Whatsapp-Bot/actions/workflows/backend-checks.yml)

## Code walkthrough: what happens when catalog delivery fails?

1. **Make the failure visible to the shopper.** The [integration test](tests/test_chatwoot_integration.py#L204-L238) simulates a failed attachment. It checks that the shopper gets an honest message, the bot pauses, a human handoff is requested, and no automated follow-up is scheduled.
2. **Prevent duplicate handoffs.** The [handoff store](handoff_delivery.py#L49-L79) uses conditional updates to reserve work. [Recovery tests](tests/test_handoff_delivery.py) cover competing workers, bounded retry attempts, and interrupted creation.
3. **Treat uncertainty differently from failure.** If a worker stops after starting a handoff, the external conversation may already exist. That request is held for reconciliation instead of automatically retried. This trades immediate recovery for a lower risk of duplicate tickets.

Start with the test and handoff store above. [`main.py`](main.py) is the application entry point if you want to trace the full wiring.

## How it works

```mermaid
flowchart TD
    A[WhatsApp message] --> B[FastAPI webhook]
    B --> C[Redis and RQ background worker]
    C --> D[Gemini with business instructions and catalog context]
    C --> E[Supabase and PostgreSQL conversation state]
    D --> F[Reply through WhatsApp]
    C --> G[Chatwoot human handoff when needed]
```

- **Business context:** catalog files and instructions are configured per deployment, so the assistant can answer for the business it serves.
- **Operator intervention:** Chatwoot gives the team a way to handle conversations that need human judgment.
- **Deployment boundary:** each business has its own deployment and data. This is not a shared multi-tenant deployment.
- **Production support:** logs, conversation reviews, and regression tests support post-launch troubleshooting and improvements.

## Developer review

Run the same focused checks used in [GitHub Actions](.github/workflows/backend-checks.yml). The tests use fixtures and do not require production credentials:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q tests/test_business_catalog_selection.py tests/test_handoff_delivery.py tests/test_chatwoot_integration.py::test_catalog_delivery_failure_pauses_and_creates_explicit_handoff
```

The [walkthrough](docs/PORTFOLIO_DEMO.md) uses fictional data and is separate from live systems. The default branch is the public backend reference; individual deployments may run different revisions.

## Deployment documentation

Use the [new-business setup guide](docs/NEW_BUSINESS_SETUP.md) for a fresh deployment. For an existing installation, use the [existing-brand upgrade](supabase/upgrade_existing_brand.sql) and the runbook for the branch in service.
