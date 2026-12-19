"""What a written dupe may contain. It must compute its answers from the store's state, so it may not read files, reach the
network, look at symbols, or carry values copied from a store."""

from __future__ import annotations

import ast
import json
from typing import Any

from dupe.app import AppSpec

IMPORTS = {"__future__", "collections", "copy", "dataclasses", "datetime", "decimal", "functools", "itertools", "json", "math",
           "re", "typing", "dupe.plain", "dupe.replica.runtime"}
FORBIDDEN_NAMES = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "input", "breakpoint", "getattr",
                   "setattr", "delattr", "memoryview", "help", "dir", "exit", "quit", "print"}
FORBIDDEN_ATTRIBUTES = {"bindings": "use state, not symbols: the symbols only exist in recordings",
                        "seeds_dir": "read self.seed and self.state instead of files", "root": "no access to files",
                        "_files": "no access to files", "id_seed": "internal", "app_version": "internal",
                        **dict.fromkeys(("os", "sys", "codecs", "builtins", "modules", "open", "read_text", "read_bytes", "write_text"),
                                        "no access to files or the system")}
DUNDERS = {"__init__", "__name__", "__post_init__"}


def store_values(app: AppSpec, seeds: list[str]) -> set[str]:
    """Texts that belong to one store: names, emails, addresses, IDs. Words used as a status or column are not among them."""
    out: set[str] = set()

    def walk(v: Any, key: str = "") -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str) and len(v) >= 5 and (any(c in v for c in "@ :/") or any(c.isdigit() for c in v)):
            out.add(v)

    for s in seeds:
        for part in ("state", "facts"):
            f = app.seeds_dir / f"{s}.{part}.json"
            if f.is_file():
                d = json.loads(f.read_text())
                walk(list(d.get("reads", {}).values()) + [d.get("rows"), d.get("facts")] if part == "facts" else d)
    return out


def lint(source: str, app: AppSpec, seeds: list[str]) -> list[str]:
    """Problems, each with its line; an empty list means the file may be run."""
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [f"line {e.lineno}: {e.msg}"]
    values, out = store_values(app, seeds), []
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and n.body and isinstance(n.body[0], ast.Expr)}
    for n in ast.walk(tree):
        def bad(msg: str, n: ast.AST = n) -> None:
            out.append(f"line {getattr(n, 'lineno', '?')}: {msg}")

        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name not in IMPORTS:
                    bad(f"import of {a.name} is not allowed")
        elif isinstance(n, ast.ImportFrom):
            if n.level or n.module not in IMPORTS:
                bad(f"import from {n.module} is not allowed")
        elif isinstance(n, ast.Name) and n.id in FORBIDDEN_NAMES:
            bad(f"{n.id} is not allowed")
        elif isinstance(n, ast.Attribute):
            if n.attr.startswith("__") and n.attr not in DUNDERS:
                bad(f"{n.attr} is not allowed")
            elif n.attr in FORBIDDEN_ATTRIBUTES:
                bad(f".{n.attr}: {FORBIDDEN_ATTRIBUTES[n.attr]}")
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings:
            if app.ids.embedded.search(n.value):
                bad("a literal ID: take IDs from the state or the request")
            elif n.value in values:
                bad(f"{n.value[:40]!r} is a value of one store: read it from self.state or self.seed")
    return out
