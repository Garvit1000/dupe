"""Symbols: short names for entities ("{o1}"), so one action sequence runs on any system whatever IDs it generates."""

from __future__ import annotations

import re
from typing import Any

SYMBOL = re.compile(r"\{([a-z][a-z0-9_]*)\}")


def substitute(value: Any, bindings: dict[str, str], numbers: bool = False) -> Any:
    """Replace "{sym}" placeholders in strings (recursively) with bound concrete values. With `numbers`, a string that is only
    a placeholder of a numeric ID becomes a number, as APIs with numeric IDs expect in a body."""
    if isinstance(value, str):
        def rep(m: re.Match[str]) -> str:
            if m.group(1) not in bindings:
                raise KeyError(f"unbound symbol {{{m.group(1)}}}")
            return bindings[m.group(1)]
        out = SYMBOL.sub(rep, value)
        return int(out) if numbers and out.isdigit() and SYMBOL.fullmatch(value) else out
    if isinstance(value, dict):
        return {k: substitute(v, bindings, numbers) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, bindings, numbers) for v in value]
    return value


def dig(body: Any, path: str) -> Any:
    """Follow a dotted path ("return.id", "items.0.id") into a JSON body."""
    cur = body
    for part in path.split("."):
        cur = cur[int(part)] if isinstance(cur, list) else cur[part]
    return cur


def bind_symbols(bindings: dict[str, str], bind: dict[str, str], body: Any) -> None:
    """Name values of a successful response. A path that is not in the response is skipped: the request itself worked, and
    using the name later fails as an unbound symbol."""
    for sym, path in bind.items():
        try:
            bindings[sym] = str(dig(body, path))
        except (KeyError, IndexError, TypeError, ValueError):
            continue
