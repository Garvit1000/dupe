"""Agent tasks for the Medusa seed `s1`, each with a deterministic verifier over the final state.

Rewards are computed from database state, never by an LLM judge. Each verifier also checks that nothing unrelated
changed (the other order and its payment), so "do the task and break something else" earns no reward.
Symbols like {o1} are bound to seed entities; the agent may use them directly in its actions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from dupe.conform.diff import diff, touching
from dupe.contracts import Observation

State = dict[str, list[dict]]


@dataclass(frozen=True)
class Task:
    task_id: str
    goal: str
    verify: Callable[[State, State, dict[str, str]], bool]  # (initial, final, bindings) -> success


def _row(state: State, table: str, **match) -> dict:
    return next((r for r in state.get(table, []) if all(r.get(k) == v for k, v in match.items())), {})


def _stock(state: State, b: dict[str, str], li: str) -> int | None:
    res = _row(state, "reservation_item", line_item_id=b[li])
    lvl = _row(state, "inventory_level", inventory_item_id=res.get("inventory_item_id"), location_id=res.get("location_id"))
    return lvl.get("stocked_quantity")


def _untouched(initial: State, final: State, b: dict[str, str], n: int) -> bool:
    from dupe.adapters.medusa import SCOPE
    ids = {b[f"{k}{n}"] for k in ("o", "li", "pc", "p")}
    return not touching(diff(initial, final, SCOPE), ids)


def _refund_damaged(initial: State, final: State, b: dict[str, str]) -> bool:
    item = _row(final, "order_item", order_id=b["o1"], item_id=b["li1"])
    pc = _row(final, "payment_collection", id=b["pc1"])
    return (item.get("return_dismissed_quantity") == 1 and item.get("fulfilled_quantity") == 3
            and pc.get("refunded_amount") == 10
            and _stock(final, b, "li1") == _stock(initial, b, "li1") - 3  # shipped 3, damaged one not restocked
            and _untouched(initial, final, b, 2))


def _refund_restock(initial: State, final: State, b: dict[str, str]) -> bool:
    item = _row(final, "order_item", order_id=b["o1"], item_id=b["li1"])
    pc = _row(final, "payment_collection", id=b["pc1"])
    return (item.get("return_received_quantity") == 1 and pc.get("refunded_amount") == 10
            and _stock(final, b, "li1") == _stock(initial, b, "li1") - 2  # shipped 3, intact one restocked
            and _untouched(initial, final, b, 2))


def _cancel_unpaid(initial: State, final: State, b: dict[str, str]) -> bool:
    order = _row(final, "order", id=b["o2"])
    pc = _row(final, "payment_collection", id=b["pc2"])
    return (order.get("status") == "canceled" and not pc.get("refunded_amount")
            and _untouched(initial, final, b, 1))


TASKS: dict[str, Task] = {t.task_id: t for t in (
    Task("refund_damaged_item",
         "Order {o1} has 3 units of line item {li1}; its payment {p1} is authorized but not captured. Capture the "
         "payment, ship all 3 units, then the customer returns 1 unit that arrived damaged: process the return "
         "(stock location {loc1}) so the damaged unit is NOT restocked, and refund exactly 10. Do not touch order {o2}.",
         _refund_damaged),
    Task("refund_intact_item",
         "Order {o1} has 3 units of line item {li1}; payment {p1} is authorized. Capture it, ship all 3 units, then "
         "the customer returns 1 unit in good condition: receive it back into stock at location {loc1} and refund "
         "exactly 10. Do not touch order {o2}.",
         _refund_restock),
    Task("cancel_unpaid_order",
         "The customer of order {o2} (payment {p2}, not captured) wants to cancel. Cancel the order without "
         "refunding anything manually. Do not touch order {o1}.",
         _cancel_unpaid),
)}
