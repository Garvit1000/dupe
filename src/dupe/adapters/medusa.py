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


def _checkout(d: MedusaDriver, items: list[tuple[str, int]], email: str, shipping: int = 0) -> str:
    """Create an order through the storefront API (payment authorized, not captured). `items` = (variant id, quantity).
    Returns order id."""
    def ok(action: Action) -> Any:
        r = d.call(action)
        if r.status >= 400:
            raise RuntimeError(f"{action.label} failed: {r.status} {r.body}")
        return r.body

    region = ok(Action(method="GET", path="/store/regions", actor="store", label="regions"))["regions"][0]["id"]
    cart = ok(Action(method="POST", path="/store/carts", actor="store", label="create_cart", body={
        "region_id": region, "email": email, "items": [{"variant_id": v, "quantity": q} for v, q in items]}))["cart"]["id"]
    addr = {"first_name": "Seed", "last_name": "Buyer", "address_1": "1 Main St", "city": "Berlin",
            "country_code": "de", "postal_code": "10115"}
    ok(Action(method="POST", path=f"/store/carts/{cart}", actor="store", label="set_address",
              body={"shipping_address": addr, "billing_address": addr}))
    option = ok(Action(method="GET", path="/store/shipping-options", actor="store", label="shipping_options",
                       params={"cart_id": cart}))["shipping_options"][shipping]["id"]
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


# What each seed holds. items: (product slot, quantity); slot n is the n-th variant with tracked stock.
# s2 exists to catch dupes that memorise s1: three orders, one with two products, four prices, little stock.
SEEDS: dict[str, dict[str, Any]] = {
    "s1": {"description": "o1: 3 units of v1, payment authorized, not fulfilled. o2: 2 units of v2, same state (unrelated order).",
           "products": {0: {}, 1: {}},
           "orders": [{"items": [(0, 3)]}, {"items": [(1, 2)]}]},
    "s2": {"description": "o1: 5 units at 19 and 2 at 45 (two products). o2: 1 unit at 27. o3: 4 units at 68. Payments authorized, "
                          "nothing fulfilled, little stock.",
           "products": {4: {"price": 19, "stock": 9}, 9: {"price": 45, "stock": 2}, 12: {"price": 27, "stock": 40},
                        17: {"price": 68, "stock": 6}},
           "orders": [{"items": [(4, 5), (9, 2)]}, {"items": [(12, 1)], "shipping": 1}, {"items": [(17, 4)]}],
           "values": {"amount": [1, 19, 45, 68, 195, 196, 999], "quantity": [1, 2, 4, 5, 6]}},
    # s3 and s4 have decimal prices and shared stock. s5 only checks finished dupes: never give its recordings to a writer.
    "s3": {"description": "o1: three products (2 at 12.5, 1 at 80, 3 at 7). o2: 6 units at 7, sharing that stock with o1. o3: 1 unit at 310. "
                          "o4: 2 units at 80 and 2 at 33.4, sharing the stock at 80 with o1. Payments authorized, nothing fulfilled.",
           "products": {2: {"price": 12.5, "stock": 2}, 6: {"price": 80, "stock": 4}, 7: {"price": 7, "stock": 10},
                        11: {"price": 310, "stock": 1}, 15: {"price": 33.4, "stock": 25}},
           "orders": [{"items": [(2, 2), (6, 1), (7, 3)]}, {"items": [(7, 6)], "shipping": 1}, {"items": [(11, 1)]},
                      {"items": [(6, 2), (15, 2)], "shipping": 1}],
           "values": {"amount": [1, 7, 12.5, 52, 310, 400], "quantity": [1, 2, 3, 6, 7]}},
    "s4": {"description": "o1: 3 units at 19.99 and 1 at 5.75. o2: 4 units at 0.9. o3: 2 units at 24, 1 at 19.99 from the same stock as o1. "
                          "Payments authorized, nothing fulfilled.",
           "products": {3: {"price": 19.99, "stock": 4}, 8: {"price": 5.75, "stock": 30}, 10: {"price": 0.9, "stock": 4},
                        13: {"price": 24, "stock": 12}},
           "orders": [{"items": [(3, 3), (8, 1)]}, {"items": [(10, 4)], "shipping": 1}, {"items": [(13, 2), (3, 1)]}],
           "values": {"amount": [0.9, 5.75, 10.01, 19.99, 48, 300], "quantity": [1, 2, 3, 4, 5]}},
    "s5": {"description": "o1: 7 units at 0.35. o2: 1 unit at 149.95 and 2 at 4.5. o3: 3 units at 60. o4: 1 unit at 4.5 and 2 at 60, sharing "
                          "stock with o2 and o3. Payments authorized, nothing fulfilled.",
           "products": {2: {"price": 0.35, "stock": 8}, 5: {"price": 149.95, "stock": 1}, 6: {"price": 4.5, "stock": 3},
                        14: {"price": 60, "stock": 20}},
           "orders": [{"items": [(2, 7)]}, {"items": [(5, 1), (6, 2)], "shipping": 1}, {"items": [(14, 3)]},
                      {"items": [(6, 1), (14, 2)]}],
           "values": {"amount": [0.35, 2.45, 10, 60, 149.95, 700], "quantity": [1, 2, 3, 7, 8]}},
}


def build_seed(d: MedusaDriver, seed_id: str) -> dict[str, Any]:
    """Build a seed from its plan in SEEDS, through the real storefront and admin API.

    Starts from the base template (fresh Medusa after migrations + demo products), so seeds are reproducible.
    """
    plan = SEEDS[seed_id]
    if not d.db.has_snapshot(BASE_TEMPLATE):
        raise LookupError(f"run `dupe medusa-base` on a freshly booted Medusa first ({BASE_TEMPLATE} missing)")
    d.db.restore(BASE_TEMPLATE)
    d.wait_ready()

    variants = d.db.query(
        "SELECT pv.id, pv.product_id, pvi.inventory_item_id FROM product_variant pv "
        "JOIN product_variant_inventory_item pvi ON pvi.variant_id = pv.id WHERE pv.deleted_at IS NULL ORDER BY pv.id")
    loc = d.db.query("SELECT id FROM stock_location WHERE deleted_at IS NULL ORDER BY id LIMIT 1")[0]["id"]

    def admin(path: str, body: dict) -> None:
        r = d.call(Action(method="POST", path=path, body=body, label="seed_setup"))
        if r.status >= 400:
            raise RuntimeError(f"{path} failed: {r.status} {r.body}")

    bindings: dict[str, str] = {}
    for n, (slot, setup) in enumerate(plan["products"].items(), 1):
        v = variants[slot]
        bindings[f"v{n}"] = v["id"]
        if "price" in setup:
            admin(f"/admin/products/{v['product_id']}/variants/{v['id']}",
                  {"prices": [{"currency_code": c, "amount": setup["price"]} for c in ("eur", "usd")]})
        if "stock" in setup:
            admin(f"/admin/inventory-items/{v['inventory_item_id']}/location-levels/{loc}", {"stocked_quantity": setup["stock"]})

    groups = []
    for n, o in enumerate(plan["orders"], 1):
        oid = _checkout(d, [(variants[slot]["id"], q) for slot, q in o["items"]], f"buyer{n}@example.com", o.get("shipping", 0))
        r = d.call(Action(method="GET", path=f"/admin/orders/{oid}", label="get_order",
                          params={"fields": "id,*items,*payment_collections.payments"}))
        order = r.body["order"]
        lines = {i["variant_id"]: i["id"] for i in order["items"]}
        items = {f"li{n}" + ("" if k == 0 else "bcd"[k - 1]): lines[variants[slot]["id"]] for k, (slot, _) in enumerate(o["items"])}
        pc = order["payment_collections"][0]
        bindings.update({f"o{n}": oid, **items, f"pc{n}": pc["id"], f"p{n}": pc["payments"][0]["id"]})
        groups.append({"order": f"o{n}", "item": list(items), "payment": f"p{n}"})
    bindings["loc1"] = loc

    template = f"dupe_seed_{seed_id}"
    d.db.snapshot(template)
    d.wait_ready()
    seed = {"seed_id": seed_id, "template": template, "app": "medusa", "app_version": APP.version,
            "description": plan["description"], "bindings": bindings, "groups": groups,
            **({"values": plan["values"]} if "values" in plan else {})}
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
