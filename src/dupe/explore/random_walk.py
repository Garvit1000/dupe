"""Seeded random-walk sequence generator over Medusa's scoped operations (baseline explorer).

Arguments mix valid and boundary values so failure paths get exercised. Return operations
are only emitted after a return exists in the sequence. This is the "random valid + boundary"
baseline from the blueprint; Hypothesis-based and learned explorers come later.
"""

from __future__ import annotations

import random

from dupe.adapters import medusa_golden as g
from dupe.contracts import Action

REFUND_AMOUNTS = (1, 10, 30, 40, 41, 999)
QUANTITIES = (1, 2, 3, 5)
ORDERS = (("o1", "li1", "p1"), ("o2", "li2", "p2"))


def generate(seed: int, length: int) -> list[Action]:
    rng = random.Random(seed)
    actions: list[Action] = []
    returns: list[tuple[str, str]] = []  # (return symbol, line item symbol)

    def new_return(o: str, li: str) -> Action:
        return g.create_return(o, f"r{len(returns) + 1}")  # unique symbol per sequence

    for _ in range(length):
        o, li, p = rng.choice(ORDERS)
        options = [
            lambda: g.capture(p),
            lambda: g.refund(rng.choice(REFUND_AMOUNTS), p),
            lambda: g.fulfill(rng.choice(QUANTITIES), o, li),
            lambda: g.cancel_order(o),
            lambda: new_return(o, li),
        ]
        if returns:
            r, rli = rng.choice(returns)
            options += [
                lambda: g.return_items(rng.choice(QUANTITIES), r, rli),
                lambda: g.confirm_return(r),
                lambda: g.start_receive(r),
                lambda: g.receive_items(rng.choice(QUANTITIES), r, rli),
                lambda: g.dismiss_items(rng.choice(QUANTITIES), r, rli),
                lambda: g.confirm_receive(r),
            ]
        action = rng.choice(options)()
        if action.label == "create_return":
            returns.append((next(iter(action.bind)), li))
        actions.append(action)
    return actions
