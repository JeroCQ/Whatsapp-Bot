import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_chatwoot_integration import main


@pytest.mark.parametrize("business,product,amount", [
    ("tanaka", "combo sin dietas", "97.000"),
    ("velvet", "torta de red velvet 10 porciones", "68.000"),
    ("briosos", "", ""),
])
def test_current_published_prices_are_served_before_the_static_mount(monkeypatch, business, product, amount):
    path = Path(__file__).resolve().parents[1] / "src" / "clients" / business / "system_instruction.txt"
    monkeypatch.setattr(main.config, "BUSINESS_ID", business)
    monkeypatch.setattr(sys.modules["bot"], "SYSTEM_INSTRUCTION", path.read_text(encoding="utf-8"), raising=False)
    response = TestClient(main.app).get("/public/tarifario")
    assert response.status_code == 200
    rows = response.json()["items"]
    if product:
        assert any(row["product"].lower().startswith(product) and row["amount"] == amount for row in rows)
    else:
        assert rows == []
