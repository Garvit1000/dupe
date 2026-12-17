"""Token-free task generator: hundreds of tasks from templates, each defined by a target end state.

A task family is a parameterised workflow (ship q units, refund a, return r units with d damaged, ...). Each
generated task gets:
  - a goal sentence from a template (no LLM),
  - a declarative target spec per order (captured, refunded, shipped, received, damaged, stock delta, ...),
    turned into a state verifier,
  - a reference solution built programmatically from the same parameters.
The reference solution is only a claim until it earns reward 1 on the real app (`dupe mutate-bench` checks it).
Generation is deterministic: the same code always yields the same task ids and contents.
"""

from __future__ import annotations

import itertools
from functools import lru_cache

from dupe.adapters import medusa_golden as g
from dupe.contracts import Action
from dupe.envs.tasks_medusa import (Task, captured, item, order, pc, refunded, returned, stock_delta, untouched)

QTY = {1: 3, 2: 2}  # seed s1: order 1 = 3 units, order 2 = 2 units, 10 each
TOTAL = {1: 40, 2: 30}  # incl. 10 shipping


def S(n: int) -> dict[str, str]:  # symbols of order n
    return {"o": f"o{n}", "li": f"li{n}", "p": f"p{n}"}


def units(q: int) -> str:
    return f"{q} unit{'s' if q != 1 else ''}"


# -- action builders for order n -------------------------------------------------------------------------------

def cap(n): return g.capture(S(n)["p"])
def ship(n, q): return g.fulfill(q, S(n)["o"], S(n)["li"])
def refund(n, a): return g.refund(a, S(n)["p"])
def cancel(n): return g.cancel_order(S(n)["o"])


def return_steps(n: int, r: str, qty: int, intact: int, damaged: int, refund_amount: int | None,
                 receive: bool = True, refund_early: bool = False) -> list[Action]:
    s = S(n)
    acts = [g.create_return(s["o"], r), g.return_items(qty, r, s["li"]), g.confirm_return(r)]
    if refund_early and refund_amount:
        acts.append(refund(n, refund_amount))
    if receive:
        acts.append(g.start_receive(r))
        if intact:
            acts.append(g.receive_items(intact, r, s["li"]))
        if damaged:
            acts.append(g.dismiss_items(damaged, r, s["li"]))
        acts.append(g.confirm_receive(r))
    if refund_amount and not refund_early:
        acts.append(refund(n, refund_amount))
    return acts


# -- declarative verifier ---------------------------------------------------------------------------------------

def spec_check(specs: dict[int, dict], isolate: bool = True):
    """specs: order n -> expected values; keys: captured, refunded, shipped, intact, damaged, requested,
    canceled (bool), stock (delta), received_returns (count of returns in status received)."""
    def verify(i, f, b):
        for n, sp in specs.items():
            it = item(f, b, n)
            checks = {
                "captured": lambda: captured(f, b, n),
                "refunded": lambda: refunded(f, b, n),
                "shipped": lambda: it.get("fulfilled_quantity"),
                "intact": lambda: returned(f, b, n, "received"),
                "damaged": lambda: returned(f, b, n, "dismissed"),
                "requested": lambda: it.get("return_requested_quantity"),
                "canceled": lambda: order(f, b, n).get("status") == "canceled",
                "stock": lambda: stock_delta(i, f, b, n),
                "received_returns": lambda: sum(1 for r in f.get("return", [])
                                                if r["order_id"] == b[f"o{n}"] and r["status"] == "received"),
            }
            for key, expected in sp.items():
                if checks[key]() != expected:
                    return False
        if isolate:
            for other in (1, 2):
                if other not in specs and not untouched(i, f, b, other):
                    return False
        return True
    return verify


def _goal(text: str, n_touched: set[int]) -> str:
    others = [n for n in (1, 2) if n not in n_touched]
    return text + "".join(f" Do not touch order {{o{n}}}." for n in others)


# -- families ------------------------------------------------------------------------------------------------------

def _ship():
    for n in (1, 2):
        for q in range(1, QTY[n] + 1):
            s = S(n)
            yield Task(f"gen_ship_o{n}_q{q}",
                       _goal(f"Capture payment {{{s['p']}}} of order {{{s['o']}}} and ship exactly {units(q)} of {{{s['li']}}}.", {n}),
                       spec_check({n: {"captured": TOTAL[n], "shipped": q, "stock": -q, "refunded": 0}}),
                       [cap(n), ship(n, q)], [], "standard", ("generated:ship",))


def _refund():
    for n in (1, 2):
        for a in (5, 10, 15, 20, 25, 30, 40):
            if a > TOTAL[n]:
                continue
            s = S(n)
            yield Task(f"gen_refund_o{n}_a{a}",
                       _goal(f"Capture payment {{{s['p']}}} of order {{{s['o']}}}, then refund exactly {a}. "
                             f"Do not ship or cancel anything.", {n}),
                       spec_check({n: {"captured": TOTAL[n], "refunded": a, "shipped": 0, "canceled": False}}),
                       [cap(n), refund(n, a)], [], "standard", ("generated:refund",))


def _return():
    for n in (1, 2):
        for shipped in range(1, QTY[n] + 1):
            for r in range(1, shipped + 1):
                for damaged in range(0, r + 1):
                    for fee in (0, 5):
                        amount = r * 10 - fee
                        intact = r - damaged
                        s = S(n)
                        cond = (f"{units(intact)} in good condition (restock at {{loc1}})" if intact else "") + \
                               (" and " if intact and damaged else "") + \
                               (f"{units(damaged)} damaged (do not restock)" if damaged else "")
                        fee_text = f" minus a restocking fee of {fee}, so refund exactly {amount}" if fee else f", refund exactly {amount}"
                        yield Task(f"gen_return_o{n}_s{shipped}_r{r}_d{damaged}_f{fee}",
                                   _goal(f"Capture {{{s['p']}}} and ship {units(shipped)} of {{{s['li']}}} (order {{{s['o']}}}). "
                                         f"The customer returns {units(r)}: {cond}. Process the return{fee_text}.", {n}),
                                   spec_check({n: {"shipped": shipped, "intact": intact, "damaged": damaged,
                                                   "refunded": amount, "stock": -shipped + intact}}),
                                   [cap(n), ship(n, shipped)] + return_steps(n, "r1", r, intact, damaged, amount),
                                   [], "standard", ("generated:return",))


def _cancel():
    for n in (1, 2):
        s = S(n)
        yield Task(f"gen_cancel_unpaid_o{n}",
                   _goal(f"Cancel order {{{s['o']}}}; its payment {{{s['p']}}} was never captured. Do not capture or refund.", {n}),
                   spec_check({n: {"canceled": True, "captured": 0, "refunded": 0}}),
                   [cancel(n)], [], "standard", ("generated:cancel",))
        for goodwill in (0, 5, 10, 20):
            text = (f"Capture {{{s['p']}}} of order {{{s['o']}}}" + (f", give a goodwill refund of {goodwill}" if goodwill else "")
                    + f", then the customer cancels: cancel the order. The customer must end up refunded exactly {TOTAL[n]} in total.")
            yield Task(f"gen_cancel_paid_o{n}_g{goodwill}", _goal(text, {n}),
                       spec_check({n: {"canceled": True, "refunded": TOTAL[n]}}),
                       [cap(n)] + ([refund(n, goodwill)] if goodwill else []) + [cancel(n)],
                       [], "hard", ("generated:cancel", "cancel_refunds_remainder"))


def _two_returns():
    for first, second in itertools.product(((1, "intact"), (1, "damaged"), (2, "intact"), (2, "damaged")),
                                           ((1, "intact"), (1, "damaged"))):
        if first[0] + second[0] > 3:
            continue
        i1, d1 = (first[0], 0) if first[1] == "intact" else (0, first[0])
        i2, d2 = (second[0], 0) if second[1] == "intact" else (0, second[0])
        total = 10 * (first[0] + second[0])
        yield Task(f"gen_two_returns_{first[0]}{first[1][0]}_{second[0]}{second[1][0]}",
                   _goal(f"Capture {{p1}} and ship all 3 units of {{li1}} (order {{o1}}). Two separate returns arrive: first "
                         f"{units(first[0])} {first[1]}, later {units(second[0])} {second[1]} (restock intact units at {{loc1}}, "
                         f"never damaged ones). Handle them as two separate returns and refund 10 per returned unit ({total} total).", {1}),
                   spec_check({1: {"intact": i1 + i2, "damaged": d1 + d2, "refunded": total, "stock": -3 + i1 + i2,
                                   "received_returns": 2}}),
                   [cap(1), ship(1, 3)] + return_steps(1, "r1", first[0], i1, d1, 10 * first[0])
                   + return_steps(1, "r2", second[0], i2, d2, 10 * second[0]),
                   [], "hard", ("generated:two_returns", "active_change_blocks_order"))


def _return_then_ship_rest():
    for n in (1, 2):
        for shipped in range(1, QTY[n]):
            for cond in ("intact", "damaged"):
                s = S(n)
                intact, damaged = (1, 0) if cond == "intact" else (0, 1)
                rest = QTY[n] - shipped
                yield Task(f"gen_return_then_ship_o{n}_s{shipped}_{cond}",
                           _goal(f"Capture {{{s['p']}}} and ship {units(shipped)} of {{{s['li']}}} (order {{{s['o']}}}). The customer "
                                 f"returns 1 shipped unit, {cond}{' (restock at {loc1})' if cond == 'intact' else ' (do not restock)'}: "
                                 f"refund 10. Then ship the remaining {units(rest)} of the order.", {n}),
                           spec_check({n: {"shipped": QTY[n], "intact": intact, "damaged": damaged, "refunded": 10,
                                           "stock": -QTY[n] + intact}}),
                           [cap(n), ship(n, shipped)] + return_steps(n, "r1", 1, intact, damaged, 10) + [ship(n, rest)],
                           [], "hard", ("generated:return_then_ship", "active_change_blocks_order"))


def _open_return_goodwill():
    for n in (1, 2):
        for r in range(1, QTY[n] + 1):
            for goodwill in (5, 10):
                s = S(n)
                yield Task(f"gen_open_return_goodwill_o{n}_r{r}_g{goodwill}",
                           _goal(f"Capture {{{s['p']}}} and ship all {units(QTY[n])} of {{{s['li']}}} (order {{{s['o']}}}). The customer "
                                 f"will send back {units(r)}: open a return at {{loc1}} for them and confirm the return request "
                                 f"(do not receive yet). Also give a separate goodwill refund of {goodwill}.", {n}),
                           spec_check({n: {"shipped": QTY[n], "requested": r, "intact": 0, "damaged": 0, "refunded": goodwill}}),
                           [cap(n), ship(n, QTY[n])] + return_steps(n, "r1", r, 0, 0, None, receive=False) + [refund(n, goodwill)],
                           [], "hard", ("generated:open_return", "active_change_blocks_order"))


def _early_refund():
    for n in (1, 2):
        for r in range(1, QTY[n] + 1):
            for cond in ("intact", "damaged"):
                s = S(n)
                intact, damaged = (r, 0) if cond == "intact" else (0, r)
                yield Task(f"gen_early_refund_o{n}_r{r}_{cond}",
                           _goal(f"Capture {{{s['p']}}} and ship all {units(QTY[n])} of {{{s['li']}}} (order {{{s['o']}}}). The customer "
                                 f"returns {units(r)}, {cond}. They are impatient: issue the refund of {10 * r} as early in the return "
                                 f"process as the system allows, then finish the return"
                                 f"{' (restock at {loc1})' if cond == 'intact' else ' (do not restock)'}.", {n}),
                           spec_check({n: {"intact": intact, "damaged": damaged, "refunded": 10 * r,
                                           "stock": -QTY[n] + intact}}),
                           [cap(n), ship(n, QTY[n])] + return_steps(n, "r1", r, intact, damaged, 10 * r, refund_early=True),
                           [], "hard", ("generated:early_refund", "active_change_blocks_order"))


def _simple_options(n: int):
    """All single-order sub-tasks for order n: (key, sentence, spec, actions)."""
    for q in range(1, QTY[n] + 1):
        yield (f"ship{q}", f"capture {{p{n}}} and ship {units(q)} of {{li{n}}}", {"captured": TOTAL[n], "shipped": q},
               [cap(n), ship(n, q)])
    for a in (5, 10, 20):
        yield (f"refund{a}", f"capture {{p{n}}} and refund exactly {a} (no shipping)",
               {"captured": TOTAL[n], "refunded": a, "shipped": 0}, [cap(n), refund(n, a)])
    yield ("cancel", "cancel the order (its payment was never captured; do not capture it)",
           {"canceled": True, "captured": 0}, [cancel(n)])


def _combined():
    """Every combination of one sub-task on order 1 and one on order 2 (both orders are touched)."""
    for k, ((k1, t1, sp1, a1), (k2, t2, sp2, a2)) in enumerate(itertools.product(_simple_options(1), _simple_options(2))):
        acts = a1 + a2 if k % 2 == 0 else a2 + a1  # alternate which order is handled first
        yield Task(f"gen_combo_{k1}_{k2}", f"For order {{o1}}: {t1}. For order {{o2}}: {t2}.",
                   spec_check({1: sp1, 2: sp2}, isolate=False), acts, [], "standard", ("generated:combined",))


@lru_cache(maxsize=1)
def generated_tasks() -> dict[str, Task]:
    out: dict[str, Task] = {}
    for fam in (_ship, _refund, _return, _cancel, _two_returns, _return_then_ship_rest, _open_return_goodwill,
                _early_refund, _combined):
        for t in fam():
            out[t.task_id] = t
    return out
