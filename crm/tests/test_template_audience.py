from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from crm_service.central_admin import create_admin_router
from crm_service.security import Actor


def api(*, admin=True, synchronized=True):
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)
    session = Mock()
    session.scalar.return_value = True
    session.execute.return_value = [
        ("573000000001", None, None),
        ("+57 300 000 0001", "granted", now),
        ("573000000002", "denied", now),
        ("00573000000002", "granted", now),
        ("573000000003", None, None),
        ("573000000004", "revoked", now),
        ("CO.12345678", None, None),
        ("3000000003", None, None),
    ]
    settings = SimpleNamespace(
        businesses={"tanaka": SimpleNamespace(channel_id="1234")},
        promotion_consent_businesses=("tanaka",) if synchronized else (),
    )
    app = FastAPI()
    app.include_router(create_admin_router(
        settings, lambda: Actor("synthetic", ("tanaka",), is_admin=admin), lambda: session,
    ))
    return TestClient(app), session


def test_meta_audience_filters_deduplicate_and_count_the_download():
    client, session = api()
    for audience, contacts in (
        ("granted", ["+573000000001"]),
        ("unknown", ["+573000000003"]),
        ("both", ["+573000000001", "+573000000003"]),
        ("all", ["+573000000001", "+573000000003"]),
    ):
        response = client.get("/v1/admin/template-audience", params={"business_id": "tanaka", "audience": audience})
        assert response.status_code == 200
        assert response.text == "\n".join(["phone_plain", *contacts, ""])
        assert response.headers["X-Contact-Count"] == str(len(contacts))
        assert response.headers["Cache-Control"] == "no-store, private"
        selected = "both" if audience == "all" else audience
        assert response.headers["Content-Disposition"] == f'attachment; filename="meta-tanaka-{selected}.csv"'
    query = session.execute.call_args.args[0].compile()
    assert list(query.params.values()).count("tanaka") == 2
    assert "1234" in query.params.values()


def test_audience_access_and_unsynchronized_consent_fail_before_reading_contacts():
    url = "/v1/admin/template-audience"
    for admin, business_id in ((False, "tanaka"), (True, "velvet")):
        client, session = api(admin=admin)
        result = client.get(url, params={"business_id": business_id, "audience": "all"})
        assert result.status_code == 403
        session.execute.assert_not_called()
    client, session = api(synchronized=False)
    for audience in ("granted", "unknown", "both", "all"):
        assert client.get(url, params={"business_id": "tanaka", "audience": audience}).status_code == 409
    assert client.get(url, params={"business_id": "tanaka", "audience": "denied"}).status_code == 422
    session.execute.assert_not_called()
