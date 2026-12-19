"""The app file (apps/<name>/app.toml): the only description of a real application that the shared code uses."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from dupe.contracts import Action
from dupe.probe.postgres import TableScope
from dupe.symbols import SYMBOL, dig
from dupe.traces.canonical import IdFormat


class AppFileError(ValueError):
    """The app file is wrong; the message says where."""


def kind_of(placeholder: str) -> str:
    """{task_2} is a second entity of the kind "task" in the same request."""
    return placeholder[:-2] if placeholder.endswith("_2") else placeholder


class Literal(str):
    """An ID written out in a request instead of a symbol, such as one that does not exist."""


def made_up(real_id: str) -> Literal:
    """An ID of the same form as `real_id` that does not exist."""
    if real_id.isdigit():
        return Literal(int(real_id) + 900_000)
    cut = max(len(real_id) - 10, len(real_id) // 2)
    return Literal(real_id[:cut] + re.sub(r"[0-9A-Za-z]", "0", real_id[cut:]))


@dataclass(frozen=True)
class Operation:
    """One kind of request. Placeholders name an entity kind ({order}) or a value list ({amount})."""

    name: str
    method: str
    path: str
    body: Any = None
    actor: str = "admin"
    creates: dict[str, str] | None = None  # {"entity": kind, "symbol": prefix, "path": where the new ID is}
    numbers: bool = False  # a made-up numeric ID in the body is sent as a number
    entities: frozenset[str] = frozenset()  # which placeholders are filled with symbols; the others get plain values

    @property
    def placeholders(self) -> list[str]:
        found: list[str] = []

        def walk(v: Any) -> None:
            if isinstance(v, str):
                found.extend(p for p in SYMBOL.findall(v) if p not in found)
            elif isinstance(v, dict):
                for x in v.values():
                    walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)

        walk(self.path)
        walk(self.body)
        return found

    @property
    def lists(self) -> list[str]:
        """Where the body has a list, as dotted paths."""
        found: list[str] = []

        def walk(v: Any, path: str) -> None:
            if isinstance(v, list):
                found.append(path)
            elif isinstance(v, dict):
                for k, x in v.items():
                    walk(x, f"{path}.{k}" if path else k)

        walk(self.body, "")
        return found

    def action(self, choice: dict[str, Any], new_symbol: str | None = None, empty: str = "",
               second: dict[str, Any] | None = None) -> Action:
        """`choice` maps each placeholder to a symbol or Literal (entities) or a plain value (values). `empty` names a list
        of the body to send empty. `second` is another choice: every list of the body then has two entries."""
        def one(name: str, choice: dict[str, Any]) -> Any:
            v = choice[name]
            return str(v) if isinstance(v, Literal) else "{%s}" % v if kind_of(name) in self.entities else v

        def fill(v: Any, path: str = "", choice: dict[str, Any] = choice) -> Any:
            if isinstance(v, str):
                whole = SYMBOL.fullmatch(v)
                if whole:
                    v = one(whole.group(1), choice)
                    if path and self.numbers and isinstance(choice[whole.group(1)], Literal) and v.isdigit():
                        return int(v)
                    return v  # keep numbers and true/false as they are
                return SYMBOL.sub(lambda m: str(one(m.group(1), choice)), v)
            if isinstance(v, dict):
                return {k: fill(x, f"{path}.{k}" if path else k, choice) for k, x in v.items()}
            if isinstance(v, list):
                if path and path == empty:
                    return []
                return [fill(x, path + "[]", c) for c in ((choice, second) if second else (choice,)) for x in v]
            return v

        bind = {new_symbol: self.creates["path"]} if self.creates and new_symbol else {}
        return Action(method=self.method, path=fill(self.path), body=fill(self.body), actor=self.actor, bind=bind,
                      label=self.name)


@dataclass(frozen=True)
class AppSpec:
    name: str
    version: str
    root: Path
    http: dict[str, Any]
    database: dict[str, Any]
    auth: dict[str, dict[str, Any]]
    ids: IdFormat
    tables: dict[str, TableScope]
    operations: dict[str, Operation] = field(default_factory=dict)
    entities: dict[str, list[str]] = field(default_factory=dict)
    values: dict[str, list[Any]] = field(default_factory=dict)
    error_type: str = "type"  # dotted path to the error category in a failed response ("" = the app sends none)
    error_message: str = "message"  # dotted path to the error text
    time_fields: tuple[str, ...] = ()  # response fields that hold a time as a number
    facts: dict[str, dict[str, str]] = field(default_factory=dict)  # name -> {"path": GET path, "value": where in the answer, "each": table}; see ask_fact

    def error_of(self, body: Any) -> tuple[str | None, Any]:
        """(category, text) of a failed response; None for what is not there."""
        def at(path: str) -> Any:
            try:
                return dig(body, path) if path else None
            except (KeyError, IndexError, TypeError, ValueError):
                return None
        kind = at(self.error_type)
        return (None if kind is None else str(kind)), at(self.error_message)

    @property
    def seeds_dir(self) -> Path:
        return Path(os.environ.get("DUPE_SEEDS_DIR") or self.root / "seeds")

    def setting(self, key: str, default: str) -> str:
        """An environment override such as DUPE_MEDUSA_URL, else the value from the app file."""
        return os.environ.get(f"DUPE_{self.name.upper().replace('-', '_')}_{key}", default)


def _check(spec: AppSpec) -> None:
    for table, ts in spec.tables.items():
        for col in (*ts.key, *ts.latest_version_of):
            if col not in ts.columns:
                raise AppFileError(f"tables.{table}: key column {col!r} is not in columns")
    for op in spec.operations.values():
        for p in op.placeholders:
            if kind_of(p) not in spec.entities and p not in spec.values:
                raise AppFileError(f"operation {op.name}: {{{p}}} is neither in [entities] nor in [values]")
        if op.creates and op.creates.get("entity") not in spec.entities:
            raise AppFileError(f"operation {op.name}: creates unknown entity {op.creates.get('entity')!r}")
        if op.actor not in spec.auth and op.actor != "anonymous":
            raise AppFileError(f"operation {op.name}: unknown actor {op.actor!r}")


def parse_app(text: str, root: Path) -> AppSpec:
    try:
        d = tomllib.loads(text)
        ids = d.get("ids", {})
        tables = {t: TableScope(tuple(v["columns"]), tuple(v.get("key", ("id",))), tuple(v.get("latest_version_of", ())))
                  for t, v in d["tables"].items()}
        ops: dict[str, Operation] = {}
        for o in d.get("operations", []):
            if o["name"] in ops:
                raise AppFileError(f"operation {o['name']} is listed twice")
            method = o.get("method", "POST")
            ops[o["name"]] = Operation(o["name"], method, o["path"], o.get("body", None if method == "GET" else {}),
                                       o.get("actor", "admin"), o.get("creates"), bool(ids.get("numbers_in_body", False)), frozenset(d.get("entities", {})))
        spec = AppSpec(name=d["name"], version=d["version"], root=root, http=d["http"], database=d["database"],
                       auth=d.get("auth", {}), ids=IdFormat(ids.get("pattern"), ids.get("style", "serial"), bool(ids.get("numbers_in_body", False))), tables=tables,
                       operations=ops, entities=d.get("entities", {}), values=d.get("values", {}),
                       error_type=d.get("errors", {}).get("type", "type"),
                       error_message=d.get("errors", {}).get("message", "message"),
                       time_fields=tuple(d.get("responses", {}).get("time_fields", ())), facts=d.get("facts", {}))
    except KeyError as e:
        raise AppFileError(f"{root / 'app.toml'}: missing {e}") from None
    except (tomllib.TOMLDecodeError, re.error) as e:
        raise AppFileError(f"{root / 'app.toml'}: {e}") from None
    _check(spec)
    return spec


def apps_dir() -> Path:
    if os.environ.get("DUPE_APPS_DIR"):
        return Path(os.environ["DUPE_APPS_DIR"])
    local = Path("apps")
    return local if local.is_dir() else Path(__file__).resolve().parents[2] / "apps"


@lru_cache
def _load(path: Path) -> AppSpec:
    if not path.is_file():
        raise AppFileError(f"no app file at {path}")
    return parse_app(path.read_text(encoding="utf-8"), path.parent)


def load_app(name: str) -> AppSpec:
    return _load(apps_dir() / name / "app.toml")
