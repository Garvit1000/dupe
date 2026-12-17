import copy
import json
import random

from dupe.conform.mutate import MUTATORS, generate, to_dicts, well_formed
from dupe.conform.trust_gap import replay
from dupe.envs.tasks_medusa import TASKS


def test_generation_is_deterministic_distinct_and_well_formed():
    a = generate("refund_damaged_item", 15, seed=0)
    b = generate("refund_damaged_item", 15, seed=0)
    assert [json.dumps(x[1]) for x in a] == [json.dumps(x[1]) for x in b]
    assert len({json.dumps(x[1], sort_keys=True) for x in a}) == len(a)
    assert all(well_formed(acts) for _, acts in a)
    assert a[0][0] == "reference" and len(a) == 1 + len(TASKS["refund_damaged_item"].traps) + 15
    assert generate("refund_damaged_item", 15, seed=1) != a


def test_every_mutator_changes_a_solution():
    base = to_dicts(TASKS["return_mixed"].solution)
    rng = random.Random(0)
    for name, fn in MUTATORS.items():
        changed = False
        for _ in range(20):
            out = fn(copy.deepcopy(base), rng)
            if out is not None and out != base:
                changed = True
                break
        assert changed, name


def test_symbols_must_be_bound_before_use():
    acts = to_dicts(TASKS["refund_damaged_item"].solution)
    assert well_formed(acts)
    create = next(i for i, a in enumerate(acts) if a.get("bind"))
    assert not well_formed(acts[:create] + acts[create + 1:])  # uses {r1} without creating it


def test_mutants_can_be_graded_on_simulations():
    for kind, acts in generate("cancel_paid_order", 5, seed=0):
        for be in ("dupe", "handwritten"):
            assert replay("cancel_paid_order", acts + [{"done": True}], "dupe", be) in (0.0, 1.0)
