from functools import partial
from pathlib import Path

import pytest

from memos_pricing import quote_memos as quote, wholesale_tariff


INSTRUCTION = (Path(__file__).resolve().parents[1] / "src/clients/memos/system_instruction.txt").read_text(encoding="utf-8")
quote_memos = partial(quote, instruction=INSTRUCTION)


def test_approved_memos_rates_and_fulfillment_gate():
    local = quote_memos("Quiero 12 kilos de queso costeño y 4 kg de cuajada a domicilio en Cali")
    assert local.purchase_type == "mayorista"
    assert local.subtotal_cop == local.total_cop == 384000
    assert local.delivery == "free" and local.payable
    assert local.items == [
        {"product": "Costeño (1 kilo)", "packs": 12, "unit_cop": 27000},
        {"product": "Cuajada (1 kilo)", "packs": 4, "unit_cop": 15000},
    ]

    retail = quote_memos("Quiero 11 kilos de costeño para recoger")
    assert retail.purchase_type == "detal"
    assert retail.subtotal_cop == retail.total_cop == 275000
    assert retail.items[0]["unit_cop"] == 25000

    regional = quote_memos("¿Cuánto queda a domicilio en Yumbo?", historical_customer_text="Quiero 14 kilos de costeño")
    assert regional.subtotal_cop == 378000 and regional.delivery == "yango"
    assert not regional.payable and "Yango" in regional.reply
    regional_free = quote_memos("Quiero 20 kilos de costeño a domicilio en Yumbo")
    assert regional_free.delivery == "free" and regional_free.total_cop == 540000
    city_reply = quote_memos("Yumbo", historical_customer_text="Quiero 20 kilos de costeño a domicilio")
    assert city_reply.destination == "Yumbo" and city_reply.total_cop == 540000
    count_reply = quote_memos("Serían 2 bloques", historical_customer_text="Quiero doble crema")
    assert count_reply.subtotal_cop == 102000 and not count_reply.payable
    assert quote_memos("2 kilos", historical_customer_text="Quiero 12 kilos de costeño") is None

    pickup = quote_memos("Lo recojo en bodega", historical_customer_text="Quiero 2.500 g de mozzarella tajado")
    assert pickup.payable and pickup.total_cop == 59000
    assert "antes de llegar" in pickup.reply and "timbre" in pickup.reply

    brands = quote_memos("Quiero 6 bloques de mozzarella por mayor")
    assert brands.subtotal_cop is None and not brands.payable
    assert all(price in brands.reply for price in ("$51.000", "$52.000", "$53.000"))
    redondo = quote_memos("Quiero 20 kilos de campesino redondo por mayor")
    assert redondo.subtotal_cop is None and "piezas" in redondo.reply
    assert quote_memos("Quiero 15 kilos de costeño y queso paipa") is None
    assert quote_memos("No quiero 15 kilos de costeño") is None
    assert quote_memos("Quita 2 kilos de cuajada") is None


def test_editor_wholesale_prices_drive_rates_and_payable_cart():
    draft = INSTRUCTION.replace("$27.000 por 1.000 g.", "$28000 por kilo.").replace(
        "$15.000 por 1.000 g.", "$16.000 por 1.000 g.")
    assert "$28.000" in quote("¿A cómo el Costeño al por mayor?", instruction=draft).reply
    assert "$16.000" in quote("¿Qué precio tiene la Cuajada al por mayor?", instruction=draft).reply
    order = quote("Quiero 12 kilos de costeño y 4 kg de cuajada para recoger", instruction=draft)
    assert order.total_cop == 400000
    assert [line["unit_cop"] for line in order.items] == [28000, 16000]


def test_incomplete_or_ambiguous_tariff_cannot_create_a_verified_total():
    draft = INSTRUCTION.replace("  * **Cuajada:** $15.000 por 1.000 g.", "")
    with pytest.raises(ValueError, match="cuajada"):
        wholesale_tariff(draft)
    assert quote("Quiero 12 kilos de costeño y 4 kg de cuajada para recoger", instruction=draft) is None
    duplicated = INSTRUCTION.replace("$27.000 por 1.000 g.", "$27.000 por 1.000 g.\n  * **Costeño:** $23.000 por kilo.")
    with pytest.raises(ValueError, match="más de una"):
        wholesale_tariff(duplicated)
