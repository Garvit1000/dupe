"""Planted-bug replicas ("mutants") for the exploration benchmark (blueprint section 9, training data).

Each mutant breaks exactly one rule of the repaired replica. An explorer "kills" a mutant when a sequence it
generated makes the mutant behave differently from the unmodified replica. Everything runs in memory, so
thousands of episodes cost seconds, not hours of real-app calls.

Families (kept separate so train/test splits can hold whole families out later):
  guard   - a check that should reject an action is missing or wrong
  effect  - an accepted action has a wrong or missing side effect
  error   - the right action is rejected, but with the wrong status/type
"""

from __future__ import annotations

from dupe.contracts import Action
from dupe.replica.medusa_replica_repaired import MedusaReplica as Base
from dupe.replica.medusa_replica_repaired import ReplicaError


class RefundNoCap(Base):
    """guard: refunds may exceed the captured amount."""
    family = "guard"

    def _refund(self, payment_id, body):
        pay, pc, order = self._payment_ctx(payment_id)
        saved = pc["captured_amount"]
        pc["captured_amount"] = 10**9  # disables the cap check only
        try:
            return super()._refund(payment_id, body)
        finally:
            pc["captured_amount"] = saved


class CanceledOrderAccepted(Base):
    """guard: actions on a canceled order are not rejected."""
    family = "guard"

    @staticmethod
    def _assert_not_canceled(order):
        return None


class ReturnQtyOffByOne(Base):
    """guard: one more item than was fulfilled may be requested for return."""
    family = "guard"

    def _return_request_items(self, return_id, body):
        r = self._return(return_id)
        items = self._all("order_item", order_id=r["order_id"])
        for i in items:
            i["fulfilled_quantity"] += 1
        try:
            return super()._return_request_items(return_id, body)
        finally:
            for i in items:
                i["fulfilled_quantity"] -= 1


class RestockDamaged(Base):
    """effect: items received as damaged are restocked like intact ones."""
    family = "effect"

    def _return_confirm_receive(self, return_id, body):
        rec = self._receiving.get(return_id)
        if rec:
            for item, qty in rec["dismissed"].items():
                rec["received"][item] = rec["received"].get(item, 0) + qty
            rec["dismissed"] = {}
        return super()._return_confirm_receive(return_id, body)


class NoAutoRefundOnCancel(Base):
    """effect: cancelling a captured order does not refund it."""
    family = "effect"

    def _cancel_order(self, order_id, body):
        saved = {}
        for k, v in self.bindings.items():
            if k.startswith("o") and k[1:].isdigit() and v == order_id:
                pc = self._get("payment_collection", id=self.bindings[f"pc{k[1:]}"])
                saved[id(pc)] = (pc, pc["captured_amount"])
                pc["captured_amount"] = pc["refunded_amount"] or 0  # nothing left to refund
        try:
            return super()._cancel_order(order_id, body)
        finally:
            for pc, captured in saved.values():
                pc["captured_amount"] = captured


class CancelKeepsReservation(Base):
    """effect: cancelling does not release reserved stock."""
    family = "effect"

    def _cancel_order(self, order_id, body):
        levels = [(lvl, lvl["reserved_quantity"]) for _, lvl in self._item_reservations(order_id)]
        out = super()._cancel_order(order_id, body)
        for lvl, reserved in levels:
            lvl["reserved_quantity"] = reserved
        return out


class FulfillNoVersionBump(Base):
    """effect: a fulfillment does not create a new order version."""
    family = "effect"

    def _fulfill(self, order_id, body):
        out = super()._fulfill(order_id, body)
        self._order(order_id)["version"] -= 1
        return out


class OverRefundWrongErrorType(Base):
    """error: an over-refund is rejected with not_allowed instead of invalid_data."""
    family = "error"

    def _refund(self, payment_id, body):
        try:
            return super()._refund(payment_id, body)
        except ReplicaError as e:
            raise ReplicaError(e.status, "not_allowed", e.message) from None


class CaptureNotIdempotent(Base):
    """error: a repeat capture is rejected instead of being a no-op."""
    family = "error"

    def _capture(self, payment_id, body):
        pay, _, _ = self._payment_ctx(payment_id)
        if pay["captured_at"] is not None:
            raise ReplicaError(400, "invalid_data", f"The payment: {payment_id} has already been captured.")
        return super()._capture(payment_id, body)


MUTANTS: dict[str, type] = {cls.__name__: cls for cls in (
    RefundNoCap, CanceledOrderAccepted, ReturnQtyOffByOne, RestockDamaged, NoAutoRefundOnCancel,
    CancelKeepsReservation, FulfillNoVersionBump, OverRefundWrongErrorType, CaptureNotIdempotent)}


def _a(fn, *args) -> Action:
    from dupe.adapters import medusa_golden as g
    return getattr(g, fn)(*args)


# A known killing sequence per mutant: proves each bug is observable at all (benchmark sanity check).
KILL_EXAMPLES: dict[str, list[Action]] = {
    "RefundNoCap": [_a("capture"), _a("refund", 999)],
    "CanceledOrderAccepted": [_a("cancel_order"), _a("fulfill", 1)],
    "ReturnQtyOffByOne": [_a("capture"), _a("fulfill", 1), _a("create_return"), _a("return_items", 2), _a("confirm_return")],
    "RestockDamaged": [_a("capture"), _a("fulfill", 3), _a("create_return"), _a("return_items", 1), _a("confirm_return"),
                       _a("start_receive"), _a("dismiss_items", 1), _a("confirm_receive")],
    "NoAutoRefundOnCancel": [_a("capture"), _a("cancel_order")],
    "CancelKeepsReservation": [_a("cancel_order")],
    "FulfillNoVersionBump": [_a("fulfill", 1)],
    "OverRefundWrongErrorType": [_a("refund", 10)],
    "CaptureNotIdempotent": [_a("capture"), _a("capture")],
}
