"""Fail the release when a merge leaves unresolved runtime bindings in the bot."""

import builtins
import symtable
from pathlib import Path


def unresolved_globals(path: Path) -> list[str]:
    module = symtable.symtable(path.read_text(encoding="utf-8"), str(path), "exec")
    known = set(vars(builtins)) | {"__file__", "__name__"}
    known.update(symbol.get_name() for symbol in module.get_symbols()
                 if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace())
    pending, missing = [module], set()
    while pending:
        scope = pending.pop()
        pending.extend(scope.get_children())
        for symbol in scope.get_symbols():
            if symbol.is_global() and symbol.is_referenced() and symbol.get_name() not in known:
                missing.add(f"{path.name}:{scope.get_lineno()}: {symbol.get_name()}")
    return sorted(missing)


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    errors = unresolved_globals(root / "bot.py")
    if errors:
        raise SystemExit("Undefined bot names:\n" + "\n".join(errors))
