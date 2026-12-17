"""Online exploration: choose each next action from the state the reference system is actually in.

Pieces (blueprint section 9, "Phase D" groundwork):
- abstract_state: a compact, app-specific summary of one order (what a learned policy will also see)
- candidates: every action that can be issued from the current bindings, with a stable key
- policies: RandomPolicy (baseline) and CoveragePolicy (prefer unseen (state, action) pairs)
- run_episode: reset, then pick/execute/observe for N steps, recording a normal Trace
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Any, Protocol

from dupe.adapters import medusa_golden as g
from dupe.contracts import Action, Observation, Step, Trace

REFUND_AMOUNTS = (1, 10, 30, 40, 41, 999)
QUANTITIES = (1, 2, 3, 5)
ORDERS = (1, 2)


# -- abstraction ---------------------------------------------------------------

def _bucket(done: int | None, total: int | None) -> str:
    done, total = done or 0, total or 0
    return "none" if done == 0 else ("full" if done >= total else "part")


def abstract_state(obs: Observation, bindings: dict[str, str], n: int) -> tuple:
    """Summary of order n: (order status, payment status, captured?, refunded, fulfilled, return statuses)."""
    e = obs.entities
    oid, pcid = bindings[f"o{n}"], bindings[f"pc{n}"]
    order = next((r for r in e.get("order", []) if r["id"] == oid), {})
    pc = next((r for r in e.get("payment_collection", []) if r["id"] == pcid), {})
    items = [r for r in e.get("order_item", []) if r["order_id"] == oid]
    fulfilled = _bucket(sum(i["fulfilled_quantity"] for i in items), sum(i["quantity"] for i in items))
    refunded = _bucket(pc.get("refunded_amount"), pc.get("captured_amount"))
    returns = tuple(sorted(r["status"] for r in e.get("return", []) if r["order_id"] == oid))
    return (order.get("status"), pc.get("status"), bool(pc.get("captured_amount")), refunded, fulfilled, returns)


# -- candidates ----------------------------------------------------------------

@dataclass(frozen=True)
class Candidate:
    action: Action
    order: int  # which seed order it targets
    key: tuple  # (label, argument) stable across episodes


def candidates(bindings: dict[str, str], return_order: dict[str, int], next_return: int) -> list[Candidate]:
    out: list[Candidate] = []
    for n in ORDERS:
        o, li, p = f"o{n}", f"li{n}", f"p{n}"
        out.append(Candidate(g.capture(p), n, ("capture_payment", "")))
        out += [Candidate(g.refund(a, p), n, ("refund_payment", a)) for a in REFUND_AMOUNTS]
        out += [Candidate(g.fulfill(q, o, li), n, ("create_fulfillment", q)) for q in QUANTITIES]
        out.append(Candidate(g.cancel_order(o), n, ("cancel_order", "")))
        out.append(Candidate(g.create_return(o, f"r{next_return}"), n, ("create_return", "")))
    for r, n in return_order.items():
        if r not in bindings:  # creation failed; never offer actions on a return that does not exist
            continue
        li = f"li{n}"
        out += [Candidate(g.return_items(q, r, li), n, ("return_request_items", q)) for q in QUANTITIES]
        out += [Candidate(g.receive_items(q, r, li), n, ("return_receive_items", q)) for q in QUANTITIES]
        out += [Candidate(g.dismiss_items(q, r, li), n, ("return_dismiss_items", q)) for q in QUANTITIES]
        out += [Candidate(f(r), n, (f(r).label, "")) for f in (g.confirm_return, g.start_receive, g.confirm_receive)]
    return out


# -- policies ------------------------------------------------------------------

class Policy(Protocol):
    name: str

    def choose(self, cands: list[Candidate], states: dict[int, tuple], rng: random.Random) -> Candidate: ...

    def observe(self, cand: Candidate, state_before: tuple, status: int, state_after: tuple) -> None: ...


class RandomPolicy:
    name = "random"

    def __init__(self) -> None:
        self.transitions: set[tuple] = set()

    def choose(self, cands, states, rng):
        return rng.choice(cands)

    def observe(self, cand, state_before, status, state_after):
        self.transitions.add((state_before, cand.key, status // 100, state_after))


class CoveragePolicy(RandomPolicy):
    """Prefer (abstract state, action key) pairs never tried before; otherwise act randomly."""
    name = "coverage"

    def __init__(self) -> None:
        super().__init__()
        self.tried: set[tuple] = set()

    def choose(self, cands, states, rng):
        fresh = [c for c in cands if (states[c.order], c.key) not in self.tried]
        return rng.choice(fresh or cands)

    def observe(self, cand, state_before, status, state_after):
        super().observe(cand, state_before, status, state_after)
        self.tried.add((state_before, cand.key))


# -- episodes ------------------------------------------------------------------

def run_episode(driver: Any, policy: Policy, rng: random.Random, *, seed_id: str, length: int, system: str,
                sequence_id: str, settle_s: float = 0.0) -> Trace:
    driver.reset(seed_id)
    trace = Trace(system=system, app="medusa", app_version="2.24.1", seed_id=seed_id, sequence_id=sequence_id)
    return_order: dict[str, int] = {}
    before = driver.observe()
    for i in range(length):
        states = {n: abstract_state(before, driver.bindings, n) for n in ORDERS}
        cand = policy.choose(candidates(driver.bindings, return_order, len(return_order) + 1), states, rng)
        if cand.key[0] == "create_return":
            return_order[next(iter(cand.action.bind))] = cand.order
        t0 = time.perf_counter()
        response = driver.call(cand.action)
        elapsed = (time.perf_counter() - t0) * 1000
        if settle_s:
            driver.settle(settle_s)
        after = driver.observe()
        policy.observe(cand, states[cand.order], response.status, abstract_state(after, driver.bindings, cand.order))
        trace.steps.append(Step(index=i, action=cand.action, response=response, before=before, after=after,
                                elapsed_ms=elapsed))
        before = after
    return trace
