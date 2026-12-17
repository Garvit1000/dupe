import random

import pytest

from dupe.adapters.medusa import SCOPE, SYMBOL
from dupe.conform.compare import first_divergence
from dupe.conform.mutants import KILL_EXAMPLES, MUTANTS
from dupe.explore.online import CoveragePolicy, RandomPolicy, abstract_state, candidates, run_episode
from dupe.replica.medusa_replica_repaired import MedusaReplica
from dupe.traces.fixture import fixture_from_trace
from dupe.traces.record import run_sequence


def _fx(driver_cls, actions):
    t = run_sequence(driver_cls(), system="replica", app="medusa", app_version="2.24.1", seed_id="s1",
                     sequence_id="t", actions=actions)
    return fixture_from_trace(t, SCOPE)


@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_each_mutant_is_killed_by_its_example_and_base_agrees_with_itself(name):
    actions = KILL_EXAMPLES[name]
    base = _fx(MedusaReplica, actions)
    assert first_divergence(base, _fx(MedusaReplica, actions)) is None
    assert first_divergence(base, _fx(MUTANTS[name], actions)) is not None, f"{name} is not observable"


def test_every_mutant_has_a_kill_example():
    assert set(KILL_EXAMPLES) == set(MUTANTS)


def test_abstract_state_of_seed_orders():
    r = MedusaReplica()
    r.reset("s1")
    s = abstract_state(r.observe(), r.bindings, 1)
    assert s == ("pending", "authorized", False, "none", "none", ())


def test_candidates_never_target_missing_returns():
    b = {"o1": "x", "o2": "y"}
    cands = candidates(b, {"r1": 1}, 2)  # r1 was attempted but never bound
    assert not any("{r1}" in c.action.path for c in cands)
    cands = candidates({**b, "r1": "ret"}, {"r1": 1}, 2)
    assert any("{r1}" in c.action.path for c in cands)


@pytest.mark.parametrize("policy_cls", [RandomPolicy, CoveragePolicy])
def test_episodes_are_reproducible_and_use_only_bound_symbols(policy_cls):
    def episode(seed):
        return run_episode(MedusaReplica(), policy_cls(), random.Random(seed), seed_id="s1", length=12,
                           system="replica", sequence_id="e")
    a, b = episode(3), episode(3)
    assert [s.action.model_dump() for s in a.steps] == [s.action.model_dump() for s in b.steps]
    assert all(s.response.status != 0 for s in a.steps), "explorer used an unbound symbol"


def test_coverage_policy_tries_more_distinct_pairs_than_random():
    def pairs(policy_cls):
        p, rng = policy_cls(), random.Random(0)
        for i in range(10):
            run_episode(MedusaReplica(), p, rng, seed_id="s1", length=8, system="replica", sequence_id=str(i))
        return len({(t[0], t[1]) for t in p.transitions})
    assert pairs(CoveragePolicy) > pairs(RandomPolicy)
