from datetime import datetime
from pathlib import Path

import pytest

from black_week import COLOMBIA
from price_catalog import contains_price, price_catalog_reply, static_sales_catalog
from test_bot_audit_contract import routed_bot
from velvet_pricing import quote_velvet_checkout


def instruction(business):
    return (Path(__file__).resolve().parents[1] / "src" / "clients" / business / "system_instruction.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("routed_bot", ["tanaka", "velvet", "briosos"], indirect=True)
def test_live_entry_point_rejects_an_unverified_model_price_and_reminder(routed_bot):
    route, _ = routed_bot
    turn = route("¿Me confirmas lo de la presentación que te pregunté?", {
        "response": "Esa presentación cuesta $7.777 COP por unidad.",
        "follow_up_message": "¿Te aparto la de 7.777?",
    })
    assert not contains_price(turn.response)
    assert turn.follow_up_message == ""


@pytest.mark.parametrize("routed_bot,question,current,old", [
    ("tanaka", "¿Precio del Combo Sin Dietas y Sin Culpas?", "$97.000", "$98.000"),
    ("velvet", "¿Cuánto vale la Red Velvet?", "$68.000", "$65.000"),
], indirect=["routed_bot"])
def test_customer_price_list_uses_the_table_and_never_attaches_the_old_catalog(routed_bot, question, current, old):
    route, _ = routed_bot
    turn = route(question, {"response": f"Está a {old}.", "requested_files": ["catalogo_tanaka", "catalogo_tortas"]})
    assert current in turn.response and old not in turn.response
    assert not turn.requested_files


def test_velvet_checkout_and_listing_match_after_an_editor_price_change():
    source = instruction("velvet").replace("| $68.000 |", "| $69.000 |", 1)
    selection = "Quiero una torta Red Velvet con queso crema de 10 porciones"
    draft = {"items": [{"product": "Torta Red Velvet con queso crema 10 porciones", "packs": 1, "evidence": selection}],
             "destination": "Recogida"}
    quote, _ = quote_velvet_checkout(draft, source, f"{selection}\nPrefiero recoger", datetime(2026, 12, 21, tzinfo=COLOMBIA))
    assert quote.amount_cop == 69000
    listing = price_catalog_reply("velvet", source, "¿Precio de la Red Velvet?")
    assert "$69.000" in listing and "$68.000" not in listing


def test_velvet_keeps_approved_wholesale_scales_and_technical_files():
    listing = price_catalog_reply("velvet", instruction("velvet"), "Catálogo de mochis al por mayor")
    assert all(value in listing for value in ("$22.500", "$3.500", "$2.900"))
    assert static_sales_catalog("velvet", "catalogo_tortas")
    assert static_sales_catalog("tanaka", "catalogo_arepas_1")
    assert not static_sales_catalog("tanaka", "catalogo_ingredientes_tanaka")
    assert not contains_price("Brownie de 120 g y yogur de 1.000 g")
