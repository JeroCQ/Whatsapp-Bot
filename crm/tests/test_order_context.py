from crm_service.order_context import project_current_order


def message(identifier, role, content, *, delivery=None, source=None):
    return {"id": identifier, "role": role, "content": content,
            "created_at": f"2026-12-04T19:{identifier:02}:00+00:00",
            "delivery_status": delivery, "metadata": {"source": source}}


def test_tanaka_quote_uses_earlier_pack_size_and_ignores_unaccepted_quote():
    transcript = [
        message(1, "model", "Me refiero al empaque. Ya tengo claro que quieres 1 Red Velvet y 1 paquete de 10 almojábanas. Voy a calcular el total."),
        message(2, "user", "[Imagen]"),
        message(3, "asesor", "un Red Velvet $23.000\nun paquete de Almojábanas saludables $28.500\n\nsubtotal 51.500\ndomicilo $9.000\ntotal a pagar $60.500\n\n[detalle de pago]", delivery="read"),
        message(4, "asesor", "1 Brownie $23.000\nTotal $23.000", delivery="failed"),
        message(5, "system", "RESOLVED: CRM case closed; AI control restored."),
    ]
    order = project_current_order(transcript, None, {"status": "pending", "source_message_id": 2})

    assert order["status"] == "needs_review"
    assert order["summary"].splitlines() == [
        "un Red Velvet — $23.000",
        "un paquete de Almojábanas saludables (10 unidades por paquete) — $28.500",
        "Subtotal — $51.500",
        "Domicilio — $9.000",
        "Total cotizado — $60.500",
        "Comprobante pendiente de verificación",
    ]
    assert order["evidence_ids"] == [1, 2, 3]


def test_velvet_quote_keeps_delivery_estimate_separate_and_legacy_review_pending():
    transcript = [
        message(1, "model", """Aquí tienes el detalle de tu pedido
- 1 Caja de mochis x 12 unidades (surtida, 2 de cada sabor): $37.500 COP
- Domicilio en Cali: estimado entre $5.000 y $10.000 COP (se paga directamente al repartidor al recibir)

Total a transferir: $37.500 COP
"""),
        message(2, "system", "HANDOFF: comprobante pendiente de validación", source="crm_handoff"),
    ]
    order = project_current_order(transcript, None, None)

    assert order["status"] == "needs_review"
    assert "12 unidades (surtida, 2 de cada sabor) — $37.500" in order["summary"]
    assert "Domicilio estimado — $5.000–$10.000, al repartidor al recibir" in order["summary"]
    assert "Total cotizado — $37.500" in order["summary"]


def test_actual_order_close_does_not_show_previous_cart():
    transcript = [message(1, "model", "Ya tengo claro que quieres 2 brownies"),
                  message(2, "user", "Ya recibí el pedido")]

    order = project_current_order(transcript, None, None)

    assert order["status"] == "closed"
    assert order["summary"] == ""


def test_visual_selection_projects_existing_chat_without_writing_or_assuming_payment():
    photo = message(1, "user", "[Archivo/image] 2 de estos")
    photo["metadata"]["photo_triage"] = {
        "kind": "known_product", "product_name": "Pan de Yuca Fit con Cúrcuma y Chía x 10 und",
    }
    handoff = message(2, "system", "HANDOFF: solicitud explícita de asesor")
    result = project_current_order([photo, handoff], None, None)

    assert result["summary"] == "2 × Pan de Yuca Fit con Cúrcuma y Chía x 10 und"
    assert result["status"] == "in_progress"
    assert result["next_step"] == "Confirmar modalidad de entrega y liquidar el pedido."
    assert result["evidence_ids"] == [1]

    quote = message(3, "model", "2 × Pan de Yuca Fit $50.000\nTotal a pagar: $50.000")
    assert project_current_order([photo, handoff, quote], None, None)["status"] == "awaiting_payment"
    assert project_current_order([photo, message(3, "user", "Cancela mi pedido")], None, None)["summary"] == ""
