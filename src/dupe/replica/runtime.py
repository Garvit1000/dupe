"""The shared base of every dupe. A dupe for one app subclasses Replica and writes only that app's rules.

The base handles: loading and resetting the seed state, symbols, routing, IDs, the clock, undoing a failed request, and
small helpers to read and change rows. It names no app; what it needs to know comes from the app file (apps/<name>/app.toml).

    class Shop(Replica):
        app_name = "shop"

        def routes(self):
            return [("POST", "/orders/{id}/cancel", self.cancel)]

        def cancel(self, order_id, body):
            order = self._get("orders", id=order_id)
            if order is None:
                raise Rejected(404, "not_found", f"Order {order_id} was not found")
            order["status"] = "canceled"
            return {"order": order}
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

from dupe.app import AppSpec, load_app
from dupe.contracts import Action, Observation, Response
from dupe.plain import copy_plain
from dupe.replica.ids import make_ids
from dupe.symbols import bind_symbols, substitute

Rows = list[dict[str, Any]]
Handler = Callable[..., Any]


class Rejected(Exception):
    """The app refuses the request. `keep=True` keeps what the request changed before failing (some apps really do that)."""

    def __init__(self, status: int, type_: str, message: str, keep: bool = False) -> None:
        super().__init__(message)
        self.status, self.type, self.message, self.keep = status, type_, message, keep


class Reply:
    """A successful answer with a status other than 200."""

    def __init__(self, status: int, body: Any = None) -> None:
        self.status, self.body = status, body


def compile_route(path: str) -> re.Pattern[str]:
    """"/orders/{id}/cancel" -> a pattern with one group per placeholder."""
    return re.compile("^" + "".join("([^/?]+)" if part.startswith("{") else re.escape(part)
                                    for part in re.split(r"(\{[a-z_]+\})", path)) + "$")


class Replica:
    """Implements the AppDriver protocol in memory."""

    app_name: str = ""
    uses_facts = False  # load <seed>.facts.json into self.seed at every reset
    undo_failed = True  # a rejected request leaves no trace, unless it was raised with keep=True

    def __init__(self, id_seed: int = 0) -> None:
        self.app: AppSpec = load_app(self.app_name)
        self.state: dict[str, Rows] = {}
        self.bindings: dict[str, str] = {}
        self.hidden: dict[str, Any] = {}  # facts the rules need that no watched table shows; undone and reset like state
        self.id_seed = id_seed  # takes effect at the next reset
        self._ids: Any = None
        self._files: dict[str, tuple[str, str, Any, str]] = {}  # seed id -> (state, bindings, templates, facts); read once
        self.seed: dict[str, Any] = {}  # {"reads": GET path -> answer, "rows": table -> full rows, "facts": name -> value}
        self._routes = [(m, compile_route(p), h) for m, p, h in self.routes()]

    # -- to be written per app ---------------------------------------------
    def routes(self) -> list[tuple[str, str, Handler]]:
        raise NotImplementedError

    def on_reset(self, templates: Any) -> None:
        """Clear app-specific memory. `templates` is <seed>.bodies.json if the app has one, else None."""

    def error_body(self, e: Rejected) -> Any:
        """The answer to a refused request: type and message where the app file says they are. Override for anything more."""
        body: dict[str, Any] = {}
        for path, value in ((self.app.error_type, e.type), (self.app.error_message, e.message)):
            at, keys = body, path.split(".") if path else []
            for k in keys[:-1]:
                at = at.setdefault(k, {})
            if keys:
                at[keys[-1]] = value
        return body

    def before_call(self, action: Action) -> None:
        """Runs before every request that reaches the rules."""

    # -- AppDriver ---------------------------------------------------------
    def reset(self, seed_id: str) -> None:
        if seed_id not in self._files:
            folder = self.app.seeds_dir
            bodies, facts = folder / f"{seed_id}.bodies.json", folder / f"{seed_id}.facts.json"
            self._files[seed_id] = ((folder / f"{seed_id}.state.json").read_text(),
                                    json.dumps(json.loads((folder / f"{seed_id}.json").read_text())["bindings"]),
                                    json.loads(bodies.read_text()) if bodies.is_file() else None,
                                    facts.read_text() if facts.is_file() else "{}")
            self.seed = {}
        state, bindings, templates, facts_text = self._files[seed_id]
        if self.uses_facts:
            self.seed = json.loads(facts_text)
        self.state, self.bindings, self.hidden = json.loads(state), json.loads(bindings), {}
        self._ids = make_ids(self.app.ids.style, state + bindings, self.id_seed)
        if self.app.ids.style == "serial":
            last = json.loads(facts_text).get("last_numbers", {})
            for table, rows in self.state.items():
                numbers = [int(r["id"]) for r in rows if r.get("id") is not None]
                if table in last or numbers:
                    self._ids.start(table, max([last.get(table, 0), *numbers]))
        self.on_reset(templates)

    def observe(self) -> Observation:
        return Observation(entities=copy_plain(self.state))

    def settle(self, timeout_s: float = 0.0) -> None:
        return None  # all effects are synchronous here

    def call(self, action: Action) -> Response:
        try:
            path = substitute(action.path, self.bindings)
            body = substitute(action.body, self.bindings, self.app.ids.numbers_in_body) if action.body is not None else {}
        except KeyError as e:
            return Response(status=0, body={"message": str(e)}, error_type="dupe_unbound_symbol")
        self._ids.tick()
        self.before_call(action)
        for method, pattern, handler in self._routes:
            m = pattern.match(path)
            if not m or method != action.method or (method == "GET" and action.params):  # query options: not modelled
                continue
            saved = copy_plain((self.state, self.hidden)) if self.undo_failed and method != "GET" else None
            try:
                payload = handler(*m.groups(), body)
            except Rejected as e:
                if saved and not e.keep:
                    self.state, self.hidden = saved
                failed = self.error_body(e)
                return Response(status=e.status, body=failed, error_type=self.app.error_of(failed)[0])
            reply = payload if isinstance(payload, Reply) else Reply(200, payload)
            bind_symbols(self.bindings, action.bind, reply.body)
            return Response(status=reply.status, body=reply.body)
        return Response(status=501, body={"message": f"{action.method} {path} not modelled"}, error_type="dupe_unmodeled")

    # -- helpers for the rules ---------------------------------------------
    def _new_id(self, name: str = "") -> Any:
        """`name` is the prefix of an ID such as "order_01J...", or the table for plain numbers, which go on where the
        real database stood. Like a database, a number used by a request that then fails is not given out again."""
        return self._ids.new(name)

    def _new_uuid(self) -> str:
        """For apps whose rows have a UUID besides a numeric ID."""
        return self._ids.uuid()

    def _now(self) -> str:
        return self._ids.now()

    def _get(self, table: str, **match: Any) -> dict[str, Any] | None:
        return next((r for r in self.state[table] if all(r.get(k) == v for k, v in match.items())), None)

    def _all(self, table: str, **match: Any) -> Rows:
        return [r for r in self.state[table] if all(r.get(k) == v for k, v in match.items())]

    def _insert(self, table: str, row: dict[str, Any]) -> None:
        key = self.app.tables[table].key
        self.state[table].append(row)
        self.state[table].sort(key=lambda r: tuple((0, r.get(k), "") if isinstance(r.get(k), int) else (1, 0, str(r.get(k)))
                                                   for k in key))
