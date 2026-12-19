"""The smart recorder and the cutting of recordings into tests, with dupe v4 in the role of the real app."""
import json

import pytest

from dupe.app import load_app
from dupe.conform.compare import first_divergence
from dupe.conform.evaluate import app_fixture
from dupe.explore.smart import Recorder, Session, Space
from dupe.replica.medusa_replica_v4 import MedusaReplica
from dupe.traces.cases import did_something, split, split_all
from dupe.traces.record import run_sequence

APP = load_app("medusa")


def seed(name):
    return json.loads((APP.seeds_dir / f"{name}.json").read_text())


def record(name="s1", budget=250, rng=0):
    traces = []
    stats = Recorder(APP, seed(name), name, MedusaReplica, rng_seed=rng).run(budget, traces.append)
    return traces, stats


def replayed(trace):
    return run_sequence(MedusaReplica(), system="replica", app=trace.app, app_version=trace.app_version, seed_id=trace.seed_id,
                        sequence_id="q", actions=[s.action for s in trace.steps])


def test_the_recorder_keeps_to_its_budget_and_is_reproducible():
    a, st = record()
    b, _ = record()
    assert st.requests == sum(len(t.steps) for t in a) == 250
    assert [[s.action for s in t.steps] for t in a] == [[s.action for s in t.steps] for t in b]
    assert [[s.action for s in t.steps] for t in record(rng=1)[0]] != [[s.action for s in t.steps] for t in a]


def test_it_tries_every_operation_and_goes_deep():
    traces, st = record(budget=800)
    accepted = {s.action.label for t in traces for s in t.steps if s.response.status == 200}
    assert accepted == set(APP.operations)  # including the end of the return workflow, at least 7 requests in
    assert st.situations > 40 and st.outcomes > 30


@pytest.mark.parametrize("name", ["s1", "s2"])
def test_recordings_replay_exactly(name):
    for t in record(name, 150)[0]:
        assert first_divergence(app_fixture(t), app_fixture(replayed(t))) is None


def test_groups_come_from_the_seed_file_and_stay_together():
    space = Space(APP, seed("s2"))
    assert space.groups[0] == {"order": ["o1"], "item": ["li1", "li1b"], "payment": ["p1"]}
    s = Session(MedusaReplica(), space, "s2")
    ships = {dict(t.choice)["item"] for t in space.tries([], s.driver.bindings) if t.op == "create_fulfillment" and t.group == 0}
    assert ships == {"li1", "li1b", "li2"}  # its own two, and one that belongs to another order
    amounts = {dict(t.choice)["amount"] for t in space.tries([], s.driver.bindings) if t.op == "refund_payment"}
    assert amounts == set(seed("s2")["values"]["amount"])


def test_the_same_situation_is_recognised_for_different_orders():
    space = Space(APP, seed("s1"))
    s = Session(MedusaReplica(), space, "s1")
    assert s.where[0] == s.where[1]
    s.do(next(t for t in space.tries([], s.driver.bindings) if t.op == "capture_payment" and t.group == 0))
    assert s.where[0] != s.where[1]
    s.do(next(t for t in space.tries([], s.driver.bindings) if t.op == "capture_payment" and t.group == 1))
    assert s.where[0] == s.where[1]


def test_each_request_becomes_a_test_that_still_gives_the_recorded_answer():
    traces, _ = record(budget=200)
    tests = split_all(traces)
    assert len(tests) > 100
    for t in tests:
        assert first_divergence(app_fixture(t), app_fixture(replayed(t))) is None, t.sequence_id
    # only the last request of a test may be one that did nothing (whole recordings, kept as a cross-check, aside)
    assert all(did_something(s) for t in tests if "@" in t.sequence_id for s in t.steps[:-1])


def test_a_refused_request_that_changed_something_is_kept():
    """Medusa refuses this cancel but has already refunded the order (see rejected_cancel_captured)."""
    from dupe.adapters.medusa_golden import cancel_order, capture, create_return, fulfill, refund

    t = run_sequence(MedusaReplica(), system="real", app="medusa", app_version="x", seed_id="s1", sequence_id="q",
                     actions=[capture(), fulfill(5), create_return(), cancel_order(), refund(1)])
    last = split(t, full=False)[-1]
    assert [s.action.label for s in last.steps] == ["capture_payment", "create_return", "cancel_order", "refund_payment"]


def test_seeds_differ_in_everything_a_dupe_could_memorise():
    def facts(name):
        state = json.loads((APP.seeds_dir / f"{name}.state.json").read_text())
        return {"prices": {r["unit_price"] for r in state["order_line_item"]}, "quantities": {r["quantity"] for r in state["order_item"]},
                "totals": {r["amount"] for r in state["payment_collection"]}, "orders": len(state["order"])}
    a, b = facts("s1"), facts("s2")
    assert not a["prices"] & b["prices"] and not a["totals"] & b["totals"] and a["orders"] != b["orders"]
