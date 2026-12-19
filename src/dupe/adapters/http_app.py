"""Driver for any HTTP app with a Postgres database, configured by its app file."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx

from dupe.app import AppSpec
from dupe.contracts import Action, Observation, Response
from dupe.probe.postgres import PgDatabase
from dupe.symbols import bind_symbols, dig, substitute
from dupe.traces.canonical import canonicalize


def load_seed_file(app: AppSpec, seed_id: str) -> dict[str, Any]:
    return json.loads((app.seeds_dir / f"{seed_id}.json").read_text())


class HttpAppDriver:
    def __init__(self, app: AppSpec, timeout_s: float = 30.0) -> None:
        self.app = app
        self.bindings: dict[str, str] = {}
        self.db = PgDatabase(app.setting("PG", app.database["admin_dsn"]), app.database["name"], app.tables)
        self.http = httpx.Client(base_url=app.setting("URL", app.http["base_url"]), timeout=timeout_s)
        self._auth: dict[str, dict[str, str]] = {}

    # -- auth ------------------------------------------------------------
    def _headers(self, actor: str) -> dict[str, str]:
        rule = self.app.auth.get(actor)
        if rule is None:
            return {}
        if actor not in self._auth:
            if "sql" in rule:
                token = self.db.query(rule["sql"])[0][rule["token"]]
            elif "request" in rule:
                req = rule["request"]
                r = self.http.request(req["method"], req["path"], json=req.get("body"))
                r.raise_for_status()
                token = dig(r.json(), rule["token"])
            else:
                token = rule["token"]  # a fixed token
            self._auth[actor] = {rule["header"]: rule["value"].replace("{token}", str(token))}
        return self._auth[actor]

    # -- AppDriver ---------------------------------------------------------
    def reset(self, seed_id: str) -> None:
        seed = load_seed_file(self.app, seed_id)
        self.db.restore(seed["template"])
        self.bindings = dict(seed["bindings"])
        for actor, rule in self.app.auth.items():
            if rule.get("after_reset"):  # the login is kept in the database that was just replaced
                self._auth.pop(actor, None)
        self.wait_ready()

    def wait_ready(self, timeout_s: float = 60.0) -> None:
        """After a DB swap the app reconnects lazily; wait until a read succeeds."""
        ready = self.app.http["ready"]
        deadline = time.monotonic() + timeout_s
        last = ""
        while time.monotonic() < deadline:
            try:
                actor = ready.get("actor", "admin")
                r = self.http.get(ready["path"], params=ready.get("params"), headers=self._headers(actor))
                if r.status_code == 401 and self.app.auth.get(actor, {}).get("after_reset"):
                    self._auth.pop(actor, None)
                if r.status_code == 200:
                    return
                last = f"HTTP {r.status_code}"
            except httpx.HTTPError as e:
                last = repr(e)
            time.sleep(0.25)
        raise TimeoutError(f"{self.app.name} not ready after reset: {last}")

    def call(self, action: Action) -> Response:
        try:
            path = substitute(action.path, self.bindings)
            params = substitute(action.params, self.bindings)
            body = substitute(action.body, self.bindings, self.app.ids.numbers_in_body) if action.body is not None else None
        except KeyError as e:
            # An earlier step that should have created this entity failed; nothing is sent to the app.
            return Response(status=0, body={"message": str(e)}, error_type="dupe_unbound_symbol")
        r = self.http.request(action.method, path, params=params, json=body, headers=self._headers(action.actor))
        try:
            payload = r.json()
        except ValueError:
            payload = r.text
        error_type = self.app.error_of(payload)[0] if r.status_code >= 400 else None
        if r.status_code < 400:
            bind_symbols(self.bindings, action.bind, payload)
        return Response(status=r.status_code, body=payload, error_type=error_type)

    def observe(self) -> Observation:
        return Observation(entities=self.db.observe())

    def settle(self, timeout_s: float = 2.0, interval_s: float = 0.15) -> None:
        """Wait until two consecutive observations are identical (async effects done) or time out."""
        deadline = time.monotonic() + timeout_s
        prev = canonicalize(self.db.observe(), self.app.ids)
        while time.monotonic() < deadline:
            time.sleep(interval_s)
            cur = canonicalize(self.db.observe(), self.app.ids)
            if cur == prev:
                return
            prev = cur


def save_seed_state(driver: HttpAppDriver, seed_id: str) -> Path:
    """The real seed state, the starting state of every replica."""
    driver.reset(seed_id)
    path = driver.app.seeds_dir / f"{seed_id}.state.json"
    path.write_text(json.dumps(driver.observe().entities, indent=1) + "\n")
    return path


def ask_fact(driver: Any, rule: dict[str, str], rows: dict[str, list[dict[str, Any]]]) -> Any:
    """The answer to a GET, or the part of it at `value`. With `each` (a watched table) the path is asked once per row of that
    table, `{id}` being its ID: ID -> answer, without the rows for which the app refuses."""
    def ask(path: str) -> tuple[bool, Any]:
        r = driver.call(Action(method="GET", path=path, label="fact"))
        ok = 200 <= r.status < 300
        return ok, (dig(r.body, rule["value"]) if ok and rule.get("value") else r.body)

    if "each" not in rule:
        ok, answer = ask(rule["path"])
        if not ok:
            raise RuntimeError(f"fact {rule['path']} was refused: {answer}")
        return answer
    answers = {str(row["id"]): ask(rule["path"].replace("{id}", str(row["id"]))) for row in rows[rule["each"]]}
    return {k: answer for k, (ok, answer) in answers.items() if ok}


def save_seed_facts(driver: HttpAppDriver, seed_id: str) -> Path:
    """What a dupe may know about a seed besides its state, collected the same way for every app:
    reads = the answer to every GET operation on the untouched seed, rows = all columns of the watched rows,
    facts = the values named in the app file."""
    from itertools import product

    app = driver.app
    driver.reset(seed_id)
    seed = load_seed_file(app, seed_id)
    groups = seed.get("groups", [])
    symbols = {k: list(dict.fromkeys([*(x for g in groups for v in [g.get(k, [])] for x in ([v] if isinstance(v, str) else v)),
                                      *(x for x in app.entities[k] if x in driver.bindings)])) for k in app.entities}
    reads: dict[str, Any] = {}
    for op in app.operations.values():
        if op.method != "GET":
            continue
        for combo in product(*[symbols.get(p, []) for p in op.placeholders]):
            action = op.action(dict(zip(op.placeholders, combo)))
            r = driver.call(action)
            if r.status < 400:
                reads[substitute(action.path, driver.bindings)] = r.body
    rows = driver.db.full_rows()
    facts = {name: ask_fact(driver, rule, rows) for name, rule in app.facts.items()}
    path = app.seeds_dir / f"{seed_id}.facts.json"
    path.write_text(json.dumps({"reads": reads, "rows": rows, "facts": facts,
                                **({"last_numbers": driver.db.last_numbers()} if app.ids.style == "serial" else {})}, indent=1) + "\n")
    return path
