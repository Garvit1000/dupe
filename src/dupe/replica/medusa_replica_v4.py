"""Dupe v4 of the scoped Medusa 2.24.1 order/payment/return workflows.

v4 = v3 plus: the refund rule found by the out-of-sample run (a refund beyond what the customer is owed needs its own order
change); full response bodies and GET routes (medusa_bodies.py); and the rules that comparing those bodies with the real app
exposed (a change belongs to one return, reopened payments follow the amount due, partially received returns, and others).
v3 = the repaired replica plus rules confirmed on the real app on 2026-12-17 (experiments/gaps/ and direct probes):
order changes have a kind (request | receive); an active change blocks shipping, cancelling and new returns, and a
request change also blocks refunds; return requests need >= 1 item; receiving needs an active change; an item from
another order gets a 400 instead of crashing.
IDs are realistic ULIDs, reproducible from `id_seed` (dupe.replica.ulid); earlier versions count up.

Previous description:

Origin: the hand-written replica (medusa_replica.py) after 3 conformance-driven repair rounds, copied from
experiments/repair/manual/iter_3/medusa_replica.py. Holdout: 10/20 sequences fully agree, 78% of steps before the
first divergence (experiments/repair/manual/RESULTS.md). Base for the mutation benchmark.

Original description of the hand-written version follows.

Phase B debugging baseline (blueprint section 8): written by hand from the golden
fixtures and the Medusa docs, then measured against the real app by the conformance
engine. Rules marked GUESS were not observed in any golden trace; they are exactly the
places where differential testing is expected to find mismatches.

State is the same scoped observation the real driver produces (table -> rows), so
traces from both systems compare directly. Not modelled: soft deletes, query options on GET requests, and routes not listed in `_routes`.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Callable

from dupe.adapters.medusa import SEEDS_DIR, load_seed, substitute
from dupe.contracts import Action, Observation, Response
from dupe.replica.medusa_bodies import MedusaBodies
from dupe.replica.ulid import UlidGenerator

Rows = list[dict[str, Any]]


class ReplicaError(Exception):
    def __init__(self, status: int, type_: str, message: str) -> None:
        super().__init__(message)
        self.status, self.type, self.message = status, type_, message


def seed_state_path(seed_id: str) -> Path:
    return SEEDS_DIR / f"{seed_id}.state.json"


def bodies_path(seed_id: str) -> Path:
    return SEEDS_DIR / f"{seed_id}.bodies.json"


class MedusaReplica:
    """Implements the AppDriver protocol in memory."""

    def __init__(self, id_seed: int = 0) -> None:
        self.state: dict[str, Rows] = {}
        self.bindings: dict[str, str] = {}
        self.id_seed = id_seed  # takes effect at the next reset
        self._ids: UlidGenerator | None = None
        self._seed_text: dict[str, tuple[str, str, dict]] = {}  # seed id -> (state, bindings, body templates); files are read once
        self._bodies: MedusaBodies | None = None
        # Hidden (unobserved) state the real app keeps in tables outside the scope.
        self._order_of_fulfillment: dict[str, str] = {}
        self._pending_return_items: dict[str, list[tuple[str, int]]] = {}  # return -> requested (item, quantity), one per call
        self._receiving: dict[str, dict[str, dict[str, int]]] = {}  # return -> {"received": {}, "dismissed": {}}
        self._active_change: dict[str, str] = {}  # order id -> kind of the active order change ("request" | "receive")
        self._routes: list[tuple[str, re.Pattern[str], Callable[..., dict]]] = [
            ("POST", re.compile(r"^/admin/payments/([^/]+)/capture$"), self._capture),
            ("POST", re.compile(r"^/admin/payments/([^/]+)/refund$"), self._refund),
            ("POST", re.compile(r"^/admin/orders/([^/]+)/fulfillments$"), self._fulfill),
            ("POST", re.compile(r"^/admin/orders/([^/]+)/cancel$"), self._cancel_order),
            ("POST", re.compile(r"^/admin/returns$"), self._create_return),
            ("POST", re.compile(r"^/admin/returns/([^/]+)/request-items$"), self._return_request_items),
            ("POST", re.compile(r"^/admin/returns/([^/]+)/request$"), self._return_confirm_request),
            ("POST", re.compile(r"^/admin/returns/([^/]+)/receive$"), self._return_start_receive),
            ("POST", re.compile(r"^/admin/returns/([^/]+)/receive-items$"), lambda rid, b: self._receive_items(rid, b, "received")),
            ("POST", re.compile(r"^/admin/returns/([^/]+)/dismiss-items$"), lambda rid, b: self._receive_items(rid, b, "dismissed")),
            ("POST", re.compile(r"^/admin/returns/([^/]+)/receive/confirm$"), self._return_confirm_receive),
            ("GET", re.compile(r"^/admin/orders$"), self._list_orders),
            ("GET", re.compile(r"^/admin/orders/([^/?]+)$"), self._get_order),
            ("GET", re.compile(r"^/admin/orders/([^/?]+)/preview$"), self._get_preview),
            ("GET", re.compile(r"^/admin/payments/([^/?]+)$"), self._get_payment),
            ("GET", re.compile(r"^/admin/returns$"), self._list_returns),
            ("GET", re.compile(r"^/admin/returns/([^/?]+)$"), self._get_return),
            ("GET", re.compile(r"^/admin/stock-locations$"), self._list_stock_locations),
        ]

    # -- AppDriver ---------------------------------------------------------
    def reset(self, seed_id: str) -> None:
        if seed_id not in self._seed_text:
            self._seed_text[seed_id] = (seed_state_path(seed_id).read_text(), json.dumps(load_seed(seed_id)["bindings"]),
                                        json.loads(bodies_path(seed_id).read_text()))
        state, bindings, templates = self._seed_text[seed_id]
        self.state, self.bindings = json.loads(state), json.loads(bindings)
        self._ids = UlidGenerator(state + bindings, self.id_seed)
        self._bodies = MedusaBodies(self, templates)
        self._order_of_fulfillment.clear()
        self._pending_return_items.clear()
        self._receiving.clear()
        self._active_change.clear()

    def observe(self) -> Observation:
        return Observation(entities=copy.deepcopy(self.state))

    def settle(self, timeout_s: float = 0.0) -> None:
        return None  # all effects are synchronous here

    def call(self, action: Action) -> Response:
        try:
            path = substitute(action.path, self.bindings)
            body = substitute(action.body, self.bindings) if action.body is not None else {}
        except KeyError as e:
            return Response(status=0, body={"message": str(e)}, error_type="dupe_unbound_symbol")
        self._ids.tick()
        if action.method != "GET":
            self._bodies.mark()
        for method, pattern, handler in self._routes:
            m = pattern.match(path)
            if m and method == action.method and not (method == "GET" and action.params):  # query options: not modelled
                try:
                    payload = handler(*m.groups(), body)
                except ReplicaError as e:
                    return Response(status=e.status, body={"type": e.type, "message": e.message}, error_type=e.type)
                for sym, p in action.bind.items():
                    cur: Any = payload
                    for part in p.split("."):
                        cur = cur[part]
                    self.bindings[sym] = str(cur)
                return Response(status=200, body=payload)
        return Response(status=501, body={"message": f"{action.method} {path} not modelled"}, error_type="dupe_unmodeled")

    # -- helpers -----------------------------------------------------------
    def _new_id(self, prefix: str) -> str:
        return self._ids.new(prefix)

    def _now(self) -> str:
        return self._ids.now()

    def _get(self, table: str, **match: Any) -> dict[str, Any] | None:
        return next((r for r in self.state[table] if all(r.get(k) == v for k, v in match.items())), None)

    def _all(self, table: str, **match: Any) -> Rows:
        return [r for r in self.state[table] if all(r.get(k) == v for k, v in match.items())]

    def _insert(self, table: str, row: dict[str, Any]) -> None:
        self.state[table].append(row)
        self.state[table].sort(key=lambda r: str(r.get("id")))

    def _order(self, order_id: str) -> dict[str, Any]:
        o = self._get("order", id=order_id)
        if o is None:
            raise ReplicaError(404, "not_found", f"Order id not found: {order_id}")
        return o

    def _bump_version(self, order: dict[str, Any]) -> None:
        """A new order version copies item rows; the copied rows carry the line item's unit price."""
        order["version"] += 1
        self._bodies.new_version(order)
        for item in self._all("order_item", order_id=order["id"]):
            line = self._get("order_line_item", id=item["item_id"])
            item["unit_price"] = line["unit_price"] if line else item["unit_price"]

    def _payment_ctx(self, payment_id: str) -> tuple[dict, dict, dict]:
        pay = self._get("payment", id=payment_id)
        if pay is None:
            raise ReplicaError(404, "not_found", f"Payment with id: {payment_id} was not found")
        pc = self._get("payment_collection", id=pay["payment_collection_id"])
        # Each seed order has exactly one payment collection; find its order via the seed bindings.
        order_id = next(self.bindings[f"o{k[2:]}"] for k, v in self.bindings.items() if k.startswith("pc") and v == pc["id"])
        return pay, pc, self._order(order_id)

    def _item_reservations(self, order_id: str) -> list[tuple[dict, dict]]:
        out = []
        for item in self._all("order_item", order_id=order_id):
            res = self._get("reservation_item", line_item_id=item["item_id"])
            if res:
                level = self._get("inventory_level", inventory_item_id=res["inventory_item_id"], location_id=res["location_id"])
                out.append((res, level))
        return out

    # -- payments ----------------------------------------------------------
    def _capture(self, payment_id: str, body: dict) -> dict:
        pay, pc, order = self._payment_ctx(payment_id)
        if pay["canceled_at"] is not None:
            raise ReplicaError(400, "invalid_data", f"The payment: {payment_id} has been canceled.")
        if pay["captured_at"] is not None:  # CONFIRMED by counterexample: a repeat capture is a 200 no-op
            return {"payment": self._bodies.payment(payment_id)}
        cid, at = self._new_id("capt"), self._now()
        self._insert("capture", {"id": cid, "payment_id": payment_id, "amount": pay["amount"]})
        pay["captured_at"] = at
        self._bodies.captures[cid], self._bodies.payments[payment_id] = {"at": at}, at
        self._bodies.collections[pc["id"]] = {"completed_at": at, "updated_at": at}
        self._bodies.transaction(order, "capture", cid, pay["amount"])
        pc["captured_amount"] = (pc["captured_amount"] or 0) + pay["amount"]
        pc["status"] = "completed"
        return {"payment": self._bodies.payment(payment_id)}

    def _refund(self, payment_id: str, body: dict) -> dict:
        if self._get("payment", id=payment_id) is None:
            raise ReplicaError(404, "not_found", f"Payment id not found: {payment_id}")
        pay, pc, order = self._payment_ctx(payment_id)
        amount = body.get("amount", 0)
        if amount > (pc["captured_amount"] or 0) - (pc["refunded_amount"] or 0):
            raise ReplicaError(400, "invalid_data", "You are not allowed to refund more than the captured amount")
        # CONFIRMED on real app: a refund within what the customer is owed (payments minus the order's value, with confirmed
        # return requests already deducted) just happens. Anything beyond needs an order change of its own: it conflicts
        # with an active one (20 allowed, 21 blocked), otherwise it adds a credit line in a new order version.
        excess = amount - self._bodies.owed_to_customer(order["id"])
        if excess > 0:
            if order["id"] in self._active_change:
                self._change_conflict(order["id"])
            self._bump_version(order)
            self._bodies.credit_line(order, pc["id"], excess)
        rid = self._add_refund(pay, pc, amount, body.get("note"))
        self._bodies.transaction(order, "refund", rid, -amount)
        return {"payment": self._bodies.payment(payment_id)}

    def _add_refund(self, pay: dict, pc: dict, amount: float, note: str | None = None) -> str:
        rid, at = self._new_id("ref"), self._now()
        self._insert("refund", {"id": rid, "payment_id": pay["id"], "amount": amount, "status": "succeeded"})
        pc["refunded_amount"] = (pc["refunded_amount"] or 0) + amount
        self._bodies.refunds[rid], self._bodies.payments[pay["id"]] = {"at": at, "note": note}, at
        self._bodies.collections.setdefault(pc["id"], {})["updated_at"] = at
        return rid

    # -- orders ------------------------------------------------------------
    def _fulfill(self, order_id: str, body: dict) -> dict:
        if body.get("items") == []:
            raise ReplicaError(400, "invalid_data", "Invalid request: Value for field 'items' too small, expected at least: '1'")
        order = self._order(order_id)
        self._assert_not_canceled(order)
        requested = {i["id"]: i["quantity"] for i in body.get("items", [])}
        for item_id, qty in requested.items():
            item = self._get("order_item", order_id=order_id, item_id=item_id)
            if item is None:  # GUESS
                raise ReplicaError(400, "invalid_data", f"Item {item_id} not found in order")
            if qty > item["quantity"] - item["fulfilled_quantity"]:
                # CONFIRMED by counterexample: the real workflow creates the fulfillment first, then its
                # compensation cancels it, so a rejected request still leaves a canceled fulfillment row.
                self._add_canceled_fulfillment()
                if item["fulfilled_quantity"] >= item["quantity"]:  # CONFIRMED: the reservation is used up
                    raise ReplicaError(400, "invalid_data", f"No stock reservation found for item {item_id} - "
                                                            f"{self._bodies.item_title(order_id, item_id)}")
                raise ReplicaError(400, "invalid_data", f"Quantity to fulfill exceeds the reserved quantity for the item: {item_id}")
        if order_id in self._active_change:  # CONFIRMED on real app for both kinds of change; also rolled back late
            self._add_canceled_fulfillment()
            self._change_conflict(order_id)
        loc = self.bindings.get("loc1")
        fid = self._new_id("ful")
        self._insert("fulfillment", {"id": fid, "location_id": loc, "shipped_at": None, "delivered_at": None, "canceled_at": None})
        self._order_of_fulfillment[fid] = order_id
        self._bodies.fulfillments[fid] = {"order_id": order_id, "at": self._now()}
        self._bodies.count_actions(len(requested))
        for item_id, qty in requested.items():
            item = self._get("order_item", order_id=order_id, item_id=item_id)
            item["fulfilled_quantity"] += qty
            res = self._get("reservation_item", line_item_id=item_id)
            if res:
                level = self._get("inventory_level", inventory_item_id=res["inventory_item_id"], location_id=res["location_id"])
                level["stocked_quantity"] -= qty
                level["reserved_quantity"] -= qty
                if res["quantity"] > qty:  # a fully consumed reservation is soft-deleted (invisible in scope)
                    res["quantity"] -= qty
        self._bump_version(order)
        return {"order": self._bodies.admin_order(order_id)}

    def _add_canceled_fulfillment(self) -> None:
        self._insert("fulfillment", {"id": self._new_id("ful"), "location_id": self.bindings.get("loc1"),
                                     "shipped_at": None, "delivered_at": None, "canceled_at": self._now()})

    def _cancel_order(self, order_id: str, body: dict) -> dict:
        order = self._order(order_id)
        self._assert_not_canceled(order)  # CONFIRMED by counterexample: same error as other actions on a canceled order
        if any(oid == order_id for oid in self._order_of_fulfillment.values()):
            raise ReplicaError(400, "not_allowed", "All fulfillments must be canceled before canceling an order")
        n = next(k[1:] for k, v in self.bindings.items() if re.fullmatch(r"o\d+", k) and v == order_id)
        pc, pay = self._get("payment_collection", id=self.bindings[f"pc{n}"]), self._get("payment", id=self.bindings[f"p{n}"])
        # CONFIRMED on real app: the payment is handled first and not rolled back. A cancel that is then rejected because
        # of an active order change has still refunded the customer (or cancelled the uncaptured payment), and the order
        # does not record that refund.
        refundable = max((pc["captured_amount"] or 0) - (pc["refunded_amount"] or 0), 0)
        if refundable:  # a captured payment is refunded automatically; it is not itself marked canceled
            self._add_refund(pay, pc, refundable)
        elif pay["captured_at"] is None:
            pay["canceled_at"] = self._now()
        if order_id in self._active_change:
            self._change_conflict(order_id)
        if refundable:
            self._bodies.transaction(order, "refund", pay["id"], -refundable)
        order["status"], order["canceled_at"] = "canceled", self._now()
        for res, level in self._item_reservations(order_id):
            level["reserved_quantity"] -= res["quantity"]
        for other in self._bodies.collections_of(order_id):  # including one reopened by a return
            other["status"] = "canceled"
        self._bump_version(order)
        self._bodies.credit_line(order, pc["id"], refundable)
        return {"order": self._bodies.admin_order(order_id)}

    # -- returns -----------------------------------------------------------
    def _return(self, return_id: str) -> dict[str, Any]:
        r = self._get("return", id=return_id)
        if r is None:
            raise ReplicaError(404, "not_found", f"Return id not found: {return_id}")
        return r

    @staticmethod
    def _assert_not_canceled(order: dict) -> None:
        """CONFIRMED by counterexample for fulfillments and returns on a canceled order."""
        if order["status"] == "canceled":
            raise ReplicaError(400, "invalid_data", f"Order with id {order['id']} has been canceled.")

    def _create_return(self, body: dict) -> dict:
        order = self._order(body["order_id"])
        self._assert_not_canceled(order)
        self._bodies.return_numbers += 1
        if order["id"] in self._active_change:
            self._change_conflict(order["id"])
        rid, at = self._new_id("return"), self._now()
        self._begin_change(order["id"], rid)  # creating a return is itself an order change
        self._bodies.returns[rid] = {"display_id": self._bodies.return_numbers, "order_version": order["version"],
                                     "created_at": at, "updated_at": at, "requested_at": None, "received_at": None}
        self._insert("return", {"id": rid, "order_id": order["id"], "status": "open", "refund_amount": None,
                                "location_id": body.get("location_id")})
        return {"order": self._bodies.core_order(order["id"]), "return": self._bodies.return_(rid)}

    def _return_request_items(self, return_id: str, body: dict) -> dict:
        r = self._return(return_id)
        self._require_change(r)
        pending = self._pending_return_items.setdefault(return_id, [])
        for it in body.get("items", []):
            item = self._get("order_item", order_id=r["order_id"], item_id=it["id"])
            if item is None:  # CONFIRMED on real app (previously crashed the replica)
                raise ReplicaError(400, "invalid_data",
                                   f"Items with ids {it['id']} does not exist in order with id {r['order_id']}.")
            returnable = item["fulfilled_quantity"] - item["return_requested_quantity"] - item["return_received_quantity"] \
                - item["return_dismissed_quantity"] - sum(q for i, q in pending if i == it["id"])
            if it["quantity"] > returnable:
                self._bodies.count_actions()  # the rejected action already took its number
                raise ReplicaError(400, "invalid_data",
                                   f"Cannot request to return more items than what was fulfilled for item {it['id']}.")
            pending.append((it["id"], it["quantity"]))
            self._bodies.action(r["order_id"], return_id, "RETURN_ITEM", it["id"], it["quantity"])
        return self._return_step(return_id)

    def _return_confirm_request(self, return_id: str, body: dict) -> dict:
        r = self._return(return_id)
        self._require_change(r)  # CONFIRMED on real app
        if not self._pending_return_items.get(return_id):  # CONFIRMED on real app
            raise ReplicaError(400, "invalid_data", "Order return request should have at least 1 item")
        order = self._order(r["order_id"])
        preview, at = self._bodies.preview(order["id"]), self._now()  # Medusa answers with the preview from before confirming
        for item_id, qty in self._pending_return_items.pop(return_id, []):  # CONFIRMED: one return item per request
            self._get("order_item", order_id=order["id"], item_id=item_id)["return_requested_quantity"] += qty
            ri_id = self._new_id("retitem")
            self._bodies.return_items[ri_id] = at
            self._insert("return_item", {"id": ri_id, "return_id": return_id, "item_id": item_id,
                                         "quantity": qty, "received_quantity": 0, "damaged_quantity": 0})
        r["status"] = "requested"
        self._bodies.returns[return_id].update(requested_at=at, updated_at=at)
        self._bump_version(order)
        self._end_change(order["id"])  # the return request's order change is confirmed
        self._recalculate_payment(order["id"])
        return {"order_preview": preview, "return": self._bodies.return_(return_id)}

    def _return_step(self, return_id: str) -> dict:
        order_id = self._return(return_id)["order_id"]
        return {"order_preview": self._bodies.preview(order_id), "return": self._bodies.return_(return_id)}

    def _end_change(self, order_id: str) -> None:
        self._active_change.pop(order_id, None)
        self._bodies.end_change(order_id)

    def _begin_change(self, order_id: str, return_id: str, kind: str = "request") -> None:
        """CONFIRMED by counterexample: an order can have only one active order change at a time."""
        if order_id in self._active_change:
            self._change_conflict(order_id)
        self._active_change[order_id] = kind
        self._bodies.begin_change(self._order(order_id), return_id, f"return_{kind}")

    @staticmethod
    def _change_conflict(order_id: str) -> None:
        raise ReplicaError(400, "invalid_data", f"Order ({order_id}) already has an existing active order change")

    def _require_change(self, r: dict) -> None:
        """CONFIRMED on real app: return steps need an active order change that belongs to this very return."""
        self._assert_not_canceled(self._order(r["order_id"]))
        if self._bodies.change_owner(r["order_id"]) != r["id"]:
            raise ReplicaError(400, "invalid_data", "An active Order Change is required to proceed")

    def _return_start_receive(self, return_id: str, body: dict) -> dict:
        r = self._return(return_id)
        self._assert_not_canceled(self._order(r["order_id"]))
        if r["order_id"] in self._active_change:
            self._change_conflict(r["order_id"])
        if r["status"] == "open":  # GUESS (an open return always has an active request change, caught above)
            raise ReplicaError(400, "not_allowed", f"Return {return_id} cannot be received in status {r['status']}")
        self._begin_change(r["order_id"], return_id, "receive")  # CONFIRMED: also allowed on an already received return
        self._receiving[return_id] = {"received": {}, "dismissed": {}}
        return {"order": self._bodies.core_order(r["order_id"]), "return": self._bodies.return_(return_id)}

    def _receive_items(self, return_id: str, body: dict, kind: str) -> dict:
        r = self._return(return_id)
        self._require_change(r)  # CONFIRMED on real app
        # CONFIRMED by counterexample: no start-receive is required; the real check is that the item is in the return.
        rec = self._receiving.setdefault(return_id, {"received": {}, "dismissed": {}})
        for it in body.get("items", []):
            rows = self._all("return_item", return_id=return_id, item_id=it["id"])
            if not rows:
                raise ReplicaError(400, "invalid_data", f"Items with ids {it['id']} does not exist in Return with id {return_id}.")
            already = sum(rec[k].get(it["id"], 0) for k in rec)
            if it["quantity"] > sum(ri["quantity"] - ri["received_quantity"] for ri in rows) - already:  # GUESS (rule and message)
                raise ReplicaError(400, "invalid_data", f"Cannot receive more items than requested for item {it['id']}.")
            rec[kind][it["id"]] = rec[kind].get(it["id"], 0) + it["quantity"]
            action = "RECEIVE_RETURN_ITEM" if kind == "received" else "RECEIVE_DAMAGED_RETURN_ITEM"
            self._bodies.action(r["order_id"], return_id, action, it["id"], it["quantity"])
        return self._return_step(return_id)

    def _return_confirm_receive(self, return_id: str, body: dict) -> dict:
        r = self._return(return_id)
        self._require_change(r)  # CONFIRMED on real app: a second confirm without a new change fails
        order = self._order(r["order_id"])
        # CONFIRMED by counterexample: confirming works without a prior start-receive (and on an open return).
        rec = self._receiving.pop(return_id, {"received": {}, "dismissed": {}})
        processed, at = any(items for items in rec.values()), self._now()
        for item_id, qty in self._pending_return_items.pop(return_id, []):
            # CONFIRMED: receiving a return that was never confirmed applies its request, without creating return items
            self._get("order_item", order_id=order["id"], item_id=item_id)["return_requested_quantity"] += qty
            processed = True
        for kind, items in rec.items():
            for item_id, qty in items.items():
                item = self._get("order_item", order_id=order["id"], item_id=item_id)
                item["return_requested_quantity"] -= qty
                left = qty
                for ri in self._all("return_item", return_id=return_id, item_id=item_id):  # GUESS: fill the rows in order
                    n = min(left, ri["quantity"] - ri["received_quantity"])
                    left -= n
                    if n:
                        ri["received_quantity"] += n
                        ri["damaged_quantity"] += n if kind == "dismissed" else 0
                        self._bodies.return_items[ri["id"]] = at
                if kind == "received":
                    item["return_received_quantity"] += qty
                    res = self._get("reservation_item", line_item_id=item_id)
                    level = self._get("inventory_level", inventory_item_id=res["inventory_item_id"], location_id=r["location_id"])
                    level["stocked_quantity"] += qty
                else:  # dismissed = damaged: written off, not restocked
                    item["return_dismissed_quantity"] += qty
                    item["written_off_quantity"] += qty
        # CONFIRMED on real app: a return with items still outstanding is only partially received
        done = all(ri["received_quantity"] >= ri["quantity"] for ri in self._all("return_item", return_id=return_id))
        r["status"] = "received" if done else "partially_received"
        self._bodies.returns[return_id].update(received_at=at if done else None, updated_at=at)
        self._end_change(order["id"])  # confirming ends the order's active change
        if processed:  # CONFIRMED: an empty confirm does not create a new order version
            self._bump_version(order)
        self._recalculate_payment(order["id"])
        return self._return_step(return_id)

    def _recalculate_payment(self, order_id: str) -> None:
        """CONFIRMED by counterexample (empty confirm-receive on an authorized, uncaptured order): the real app
        cancels the authorized payment and opens a new not_paid payment collection for the same amount.
        GUESS: no change when the payment is already captured (consistent with the golden partial returns)."""
        for k, v in list(self.bindings.items()):
            if k.startswith("o") and k[1:].isdigit() and v == order_id:
                pc = self._get("payment_collection", id=self.bindings[f"pc{k[1:]}"])
                pay = self._get("payment", id=self.bindings[f"p{k[1:]}"])
                reopened = self._bodies.collections_of(order_id)[-1]
                if reopened["status"] == "not_paid":  # CONFIRMED: an already reopened collection follows the amount due
                    reopened["amount"] = self._bodies.pending_difference(order_id)
                if pc["status"] == "authorized":
                    pay["canceled_at"] = self._now()
                    pc["status"] = "canceled"
                    new_id, at = self._new_id("pay_col"), self._now()
                    self._bodies.collections[new_id] = {"order_id": order_id, "completed_at": None, "created_at": at, "updated_at": at}
                    self._insert("payment_collection", {"id": new_id, "status": "not_paid",
                                                        "amount": self._bodies.pending_difference(order_id), "authorized_amount": None,
                                                        "captured_amount": None, "refunded_amount": None})

    # -- reads ---------------------------------------------------------------
    @staticmethod
    def _page(key: str, rows: Rows, limit: int) -> dict:
        return {key: rows[:limit], "count": len(rows), "offset": 0, "limit": limit}

    def _list_orders(self, body: dict) -> dict:
        return self._page("orders", [self._bodies.listed_order(o["id"]) for o in self.state["order"]], 15)

    def _get_order(self, order_id: str, body: dict) -> dict:
        self._order(order_id)
        return {"order": self._bodies.admin_order(order_id, full=True)}

    def _get_preview(self, order_id: str, body: dict) -> dict:
        if self._get("order", id=order_id) is None:
            raise ReplicaError(404, "not_found", f"Order with id: {order_id} was not found")
        return {"order": self._bodies.preview(order_id)}

    def _get_payment(self, payment_id: str, body: dict) -> dict:
        if self._get("payment", id=payment_id) is None:
            return {}  # CONFIRMED: Medusa answers 200 with an empty object
        return {"payment": self._bodies.payment(payment_id)}

    def _list_returns(self, body: dict) -> dict:
        return self._page("returns", [self._bodies.return_(r["id"], with_items=False) for r in self.state["return"]], 15)

    def _get_return(self, return_id: str, body: dict) -> dict:
        self._return(return_id)
        return {"return": self._bodies.return_(return_id)}

    def _list_stock_locations(self, body: dict) -> dict:
        return self._page("stock_locations", copy.deepcopy(self._bodies.t["stock_locations"]), 20)
