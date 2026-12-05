"""Deterministic checks for the text of an active customer conversation."""

import re
import unicodedata


_QUESTION = re.compile(r"¿[^?\n]{1,300}\?|(?<!\S)[^¿.!?\n]{1,300}\?")
_FRUSTRATION = re.compile(
    r"\b(?:otra vez lo mismo|ya (?:te|le|les) (?:dije|mande|envie|di)|"
    r"(?:me )?(?:preguntas|pregunta|preguntan) lo mismo|no me (?:respondes|responden|respondiste|respondio)|"
    r"(?:no|nunca) (?:contestaste|respondieron)(?:\s+mi pregunta)?|eso no (?:es lo que pedi|fue lo que pedi)|"
    r"me (?:sigues|sigue) preguntando|me estas confundiendo|esto (?:no tiene sentido|es frustrante))\b"
)
_CONFUSION = re.compile(r"\b(?:no (?:entiendo|entendi|comprendo)|no me queda claro|a que (?:te refieres|se refiere)|"
                        r"que (?:significa|quieres decir))\b")
_CORRECTION = re.compile(r"\b(?:te (?:corrijo|aclaro)|mejor (?:en|para|quiero|prefiero)|eso esta mal|"
                         r"el total (?:esta mal|no (?:da|cuadra))|no,? (?:era|es|son)\b)")
_HANDOFF = re.compile(r"\b(?:(?:quiero|quisiera|necesito|prefiero|me gustaria|puedo)\s+"
                      r"(?:hablar|comunicarme|contactar)\s+(?:con\s+)?(?:un[ao]?\s+)?"
                      r"|(?:pasame|comunicame)\s+(?:con\s+)?(?:un[ao]?\s+)?)(?:asesor(?:a)?|persona|humano|agente)\b")
_ACKNOWLEDGMENT = re.compile(r"^(?:gracias(?: por (?:aclararlo|decirmelo|senal[\w]+))?|tienes razon|"
                              r"entendi|me explique mal|comprendo|perdon|disculpa)\b")
_REQUEST = re.compile(r"^(?:(?:por favor )?(?:me (?:puedes |podrias )?(?:compartes?|das?|indicas?|dices?|"
                      r"envias?|pasas?|confirmas?)|puedes (?:compartirme|darme|indicarme|enviarme)|"
                      r"(?:cual|que|en que|a que) (?:es |son |se |esta |te |nos |cuentas )?))\b")
_DATA_FIELDS = (
    ("Nombre", r"\bnombre(?: completo| y apellido)?\b", "tu nombre completo"),
    ("Teléfono", r"\b(?:telefono|celular|numero de contacto)\b", "el teléfono de contacto"),
    ("Ciudad", r"\b(?:ciudad|municipio)\b", "la ciudad"),
    ("Barrio", r"\bbarrio\b", "el barrio"),
    ("Dirección", r"\bdireccion\b", "la dirección exacta"),
    ("Documento", r"\b(?:cedula|documento de identidad)\b", "tu cédula"),
    ("Email", r"\b(?:correo|email)\b", "tu correo"),
)
_OTHER_QUESTION = re.compile(r"\b(?:nuev[oa]|distint[oa]|correct[oa]|cantidad|unidades|producto|recoger|recogida|horario|hora|dia|fecha|pagar|pago|"
                             r"comprobante|torre|apartamento|conjunto|indicaciones)\b")
_VAGUE_REPLY = re.compile(r"^(?:necesito revisar las referencias del catalogo|"
                          r"voy a (?:revisar|validar) (?:las referencias|el catalogo))\b")
_JARGON_QUESTION = re.compile(r"\b(?:sku|referencia(?:s)? del catalogo|codigo(?:s)? de producto)\b")


def _fold(text):
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def conversational_messages(history):
    """Keep speaker boundaries and actual replies, with no file or delivery placeholders."""
    return [row for row in history if row.get("role") in {"user", "model", "asesor"}
            and (row.get("metadata") or {}).get("delivery_status") not in {"failed", "unknown", "cancelled", "canceled"}
            and (row.get("role") == "user" or not str(row.get("content") or "").startswith(
                ("[Archivo enviado:", "[Portafolio enviado:", "Te comparto el portafolio en fotos 💗")))]


def requests_human_support(text):
    normalized = _fold(text)
    return not re.match(r"^no (?:quiero|quisiera|necesito|prefiero)", normalized) and bool(
        _HANDOFF.search(normalized) or re.fullmatch(r"(?:un |una )?(?:asesor(?:a)?|humano|agente)(?: por favor)?", normalized)
    )


def friction_signal(text):
    normalized = _fold(text)
    if _FRUSTRATION.search(normalized):
        return "frustration"
    if _CONFUSION.search(normalized) or re.fullmatch(r"\s*[¿?]{1,5}\s*", str(text)):
        return "confusion"
    if _CORRECTION.search(normalized):
        return "correction"
    return ""


def contextual_question(text):
    """Offer a narrow clarification only when the last topic is recognizable."""
    normalized = _fold(text)
    if re.search(r"\b(?:total|cuanto|precio|cuesta|cobro)\b", normalized):
        return "¿La duda es el precio de los productos o el costo del domicilio?"
    if re.search(r"\b(?:domicilio|envio|entrega|direccion|barrio)\b", normalized):
        return "¿Quieres aclarar el costo del domicilio o cuándo podría llegar?"
    return "¿Qué parte de mi respuesta quieres que aclare?"


def review_conversation_reply(text, reply, history, known, *, allow_restatement=False):
    """Remove repeated questions and known-data requests while keeping new information."""
    turns = conversational_messages(history)
    if turns and turns[-1].get("role") == "user" and _fold(turns[-1].get("content")) == _fold(text):
        turns = turns[:-1]
    last = next((row for row in reversed(turns) if row.get("role") in {"model", "asesor"}), {})
    previous = str(last.get("content") or "")
    previous_question_set = {_fold(question) for question in _QUESTION.findall(previous)}
    signal = friction_signal(text)
    flags = {signal} if signal else set()
    answer = str(reply or "").strip()
    if _VAGUE_REPLY.search(_fold(answer)):
        answer = re.split(r"[.!]\s+|\n+", answer, maxsplit=1)[-1].strip()
        if _VAGUE_REPLY.search(_fold(answer)):
            answer = ""
        flags.add("vague_reply_removed")
    if not allow_restatement and previous and answer and _fold(previous) == _fold(answer) and len(_fold(answer)) > 12:
        answer = ""
        flags.add("repeated_reply_removed")

    def repair_question(match):
        question = match[0]
        normalized = _fold(question)
        if _JARGON_QUESTION.search(normalized):
            flags.add("vague_question_removed")
            return ""
        if _REQUEST.match(normalized) and not _OTHER_QUESTION.search(normalized):
            requested = [(field, label) for field, pattern, label in _DATA_FIELDS if re.search(pattern, normalized)]
            missing = [label for field, label in requested if not known.get(field)]
            if len(missing) != len(requested):
                flags.add("known_fact_request_removed")
                if not missing:
                    return ""
                phrase = " y ".join(filter(None, (", ".join(missing[:-1]), missing[-1])))
                return f"¿Me compartes {phrase}?"
        if normalized in previous_question_set:
            flags.add("repeated_question_removed")
            return ""
        return question

    answer = re.sub(r"[ \t]{2,}", " ", _QUESTION.sub(repair_question, answer)).strip()
    if answer and signal and not _ACKNOWLEDGMENT.match(_fold(answer)):
        answer = f"Gracias por aclararlo. {answer}" if signal != "confusion" else f"Me expliqué mal. {answer}"
    return answer, tuple(sorted(flags))
