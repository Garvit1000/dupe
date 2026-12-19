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
        self.wait_ready()

    def wait_ready(self, timeout_s: float = 60.0) -> None:
        """After a DB swap the app reconnects lazily; wait until a read succeeds."""
        ready = self.app.http["ready"]
        deadline = time.monotonic() + timeout_s
        last = ""
        while time.monotonic() < deadline:
            try:
                r = self.http.get(ready["path"], params=ready.get("params"), headers=self._headers(ready.get("actor", "admin")))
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
            body = substitute(action.body, self.bindings) if action.body is not None else None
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
