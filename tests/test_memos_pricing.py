from memos_pricing import quote_memos


def test_approved_memos_rates_and_fulfillment_gate():
    local = quote_memos("Quiero 12 kilos de queso costeño y 4 kg de cuajada a domicilio en Cali")
    assert local.purchase_type == "mayorista"
    assert local.subtotal_cop == local.total_cop == 303200
    assert local.delivery == "free" and local.payable
    assert local.items == [
        {"product": "Costeño (1 kilo)", "packs": 12, "unit_cop": 21000},
        {"product": "Cuajada (1 kilo)", "packs": 4, "unit_cop": 12800},
    ]

    retail = quote_memos("Quiero 12 kilos de costeño a domicilio en Cali")
    assert retail.purchase_type == "detal"
    assert retail.subtotal_cop == retail.total_cop == 300000
    assert retail.items[0]["unit_cop"] == 25000

    regional = quote_memos("¿Cuánto queda a domicilio en Yumbo?", historical_customer_text="Quiero 15 kilos de costeño")
    assert regional.subtotal_cop == 315000 and regional.delivery == "yango"
    assert not regional.payable and "Yango" in regional.reply
    regional_free = quote_memos("Quiero 20 kilos de costeño a domicilio en Yumbo")
    assert regional_free.delivery == "free" and regional_free.total_cop == 420000
    city_reply = quote_memos("Yumbo", historical_customer_text="Quiero 20 kilos de costeño a domicilio")
    assert city_reply.destination == "Yumbo" and city_reply.total_cop == 420000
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
