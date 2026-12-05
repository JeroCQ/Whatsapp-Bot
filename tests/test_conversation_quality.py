import unittest

from conversation_quality import conversational_messages, requests_human_support, review_conversation_reply


class ConversationQualityTests(unittest.TestCase):
    def test_corrects_a_repeated_request_for_location_without_losing_the_answer(self):
        history = [{"role": "model", "content": "¿En qué barrio necesitas el domicilio?"}]
        reply, flags = review_conversation_reply(
            "Ya te dije que es Valle de Lili", "El domicilio vale $10.000. ¿En qué barrio estás?",
            history, {"Barrio": "Valle de Lili"},
        )
        self.assertEqual(reply, "Gracias por aclararlo. El domicilio vale $10.000.")
        self.assertIn("known_fact_request_removed", flags)

    def test_keeps_only_the_missing_part_of_a_checkout_question(self):
        reply, _ = review_conversation_reply(
            "Seguimos", "¿Me compartes nombre, teléfono, barrio y dirección?", [],
            {"Nombre": True, "Teléfono": True, "Barrio": True},
        )
        self.assertEqual(reply, "¿Me compartes la dirección exacta?")
        reply, _ = review_conversation_reply(
            "Es otro domicilio", "¿Cuál es tu nueva dirección?", [], {"Dirección": True},
        )
        self.assertEqual(reply, "¿Cuál es tu nueva dirección?")

    def test_explains_confusion_with_the_specific_difference(self):
        history = [{"role": "model", "content": "¿Me confirmas la presentación?"}]
        reply, flags = review_conversation_reply(
            "No entiendo qué significa", "La caja trae seis unidades. ¿Me confirmas la presentación?", history, {},
        )
        self.assertEqual(reply, "Me expliqué mal. La caja trae seis unidades.")
        self.assertIn("repeated_question_removed", flags)

    def test_removes_catalog_jargon_and_preserves_a_real_question(self):
        reply, flags = review_conversation_reply(
            "Quiero las arepas", "¿Me confirmas el código de producto? ¿Con queso o sin queso?", [], {},
        )
        self.assertEqual(reply, "¿Con queso o sin queso?")
        self.assertIn("vague_question_removed", flags)

    def test_preserves_an_explicitly_requested_validated_total(self):
        total = "Total: $76.000 COP"
        history = [{"role": "asesor", "content": total}]
        self.assertEqual(review_conversation_reply("¿Cuánto es?", total, history, {})[0], "")
        self.assertEqual(review_conversation_reply("¿Cuánto es?", total, history, {}, allow_restatement=True)[0], total)

    def test_history_respects_authors_and_ignores_transport_events(self):
        real = [{"role": "asesor", "content": "La sede abre el sábado."}, {"role": "user", "content": "Gracias"}]
        messages = [real[0], {"role": "system", "content": "ERROR"},
                    {"role": "model", "content": "[Archivo enviado: catalogo]"},
                    {"role": "asesor", "content": "Otro horario", "metadata": {"delivery_status": "unknown"}}, real[1]]
        self.assertEqual(conversational_messages(messages), real)
        self.assertTrue(requests_human_support("Pásame con una asesora, por favor"))
        self.assertFalse(requests_human_support("No quiero hablar con una asesora"))
