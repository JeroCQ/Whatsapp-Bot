import hashlib
import json
import re
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, Field

from follow_up_policy import parse_timestamp


PaymentMethod = Literal["transfer", "bold", "bancolombia", "nequi", "daviplata", "link", "cash", "card"]


class CheckoutIntent(BaseModel):
    action: Literal["destination", "amount", "quote", "reported", "status", "select_method"] = Field(
        description="Current customer intent, interpreted in context. Destination includes asking where to transfer, asking for an account or saying payment details never arrived. Reported means the customer says a payment was made, independently of verification.",
    )
    method: PaymentMethod | None = Field(
        default=None, description="Customer's selected method, if known. A generic request for an account uses transfer. Choose a named alternative only if the customer requests it or already selected it.",
    )
    cart_unchanged: bool = Field(
        default=False, description="True only when the current request and all later customer turns leave the saved items, quantities, fulfillment and destination unchanged. Set false if they change any of them or the evidence is unclear.",
    )


def payment_destination(instruction: str, method: PaymentMethod | None) -> tuple[str, str] | None:
    """Read the current business's approved destination from its managed instruction."""
    bold = re.search(r"\*\*(@bold[0-9A-Za-z_]+)\*\*", instruction, re.I)
    if method in {None, "transfer", "bold"} and bold:
        return "bold", f"Puedes transferir a nuestra llave Bold {bold[1]}."
    if method == "bancolombia" or (method in {None, "transfer"} and not bold):
        account = re.search(
            r"Cuenta de Ahorros Bancolombia\s+(?:\*\*)?([0-9][0-9.-]{6,}[0-9])\*\*"
            r"(?:, a nombre de \*\*([^*\n]+)\*\*)?",
            instruction, re.I,
        )
        if account:
            holder = f", a nombre de {account[2]}" if account[2] else ""
            return "bancolombia", f"Puedes transferir a nuestra cuenta de ahorros Bancolombia {account[1]}{holder}."
    if method in {"nequi", "daviplata"}:
        account = re.search(rf"\*\*{method}\s+([0-9][0-9 .-]{{6,}}[0-9])\*\*", instruction, re.I)
        if account:
            label = "Nequi" if method == "nequi" else "Daviplata"
            return method, f"Puedes transferir a nuestro {label} {account[1]}."
    return None


def verified_total(quote: str | None) -> int | None:
    # With freight collected on arrival, only the product amount is payable now.
    if not quote:
        return None
    total = re.search(r"^Productos — \$([\d.]+) a pagar ahora\.", quote, re.M)
    if not total:
        total = re.search(r"^Total: \$([\d.]+) COP$", quote, re.M)
    return int(total[1].replace(".", "")) if total else None


def checkout_identity(snapshot: dict, total: int) -> str:
    order = {key: snapshot.get(key) for key in ("items", "destination", "delivery_on_receipt", "anchor_id")}
    return hashlib.sha256(json.dumps([order, total], sort_keys=True).encode()).hexdigest()[:32]


def scoped_memo_evidence(history: list[dict], excerpts: list[str]) -> str:
    """Recover literal customer selections, retaining the actual recent turns' order."""
    if not excerpts or any(not isinstance(value, str) or not value.strip() for value in excerpts):
        return ""
    selected = {" ".join(value.casefold().split()) for value in excerpts[:10]}
    messages = [str(row.get("content") or "") for row in history if row.get("role") == "user"]
    actual = {" ".join(value.casefold().split()): index for index, value in enumerate(messages) if value.strip()}
    if not selected.issubset(actual):
        return ""
    return "\n".join(messages[actual[value]] for value in sorted(selected, key=actual.get))


def current_catalog_quote(saved: dict, instruction: str, history: list[dict], now) -> dict | None:
    if not isinstance(saved, dict) or saved.get("tariff") != hashlib.sha256(instruction.encode()).hexdigest():
        return None
    anchor = next((row for row in history if row.get("role") == "user" and row.get("id") == saved.get("anchor_id")), None)
    observed = parse_timestamp(anchor.get("created_at")) if anchor else None
    if not observed or not observed <= now < observed + timedelta(hours=24):
        return None
    expires = parse_timestamp(saved.get("expires_at"))
    return saved if not expires or now < expires else None


def catalog_quote_snapshot(items, destination, amount, quote, instruction, history, previous, *, expires_at=None):
    """Tie even an identical later order to its own original customer activity."""
    anchor = next((row for row in reversed(history) if row.get("role") == "user" and type(row.get("id")) is int), None)
    if not anchor or not items or not destination or type(amount) is not int or amount <= 0:
        return None
    snapshot = {
        "items": items, "destination": destination, "amount_cop": amount, "quote": quote,
        "anchor_id": anchor["id"], "tariff": hashlib.sha256(instruction.encode()).hexdigest(),
        "expires_at": expires_at.isoformat() if expires_at else None,
    }
    if previous and all(snapshot[key] == previous.get(key) for key in ("items", "destination", "amount_cop", "tariff", "expires_at")):
        snapshot["anchor_id"] = previous["anchor_id"]
    return snapshot
