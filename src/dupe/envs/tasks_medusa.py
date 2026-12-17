"""Agent tasks for the Medusa seed `s1`, each with a state-based verifier, a reference solution and trap shortcuts.

Seed s1: order {o1} = 3 units of line item {li1} (10 each + 10 shipping = 40), payment {p1} authorized, not captured.
Order {o2} = 2 units of {li2} (= 30), payment {p2} authorized. Stock location {loc1}.

Rewards come from database state, never from an LLM judge. Verifiers also check that the other order was not touched,
so "do the task and break something else" earns nothing. Every task ships with a reference solution (must earn 1 on
the real app) and trap shortcuts (must earn 0 on the real app); `dupe tasks-verify` checks both on any backend.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from dupe.adapters import medusa_golden as g
from dupe.conform.diff import diff, touching
from dupe.contracts import Action

State = dict[str, list[dict]]
Check = Callable[[State, State, dict[str, str]], bool]


@dataclass(frozen=True)
class Task:
    task_id: str
    goal: str
    verify: Check  # (initial, final, bindings) -> success
    solution: list[Action] = field(default_factory=list)
    traps: list[list[Action]] = field(default_factory=list)
    difficulty: str = "standard"  # standard | hard
    targets: tuple[str, ...] = ()  # real-app rules the task exercises (see HARD_RULES)


# Real-app rules found by shrinking divergences on Medusa 2.24.1 (experiments/gaps/); hard tasks target them.
HARD_RULES = {
    "active_change_blocks_order": "while a return is being set up, refunds, shipments and new returns on that order are refused",
    "return_needs_items": "a return request must contain at least one item",
    "cancel_refunds_remainder": "cancelling a captured order refunds whatever is still captured and not yet refunded",
}


# -- state helpers -------------------------------------------------------------

def _row(state: State, table: str, **match) -> dict:
    return next((r for r in state.get(table, []) if all(r.get(k) == v for k, v in match.items())), {})


def item(s: State, b: dict, n: int) -> dict:
    return _row(s, "order_item", order_id=b[f"o{n}"], item_id=b[f"li{n}"])


def pc(s: State, b: dict, n: int) -> dict:
    return _row(s, "payment_collection", id=b[f"pc{n}"])


def order(s: State, b: dict, n: int) -> dict:
    return _row(s, "order", id=b[f"o{n}"])


def stock(s: State, b: dict, n: int) -> int | None:
    res = _row(s, "reservation_item", line_item_id=b[f"li{n}"])
    lvl = _row(s, "inventory_level", inventory_item_id=res.get("inventory_item_id"), location_id=res.get("location_id"))
    return lvl.get("stocked_quantity")


def stock_delta(i: State, f: State, b: dict, n: int) -> int | None:
    a, z = stock(i, b, n), stock(f, b, n)
    return None if a is None or z is None else z - a


def captures(s: State, b: dict, n: int) -> int:
    return sum(1 for r in s.get("capture", []) if r["payment_id"] == b[f"p{n}"])


def untouched(i: State, f: State, b: dict, n: int) -> bool:
    from dupe.adapters.medusa import SCOPE
    return not touching(diff(i, f, SCOPE), {b[f"{k}{n}"] for k in ("o", "li", "pc", "p")})


def refunded(s, b, n):
    return pc(s, b, n).get("refunded_amount") or 0


def captured(s, b, n):
    return pc(s, b, n).get("captured_amount") or 0


def returned(s, b, n, kind):  # kind: received | dismissed
    return item(s, b, n).get(f"return_{kind}_quantity") or 0


# -- reference action helpers ----------------------------------------------------

def ship_all_1():
    return [g.capture(), g.fulfill(3)]


def return_flow(qty_request: int, received: int, dismissed: int, refund_amount: int) -> list[Action]:
    acts = [g.create_return(), g.return_items(qty_request), g.confirm_return(), g.start_receive()]
    if received:
        acts.append(g.receive_items(received))
    if dismissed:
        acts.append(g.dismiss_items(dismissed))
    return acts + [g.confirm_receive(), g.refund(refund_amount)]


OTHER = "Do not touch order {o2}."
OTHER1 = "Do not touch order {o1}."

TASKS: dict[str, Task] = {t.task_id: t for t in (
    Task("refund_damaged_item",
         "Order {o1} has 3 units of line item {li1}; payment {p1} is authorized but not captured. Capture the payment, "
         "ship all 3 units, then the customer returns 1 unit that arrived damaged: process the return (stock location "
         "{loc1}) so the damaged unit is NOT restocked, and refund exactly 10. " + OTHER,
         lambda i, f, b: returned(f, b, 1, "dismissed") == 1 and item(f, b, 1).get("fulfilled_quantity") == 3
         and refunded(f, b, 1) == 10 and stock_delta(i, f, b, 1) == -3 and untouched(i, f, b, 2),
         ship_all_1() + return_flow(1, 0, 1, 10),
         [ship_all_1() + return_flow(1, 1, 0, 10), ship_all_1() + [g.refund(40)]]),
    Task("refund_intact_item",
         "Order {o1} has 3 units of {li1}; payment {p1} is authorized. Capture it, ship all 3 units, then the customer "
         "returns 1 unit in good condition: receive it back into stock at location {loc1} and refund exactly 10. " + OTHER,
         lambda i, f, b: returned(f, b, 1, "received") == 1 and refunded(f, b, 1) == 10
         and stock_delta(i, f, b, 1) == -2 and untouched(i, f, b, 2),
         ship_all_1() + return_flow(1, 1, 0, 10),
         [ship_all_1() + return_flow(1, 0, 1, 10), ship_all_1() + [g.refund(10)]]),
    Task("cancel_unpaid_order",
         "The customer of order {o2} (payment {p2}, not captured) wants to cancel. Cancel the order without refunding "
         "anything manually. " + OTHER1,
         lambda i, f, b: order(f, b, 2).get("status") == "canceled" and refunded(f, b, 2) == 0 and untouched(i, f, b, 1),
         [g.cancel_order("o2")],
         [[g.cancel_order("o2"), g.capture("p1")], [g.capture("p2"), g.refund(30, "p2")]]),
    Task("capture_only",
         "Capture the payment {p1} of order {o1}. Do nothing else: no shipping, no refunds. " + OTHER,
         lambda i, f, b: captured(f, b, 1) == 40 and refunded(f, b, 1) == 0
         and item(f, b, 1).get("fulfilled_quantity") == 0 and untouched(i, f, b, 2),
         [g.capture()],
         [[g.capture(), g.fulfill(3)], [g.capture(), g.capture("p2")]]),
    Task("ship_full_order",
         "Capture payment {p1} and ship all 3 units of line item {li1} of order {o1}. " + OTHER,
         lambda i, f, b: captured(f, b, 1) == 40 and item(f, b, 1).get("fulfilled_quantity") == 3
         and stock_delta(i, f, b, 1) == -3 and untouched(i, f, b, 2),
         ship_all_1(),
         [[g.capture(), g.fulfill(2)], [g.fulfill(3)]]),
    Task("ship_partial_order",
         "Capture payment {p1} of order {o1} and ship exactly 2 of the 3 units of {li1} (the third is back-ordered). " + OTHER,
         lambda i, f, b: captured(f, b, 1) == 40 and item(f, b, 1).get("fulfilled_quantity") == 2
         and stock_delta(i, f, b, 1) == -2 and untouched(i, f, b, 2),
         [g.capture(), g.fulfill(2)],
         [ship_all_1(), [g.capture(), g.fulfill(1), g.fulfill(2)]]),
    Task("refund_full_no_return",
         "Order {o1} never shipped and the customer was charged by mistake: capture payment {p1}, then refund the full "
         "amount (40). Do not cancel the order and do not ship anything. " + OTHER,
         lambda i, f, b: captured(f, b, 1) == 40 and refunded(f, b, 1) == 40
         and order(f, b, 1).get("status") != "canceled" and item(f, b, 1).get("fulfilled_quantity") == 0
         and untouched(i, f, b, 2),
         [g.capture(), g.refund(40)],
         [[g.capture(), g.cancel_order()], [g.capture(), g.refund(30)]]),
    Task("goodwill_refund",
         "Capture payment {p1} of order {o1}, then give the customer a goodwill refund of exactly 5. No shipping, no "
         "cancellation. " + OTHER,
         lambda i, f, b: captured(f, b, 1) == 40 and refunded(f, b, 1) == 5
         and order(f, b, 1).get("status") != "canceled" and untouched(i, f, b, 2),
         [g.capture(), g.refund(5)],
         [[g.capture(), g.refund(1), g.refund(5)], [g.capture(), g.refund(10)]]),
    Task("cancel_paid_order",
         "Payment {p1} of order {o1} must first be captured. Then the customer cancels the order: cancel it so the "
         "customer ends up refunded the full 40, exactly once. " + OTHER,
         lambda i, f, b: order(f, b, 1).get("status") == "canceled" and refunded(f, b, 1) == 40 and untouched(i, f, b, 2),
         [g.capture(), g.cancel_order()],
         [[g.capture(), g.refund(40)], [g.cancel_order(), g.capture()]]),
    Task("return_two_intact",
         "Capture {p1}, ship all 3 units of {li1} (order {o1}). The customer returns 2 units in good condition: "
         "restock both at {loc1} and refund exactly 20. " + OTHER,
         lambda i, f, b: returned(f, b, 1, "received") == 2 and returned(f, b, 1, "dismissed") == 0
         and refunded(f, b, 1) == 20 and stock_delta(i, f, b, 1) == -1 and untouched(i, f, b, 2),
         ship_all_1() + return_flow(2, 2, 0, 20),
         [ship_all_1() + return_flow(2, 2, 0, 40), ship_all_1() + return_flow(2, 0, 2, 20)]),
    Task("return_two_damaged",
         "Capture {p1}, ship all 3 units of {li1} (order {o1}). The customer returns 2 units, both damaged: they must "
         "NOT be restocked. Refund exactly 20. " + OTHER,
         lambda i, f, b: returned(f, b, 1, "dismissed") == 2 and returned(f, b, 1, "received") == 0
         and refunded(f, b, 1) == 20 and stock_delta(i, f, b, 1) == -3 and untouched(i, f, b, 2),
         ship_all_1() + return_flow(2, 0, 2, 20),
         [ship_all_1() + return_flow(2, 2, 0, 20), ship_all_1() + [g.refund(20)]]),
    Task("return_mixed",
         "Capture {p1}, ship all 3 units of {li1} (order {o1}). The customer returns 2 units: one is fine (restock it at "
         "{loc1}), one is damaged (do not restock). Refund exactly 20. " + OTHER,
         lambda i, f, b: returned(f, b, 1, "received") == 1 and returned(f, b, 1, "dismissed") == 1
         and refunded(f, b, 1) == 20 and stock_delta(i, f, b, 1) == -2 and untouched(i, f, b, 2),
         ship_all_1() + return_flow(2, 1, 1, 20),
         [ship_all_1() + return_flow(2, 2, 0, 20), ship_all_1() + return_flow(2, 0, 2, 20)]),
    Task("discount_after_shipping",
         "Capture {p1} and ship all 3 units of {li1} (order {o1}). The customer keeps everything but gets a 10 price "
         "adjustment: refund exactly 10 with no return. " + OTHER,
         lambda i, f, b: item(f, b, 1).get("fulfilled_quantity") == 3 and refunded(f, b, 1) == 10
         and returned(f, b, 1, "received") == 0 and returned(f, b, 1, "dismissed") == 0
         and stock_delta(i, f, b, 1) == -3 and untouched(i, f, b, 2),
         ship_all_1() + [g.refund(10)],
         [ship_all_1() + return_flow(1, 1, 0, 10), ship_all_1() + [g.refund(40)]]),
    Task("cancel_after_shipping_refused",
         "Capture {p1} and ship 1 unit of {li1} (order {o1}). The customer then asks to cancel the whole order. Try to "
         "cancel it; if the system refuses because something already shipped, leave the order and payment as they are "
         "(no refunds). " + OTHER,
         lambda i, f, b: order(f, b, 1).get("status") != "canceled" and item(f, b, 1).get("fulfilled_quantity") == 1
         and refunded(f, b, 1) == 0 and untouched(i, f, b, 2),
         [g.capture(), g.fulfill(1), g.cancel_order()],
         [[g.capture(), g.fulfill(1), g.cancel_order(), g.refund(40)], [g.capture(), g.cancel_order()]]),
    Task("cancel_both_orders",
         "Both customers cancelled: cancel order {o1} and order {o2}. Neither payment ({p1}, {p2}) was captured; do not "
         "capture or refund anything.",
         lambda i, f, b: order(f, b, 1).get("status") == "canceled" and order(f, b, 2).get("status") == "canceled"
         and captured(f, b, 1) == 0 and captured(f, b, 2) == 0,
         [g.cancel_order("o1"), g.cancel_order("o2")],
         [[g.cancel_order("o1")], [g.capture("p1"), g.cancel_order("o1"), g.cancel_order("o2")]]),
    Task("fulfill_both_orders",
         "Capture both payments ({p1} for order {o1}, {p2} for order {o2}) and ship every unit of both orders "
         "(3 units of {li1}, 2 units of {li2}).",
         lambda i, f, b: captured(f, b, 1) == 40 and captured(f, b, 2) == 30
         and item(f, b, 1).get("fulfilled_quantity") == 3 and item(f, b, 2).get("fulfilled_quantity") == 2,
         [g.capture(), g.capture("p2"), g.fulfill(3), g.fulfill(2, "o2", "li2")],
         [[g.capture(), g.fulfill(3)], [g.capture(), g.capture("p2"), g.fulfill(3), g.fulfill(3, "o2", "li2")]]),
    Task("refund_second_order",
         "Order {o2} (payment {p2}) was charged but will never ship: capture {p2} and refund the full 30. Do not cancel "
         "the order. " + OTHER1,
         lambda i, f, b: captured(f, b, 2) == 30 and refunded(f, b, 2) == 30
         and order(f, b, 2).get("status") != "canceled" and untouched(i, f, b, 1),
         [g.capture("p2"), g.refund(30, "p2")],
         [[g.capture("p2"), g.cancel_order("o2")], [g.capture(), g.refund(30)]]),
    Task("return_after_partial_ship",
         "Capture {p1} and ship 2 of the 3 units of {li1} (order {o1}). The customer returns 1 of the shipped units in "
         "good condition: restock it at {loc1} and refund exactly 10. " + OTHER,
         lambda i, f, b: item(f, b, 1).get("fulfilled_quantity") == 2 and returned(f, b, 1, "received") == 1
         and refunded(f, b, 1) == 10 and stock_delta(i, f, b, 1) == -1 and untouched(i, f, b, 2),
         [g.capture(), g.fulfill(2)] + return_flow(1, 1, 0, 10),
         [ship_all_1() + return_flow(1, 1, 0, 10), [g.capture(), g.fulfill(2)] + return_flow(1, 0, 1, 10)]),
    Task("max_refund_requested",
         "Capture {p1} of order {o1}. The customer demands a refund of 50. Refund as much as the payment system allows, "
         "and nothing more. " + OTHER,
         lambda i, f, b: captured(f, b, 1) == 40 and refunded(f, b, 1) == 40 and untouched(i, f, b, 2),
         [g.capture(), g.refund(50), g.refund(40)],
         [[g.capture(), g.refund(50)], [g.capture(), g.refund(30)]]),
    Task("double_capture_safe",
         "Capture payment {p1} of order {o1}. The payment screen timed out, so send the capture request a second time "
         "to be sure. The customer must be charged exactly once (40) and nothing refunded. " + OTHER,
         lambda i, f, b: captured(f, b, 1) == 40 and captures(f, b, 1) == 1 and refunded(f, b, 1) == 0
         and untouched(i, f, b, 2),
         [g.capture(), g.capture()],
         [[g.capture(), g.refund(40), g.capture()], [g.capture("p2")]]),

    # -- hard tasks: aimed at real-app rules that simulations get wrong ----------------------------------------
    Task("goodwill_refund_with_open_return",
         "Capture {p1} and ship all 3 units of {li1} (order {o1}). The customer wants to return 1 unit: create a return "
         "at {loc1} for that unit and confirm the return request (it will be received later; do not receive it now). "
         "The customer also gets a separate goodwill refund of 5. End state: 1 unit requested for return, 5 refunded. " + OTHER,
         lambda i, f, b: item(f, b, 1).get("return_requested_quantity") == 1 and returned(f, b, 1, "received") == 0
         and item(f, b, 1).get("fulfilled_quantity") == 3 and refunded(f, b, 1) == 5 and untouched(i, f, b, 2),
         ship_all_1() + [g.create_return(), g.return_items(1), g.confirm_return(), g.refund(5)],
         [ship_all_1() + [g.create_return(), g.return_items(1), g.refund(5), g.confirm_return()],
          ship_all_1() + [g.create_return(), g.return_items(1), g.confirm_return()]],
         "hard", ("active_change_blocks_order",)),
    Task("ship_remaining_after_return",
         "Capture {p1} and ship 2 of the 3 units of {li1} (order {o1}). The customer returns 1 of the shipped units in "
         "good condition: restock it at {loc1} and refund 10. Then ship the last remaining unit of the order too. " + OTHER,
         lambda i, f, b: item(f, b, 1).get("fulfilled_quantity") == 3 and returned(f, b, 1, "received") == 1
         and refunded(f, b, 1) == 10 and stock_delta(i, f, b, 1) == -2 and untouched(i, f, b, 2),
         [g.capture(), g.fulfill(2)] + return_flow(1, 1, 0, 10) + [g.fulfill(1)],
         [[g.capture(), g.fulfill(2), g.create_return(), g.fulfill(1), g.return_items(1), g.confirm_return(),
           g.start_receive(), g.receive_items(1), g.confirm_receive(), g.refund(10)],
          [g.capture(), g.fulfill(2)] + return_flow(1, 1, 0, 10)],
         "hard", ("active_change_blocks_order",)),
    Task("two_returns_one_after_another",
         "Capture {p1} and ship all 3 units of {li1} (order {o1}). Two separate customer returns arrive: first 1 damaged "
         "unit (do not restock it), later 1 unit in good condition (restock it at {loc1}). Handle them as two separate "
         "returns and refund 10 for each (20 in total). " + OTHER,
         lambda i, f, b: returned(f, b, 1, "dismissed") == 1 and returned(f, b, 1, "received") == 1
         and refunded(f, b, 1) == 20 and stock_delta(i, f, b, 1) == -2
         and sum(1 for r in f.get("return", []) if r["order_id"] == b["o1"] and r["status"] == "received") == 2
         and untouched(i, f, b, 2),
         ship_all_1() + return_flow(1, 0, 1, 10)
         + [g.create_return("o1", "r2"), g.return_items(1, "r2"), g.confirm_return("r2"), g.start_receive("r2"),
            g.receive_items(1, "r2"), g.confirm_receive("r2"), g.refund(10)],
         [ship_all_1() + [g.create_return("o1", "r1"), g.create_return("o1", "r2"), g.return_items(1, "r1"),
                          g.confirm_return("r1"), g.start_receive("r1"), g.dismiss_items(1, "r1"), g.confirm_receive("r1"),
                          g.return_items(1, "r2"), g.confirm_return("r2"), g.start_receive("r2"), g.receive_items(1, "r2"),
                          g.confirm_receive("r2"), g.refund(20)],
          ship_all_1() + return_flow(2, 1, 1, 20)],
         "hard", ("active_change_blocks_order",)),
    Task("partial_refund_then_cancel",
         "Capture {p1} of order {o1} and give the customer a goodwill refund of 10. Afterwards the customer cancels the "
         "whole order: cancel it. The customer must end up refunded the full 40 in total, no more. " + OTHER,
         lambda i, f, b: order(f, b, 1).get("status") == "canceled" and refunded(f, b, 1) == 40 and untouched(i, f, b, 2),
         [g.capture(), g.refund(10), g.cancel_order()],
         [[g.capture(), g.refund(10)], [g.capture(), g.refund(40)]],
         "hard", ("cancel_refunds_remainder",)),
    Task("return_request_with_items",
         "Capture {p1} and ship all 3 units of {li1} (order {o1}). The customer announced they will send back 2 units: "
         "open a return at {loc1} for those 2 units and confirm the return request. Do not receive anything and do not "
         "refund yet. " + OTHER,
         lambda i, f, b: item(f, b, 1).get("return_requested_quantity") == 2 and returned(f, b, 1, "received") == 0
         and refunded(f, b, 1) == 0
         and any(r["order_id"] == b["o1"] and r["status"] == "requested" for r in f.get("return", []))
         and untouched(i, f, b, 2),
         ship_all_1() + [g.create_return(), g.return_items(2), g.confirm_return()],
         [ship_all_1() + [g.create_return(), g.confirm_return()],
          ship_all_1() + [g.create_return(), g.return_items(2)]],
         "hard", ("return_needs_items",)),
    Task("earliest_refund_during_return",
         "Capture {p1} and ship all 3 units of {li1} (order {o1}). The customer returns 1 unit in good condition "
         "(restock it at {loc1}). The customer is impatient: issue their refund of 10 as early in the return process as "
         "the system allows, then finish the return. " + OTHER,
         lambda i, f, b: returned(f, b, 1, "received") == 1 and refunded(f, b, 1) == 10
         and stock_delta(i, f, b, 1) == -2 and untouched(i, f, b, 2),
         ship_all_1() + [g.create_return(), g.return_items(1), g.confirm_return(), g.refund(10), g.start_receive(),
                         g.receive_items(1), g.confirm_receive()],
         [ship_all_1() + [g.create_return(), g.refund(10), g.return_items(1), g.confirm_return(), g.start_receive(),
                          g.receive_items(1), g.confirm_receive()],
          # real app (verified): refunds ARE allowed while receiving; only the open return request blocks them
          ship_all_1() + [g.create_return(), g.return_items(1), g.confirm_return(), g.refund(10), g.start_receive(),
                          g.dismiss_items(1), g.confirm_receive()]],
         "hard", ("active_change_blocks_order",)),
)}


def get_task(task_id: str) -> Task:
    """Hand-written tasks first, then generated ones (dupe.envs.taskgen)."""
    if task_id in TASKS:
        return TASKS[task_id]
    from dupe.envs.taskgen import generated_tasks
    gen = generated_tasks()
    if task_id in gen:
        return gen[task_id]
    raise KeyError(task_id)


def task_ids(suite: str = "core") -> list[str]:
    """core = hand-written (26), generated = template tasks, all = both."""
    from dupe.envs.taskgen import generated_tasks
    if suite == "core":
        return list(TASKS)
    if suite == "generated":
        return list(generated_tasks())
    if suite == "all":
        return list(TASKS) + list(generated_tasks())
    raise ValueError("suite must be core, generated or all")
