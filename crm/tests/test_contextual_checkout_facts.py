from crm_service.checkout_facts import checkout_data_with_facts, contextual_checkout_facts


def test_separate_replies_are_linked_to_the_verified_human_request():
    rows = [
        {"id": 1, "role": "model", "content": "¿Prefieres pagar por transferencia o en efectivo contraentrega?"},
        {"id": 2, "role": "user", "content": "Efectivo"},
        {"id": 3, "role": "asesor", "content": "¿Me regalas tu nombre, dirección y teléfono?",
         "metadata": {"delivery_status": "read"}},
        {"id": 4, "role": "user", "content": "Paula"},
        {"id": 5, "role": "user", "content": "Cra 11 # 3-10"},
        {"id": 6, "role": "user", "content": "3000000100"},
        {"id": 7, "role": "system", "content": "RESOLVED: CRM case closed; AI control restored."},
    ]
    facts = contextual_checkout_facts(rows)
    saved = checkout_data_with_facts({"Ciudad": "Cali"}, facts)
    assert saved["Pago"] == "efectivo contraentrega"
    assert saved["Nombre"] == "Paula" and saved["Dirección"] == "Cra 11 # 3-10"
    assert saved["Teléfono"] == "3000000100" and saved["Ciudad"] == "Cali"
    assert checkout_data_with_facts(saved, facts) == saved


def test_unconfirmed_outbound_cannot_turn_plain_chat_into_checkout_data():
    rows = [
        {"id": 1, "role": "asesor", "content": "¿Me compartes tu nombre y teléfono?",
         "metadata": {"delivery_status": "failed"}},
        {"id": 2, "role": "user", "content": "Andrea"},
        {"id": 3, "role": "user", "content": "3000000100"},
    ]
    assert contextual_checkout_facts(rows) == {}
