"""Medusa v2 (2.24.1): building the seed states. Everything else comes from the app file and the general driver.

All routes used here were verified by hand against the pinned app on 2026-12-16
(see apps/medusa/README.md).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from dupe.adapters.http_app import HttpAppDriver
from dupe.app import load_app
from dupe.contracts import Action
from dupe.symbols import SYMBOL, bind_symbols, dig, substitute

__all__ = ["SCOPE", "SEEDS_DIR", "SYMBOL", "MedusaDriver", "bind_symbols", "dig", "substitute"]

APP = load_app("medusa")
SCOPE = APP.tables
SEEDS_DIR = Path(os.environ.get("DUPE_SEEDS_DIR", "apps/medusa/seeds"))


class MedusaDriver(HttpAppDriver):
    """The general driver with Medusa's app file (apps/medusa/app.toml)."""

    def __init__(self) -> None:
        super().__init__(APP)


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
