# Chatty: WhatsApp Sales and Support

A conversational AI assistant for businesses on WhatsApp. It answers catalog questions, handles voice messages and follow-ups, and hands conversations to a human operator when needed.

**Deployed for multiple businesses.** I built the FastAPI and WhatsApp Business API integration, catalog workflows, and human handoff, and supported the system after launch.

[Example conversations](docs/PORTFOLIO_DEMO.md) · [Backend entry point](main.py) · [Catalog tests](tests/test_business_catalog_selection.py) · [Handoff tests](tests/test_chatwoot_integration.py)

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

For a focused local check of catalog selection and operator integration, start in a clean Python environment:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q tests/test_business_catalog_selection.py tests/test_chatwoot_integration.py
```

The [walkthrough](docs/PORTFOLIO_DEMO.md) uses fictional data and is separate from live systems. The default branch is the public backend reference; individual deployments may run different revisions.

## Deployment documentation

Use the [new-business setup guide](docs/NEW_BUSINESS_SETUP.md) for a fresh deployment. For an existing installation, use the [existing-brand upgrade](supabase/upgrade_existing_brand.sql) and the runbook for the branch in service.
