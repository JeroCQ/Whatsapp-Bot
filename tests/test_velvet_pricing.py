from datetime import datetime
from pathlib import Path

from black_week import COLOMBIA, END, START
from velvet_pricing import quote_velvet_checkout


def test_velvet_quote_uses_approved_cart_and_keeps_freight_separate():
    instruction = (Path(__file__).resolve().parents[1] / "src/clients/velvet/system_instruction.txt").read_text(encoding="utf-8")
    choice = "Quiero una caja de 12 mochis"
    order = {"items": [{"product": "Mochis caja por 12", "packs": 1, "evidence": choice}],
             "destination": "Cali", "black_week": True}
    delivery = f"{choice}\nDomicilio en Cali"

    ordinary, _ = quote_velvet_checkout(order, instruction, delivery, END, payment_link=True, campaign_context=True)
    assert ordinary.amount_cop == 51_250 and ordinary.destination == "Cali" and not ordinary.requires_review
    assert ordinary.items == [{"product": "Mochis caja por 12", "packs": 1, "unit_cop": 50_000}]
    assert "2 de cada sabor" in ordinary.text and "$5.000 y $10.000" in ordinary.text
    assert "Se paga al repartidor al recibir" in ordinary.text

    campaign, _ = quote_velvet_checkout(order, instruction, delivery + "\nQuiero la promo Black Week", START)
    assert campaign.amount_cop == 37_500
    unverified_campaign, _ = quote_velvet_checkout(order, instruction, delivery, START)
    assert unverified_campaign.amount_cop == 50_000

    changed_city, _ = quote_velvet_checkout(order, instruction, delivery + "\nAhora a Bogotá", END)
    local_coverage_unknown, _ = quote_velvet_checkout(order, instruction, delivery + "\nEstoy en Cali, domicilio en Jamundí", END)
    cancelled, _ = quote_velvet_checkout(order, instruction, delivery + "\nCancela mi pedido", END)
    assert changed_city is local_coverage_unknown is cancelled is None

    invented_quantity = {**order, "items": [{**order["items"][0], "packs": 2}]}
    assert quote_velvet_checkout(invented_quantity, instruction, delivery, END)[0] is None
    assert quote_velvet_checkout(order, instruction, f"No {choice.lower()}\nEntrega en Cali", END)[0] is None
    assert quote_velvet_checkout(order, instruction, f"No, {choice.lower()}\nEntrega en Cali", END)[0].amount_cop == 50_000

    cake_choice = "Quiero una torta Red Velvet personal"
    cake_order = {"items": [{"product": "TORTA DE RED VEVET PERSONAL", "packs": 1, "evidence": cake_choice}],
                  "destination": "Pance"}
    cake, _ = quote_velvet_checkout(cake_order, instruction, f"{cake_choice}\nEntrega en Pance", END, payment_link=True)
    assert cake.requires_review and cake.amount_cop is None and cake.destination == "Pance"
    assert "$16.000" in cake.text and "$30.000" in cake.text and "Recargo" not in cake.text

    baked_choice = "Quiero una torta Red Velvet Tres Leches de 10 porciones"
    pickup_order = {"items": [{"product": "Torta Red Velvet Tres Leches 10 porciones", "packs": 1, "evidence": baked_choice}],
                    "destination": "Recogida"}
    pickup, _ = quote_velvet_checkout(pickup_order, instruction, f"{baked_choice}\nPrefiero recoger", datetime(2026, 12, 8, tzinfo=COLOMBIA))
    assert pickup.amount_cop == 70_000 and not pickup.requires_review
