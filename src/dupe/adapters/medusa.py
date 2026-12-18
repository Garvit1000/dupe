"""Medusa v2 (2.24.1) adapter: scoped state, AppDriver implementation and seed builder.

All routes used here were verified by hand against the pinned app on 2026-12-16
(see apps/medusa/README.md).
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from dupe.contracts import Action, Observation, Response
from dupe.probe.postgres import PgDatabase, TableScope
from dupe.traces.canonical import canonicalize

# Created on the first Medusa boot, before the project was renamed; kept so existing local databases still work.
ADMIN_EMAIL = "admin@envforge.local"
ADMIN_PASSWORD = "envforge-local-only"  # local test instance only

SCOPE: dict[str, TableScope] = {
    "order": TableScope(("id", "status", "email", "version", "canceled_at")),
    "order_item": TableScope(
        ("order_id", "item_id", "quantity", "fulfilled_quantity", "shipped_quantity", "delivered_quantity",
         "return_requested_quantity", "return_received_quantity", "return_dismissed_quantity",
         "written_off_quantity", "unit_price"),
        key=("order_id", "item_id"), latest_version_of=("order_id", "item_id")),
    "order_line_item": TableScope(("id", "variant_id", "unit_price")),
    "payment_collection": TableScope(("id", "status", "amount", "authorized_amount", "captured_amount", "refunded_amount")),
    "payment": TableScope(("id", "payment_collection_id", "amount", "captured_at", "canceled_at")),
    "capture": TableScope(("id", "payment_id", "amount")),
    "refund": TableScope(("id", "payment_id", "amount", "status")),
    "return": TableScope(("id", "order_id", "status", "refund_amount", "location_id")),
    "return_item": TableScope(("id", "return_id", "item_id", "quantity", "received_quantity", "damaged_quantity")),
    "fulfillment": TableScope(("id", "location_id", "shipped_at", "delivered_at", "canceled_at")),
    "reservation_item": TableScope(("id", "line_item_id", "inventory_item_id", "location_id", "quantity")),
    "inventory_level": TableScope(("inventory_item_id", "location_id", "stocked_quantity", "reserved_quantity", "incoming_quantity"),
                                  key=("inventory_item_id", "location_id")),
}

SYMBOL = re.compile(r"\{([a-z][a-z0-9_]*)\}")
SEEDS_DIR = Path(os.environ.get("DUPE_SEEDS_DIR", "apps/medusa/seeds"))


def substitute(value: Any, bindings: dict[str, str]) -> Any:
    """Replace "{sym}" placeholders in strings (recursively) with bound concrete values."""
    if isinstance(value, str):
        def rep(m: re.Match[str]) -> str:
            if m.group(1) not in bindings:
                raise KeyError(f"unbound symbol {{{m.group(1)}}}")
            return bindings[m.group(1)]
        return SYMBOL.sub(rep, value)
    if isinstance(value, dict):
        return {k: substitute(v, bindings) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, bindings) for v in value]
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


@dataclass
class MedusaDriver:
    base_url: str = os.environ.get("DUPE_MEDUSA_URL", "http://host.docker.internal:9000")
    admin_dsn: str = os.environ.get("DUPE_MEDUSA_PG", "postgresql://postgres:postgres@host.docker.internal:5432/postgres")
    app_db: str = "medusa-store"
    bindings: dict[str, str] = field(default_factory=dict)
    timeout_s: float = 30.0

    def __post_init__(self) -> None:
        self.db = PgDatabase(self.admin_dsn, self.app_db, SCOPE)
        self.http = httpx.Client(base_url=self.base_url, timeout=self.timeout_s)
        self._token: str | None = None
        self._pk: str | None = None

    # -- auth ------------------------------------------------------------
    def _headers(self, actor: str) -> dict[str, str]:
        if actor == "admin":
            if self._token is None:
                r = self.http.post("/auth/user/emailpass", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
                r.raise_for_status()
                self._token = r.json()["token"]
            return {"Authorization": f"Bearer {self._token}"}
        if actor == "store":
            if self._pk is None:
                self._pk = self.db.query("SELECT token FROM api_key WHERE type = 'publishable' AND revoked_at IS NULL LIMIT 1")[0]["token"]
            return {"x-publishable-api-key": self._pk}
        return {}

    # -- AppDriver ---------------------------------------------------------
    def reset(self, seed_id: str) -> None:
        seed = load_seed(seed_id)
        self.db.restore(seed["template"])
        self.bindings = dict(seed["bindings"])
        self.wait_ready()

    def wait_ready(self, timeout_s: float = 60.0) -> None:
        """After a DB swap the app reconnects lazily; wait until an admin read succeeds."""
        deadline = time.monotonic() + timeout_s
        last = ""
        while time.monotonic() < deadline:
            try:
                r = self.http.get("/admin/regions", params={"fields": "id", "limit": 1}, headers=self._headers("admin"))
                if r.status_code == 200:
                    return
                last = f"HTTP {r.status_code}"
            except httpx.HTTPError as e:
                last = repr(e)
            time.sleep(0.25)
        raise TimeoutError(f"Medusa not ready after reset: {last}")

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
        error_type = payload.get("type") if r.status_code >= 400 and isinstance(payload, dict) else None
        if r.status_code < 400:
            bind_symbols(self.bindings, action.bind, payload)
        return Response(status=r.status_code, body=payload, error_type=error_type)

    def observe(self) -> Observation:
        return Observation(entities=self.db.observe())

    def settle(self, timeout_s: float = 2.0, interval_s: float = 0.25) -> None:
        """Wait until two consecutive observations are identical (async effects done) or time out."""
        deadline = time.monotonic() + timeout_s
        prev = canonicalize(self.db.observe())
        while time.monotonic() < deadline:
            time.sleep(interval_s)
            cur = canonicalize(self.db.observe())
            if cur == prev:
                return
            prev = cur


def mutate_once(d: MedusaDriver) -> None:
    """Change seed state through the API (capture o1's payment) so reset tests start from a dirty state."""
    r = d.call(Action(method="POST", path="/admin/payments/{p1}/capture", body={}, label="capture_payment"))
    if r.status >= 400:
        raise RuntimeError(f"mutation failed: {r.status} {r.body}")


# -- seeds ------------------------------------------------------------------

BASE_TEMPLATE = "dupe_base"


def seed_path(seed_id: str) -> Path:
    return SEEDS_DIR / f"{seed_id}.json"


def load_seed(seed_id: str) -> dict[str, Any]:
    return json.loads(seed_path(seed_id).read_text())


def _checkout(d: MedusaDriver, variant_id: str, quantity: int, email: str) -> str:
    """Create an order through the storefront API (payment authorized, not captured). Returns order id."""
    def ok(action: Action) -> Any:
        r = d.call(action)
        if r.status >= 400:
            raise RuntimeError(f"{action.label} failed: {r.status} {r.body}")
        return r.body

    region = ok(Action(method="GET", path="/store/regions", actor="store", label="regions"))["regions"][0]["id"]
    cart = ok(Action(method="POST", path="/store/carts", actor="store", label="create_cart", body={
        "region_id": region, "email": email, "items": [{"variant_id": variant_id, "quantity": quantity}]}))["cart"]["id"]
    addr = {"first_name": "Seed", "last_name": "Buyer", "address_1": "1 Main St", "city": "Berlin",
            "country_code": "de", "postal_code": "10115"}
    ok(Action(method="POST", path=f"/store/carts/{cart}", actor="store", label="set_address",
              body={"shipping_address": addr, "billing_address": addr}))
    option = ok(Action(method="GET", path="/store/shipping-options", actor="store", label="shipping_options",
                       params={"cart_id": cart}))["shipping_options"][0]["id"]
    ok(Action(method="POST", path=f"/store/carts/{cart}/shipping-methods", actor="store", label="add_shipping",
              body={"option_id": option}))
    pc = ok(Action(method="POST", path="/store/payment-collections", actor="store", label="payment_collection",
                   body={"cart_id": cart}))["payment_collection"]["id"]
    ok(Action(method="POST", path=f"/store/payment-collections/{pc}/payment-sessions", actor="store",
              label="payment_session", body={"provider_id": "pp_system_default"}))
    done = ok(Action(method="POST", path=f"/store/carts/{cart}/complete", actor="store", label="complete_cart"))
    if done.get("type") != "order":
        raise RuntimeError(f"cart did not complete: {done}")
    return done["order"]["id"]


def build_seed(d: MedusaDriver, seed_id: str) -> dict[str, Any]:
    """Seed "s1": two authorized orders on different variants (o1 = 3 units, o2 = 2 units, unrelated).

    Starts from the base template (fresh Medusa after migrations + demo products), so seeds are reproducible.
    """
    if not d.db.has_snapshot(BASE_TEMPLATE):
        raise LookupError(f"run `dupe medusa-base` on a freshly booted Medusa first ({BASE_TEMPLATE} missing)")
    d.db.restore(BASE_TEMPLATE)
    d.wait_ready()

    variants = d.db.query(
        "SELECT pv.id FROM product_variant pv JOIN product_variant_inventory_item pvi ON pvi.variant_id = pv.id "
        "WHERE pv.deleted_at IS NULL ORDER BY pv.id LIMIT 2")
    v1, v2 = variants[0]["id"], variants[1]["id"]
    o1 = _checkout(d, v1, 3, "buyer1@example.com")
    o2 = _checkout(d, v2, 2, "buyer2@example.com")

    def order_refs(order_id: str, n: int) -> dict[str, str]:
        r = d.call(Action(method="GET", path=f"/admin/orders/{order_id}", label="get_order",
                          params={"fields": "id,*items,*payment_collections.payments"}))
        o = r.body["order"]
        return {f"o{n}": order_id, f"li{n}": o["items"][0]["id"],
                f"pc{n}": o["payment_collections"][0]["id"], f"p{n}": o["payment_collections"][0]["payments"][0]["id"]}

    loc = d.db.query("SELECT id FROM stock_location WHERE deleted_at IS NULL ORDER BY id LIMIT 1")[0]["id"]
    bindings = {**order_refs(o1, 1), **order_refs(o2, 2), "v1": v1, "v2": v2, "loc1": loc}
    template = f"dupe_seed_{seed_id}"
    d.db.snapshot(template)
    d.wait_ready()
    seed = {"seed_id": seed_id, "template": template, "app": "medusa", "app_version": "2.24.1",
            "description": "o1: 3 units of v1, payment authorized, not fulfilled. o2: 2 units of v2, same state (unrelated order).",
            "bindings": bindings}
    SEEDS_DIR.mkdir(parents=True, exist_ok=True)
    seed_path(seed_id).write_text(json.dumps(seed, indent=2) + "\n")
    return seed


def record_seed_bodies(d: MedusaDriver, seed_id: str) -> Path:
    """Save the real response bodies of the untouched seed state; replicas use them as templates (medusa_bodies.py)."""
    def ok(method: str, path: str, body: dict | None = None) -> Any:
        r = d.call(Action(method=method, path=path, body=body, label="seed_bodies"))
        if r.status >= 400:
            raise RuntimeError(f"{method} {path} failed: {r.status} {r.body}")
        return r.body

    d.reset(seed_id)
    numbers = sorted(k[1:] for k in d.bindings if re.fullmatch(r"o\d+", k))
    out: dict[str, Any] = {"orders": {}, "user_id": ok("GET", "/admin/users/me")["user"]["id"],
                           "stock_locations": ok("GET", "/admin/stock-locations")["stock_locations"]}
    for n in numbers:
        out["orders"][d.bindings[f"o{n}"]] = {"admin": ok("GET", f"/admin/orders/{{o{n}}}")["order"],
                                              "preview": ok("GET", f"/admin/orders/{{o{n}}}/preview")["order"],
                                              "payment": ok("GET", f"/admin/payments/{{p{n}}}")["payment"]}
    for n in numbers:  # this shape only appears when a return is opened; the reset below undoes it
        core = ok("POST", "/admin/returns", {"order_id": f"{{o{n}}}", "location_id": "{loc1}"})["order"]
        preview = ok("GET", f"/admin/orders/{{o{n}}}/preview")["order"]
        out["orders"][d.bindings[f"o{n}"]].update(core={**core, "order_change": None},
                                                  summary_id=preview["order_change"]["order"]["summary"][0]["id"])
    d.reset(seed_id)
    path = SEEDS_DIR / f"{seed_id}.bodies.json"
    path.write_text(json.dumps(out, indent=1) + "\n")
    return path
