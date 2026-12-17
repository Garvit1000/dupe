import json

from dupe.adapters import medusa_golden as g
from dupe.conform.trust_gap import _created_return_ids, _kappa, _wilson, replay
from dupe.envs.tasks_medusa import TASKS


def as_dicts(actions, bind=True):
    return [{"method": a.method, "path": a.path, "body": a.body, **({"bind": a.bind} if bind and a.bind else {})}
            for a in actions]


def test_replay_reproduces_reference_rewards_across_simulations():
    sol = as_dicts(TASKS["refund_damaged_item"].solution) + [{"done": True}]
    assert replay("refund_damaged_item", sol, "handwritten", "dupe") == 1.0
    assert replay("refund_damaged_item", sol, "dupe", "handwritten") == 1.0


def test_replay_maps_concrete_return_ids_between_systems():
    # the agent did not use bind: it copied the return id from the source system's response
    task = "refund_damaged_item"
    acts = as_dicts(TASKS[task].solution, bind=False)
    src_id = _created_return_ids(task, "handwritten", acts)[0]
    concrete = json.loads(json.dumps(acts).replace("{r1}", src_id))
    assert replay(task, concrete, "handwritten", "dupe") == 1.0


def test_known_divergence_shows_up():
    # cancelling a paid order: the hand-written simulation misses the automatic refund
    sol = as_dicts(TASKS["cancel_paid_order"].solution)
    assert replay("cancel_paid_order", sol, "dupe", "dupe") == 1.0
    assert replay("cancel_paid_order", sol, "dupe", "handwritten") == 0.0


def test_statistics():
    assert _kappa([(1, 1), (0, 0), (1, 1), (0, 0)]) == 1.0
    assert _kappa([(1, 0), (0, 1)]) < 0
    lo, hi = _wilson(19, 20)
    assert 0.7 < lo < 0.95 < hi <= 1.0
