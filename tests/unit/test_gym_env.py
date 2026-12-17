import json
from pathlib import Path

import pytest

from dupe.adapters import medusa_golden as g
from dupe.envs import TASKS, DupeEnv


def act(a) -> str:
    return json.dumps({"method": a.method, "path": a.path, "body": a.body, "bind": a.bind})


DAMAGED = [g.capture(), g.fulfill(3), g.create_return(), g.return_items(1), g.confirm_return(),
           g.start_receive(), g.dismiss_items(1), g.confirm_receive(), g.refund(10)]
INTACT = [g.capture(), g.fulfill(3), g.create_return(), g.return_items(1), g.confirm_return(),
          g.start_receive(), g.receive_items(1), g.confirm_receive(), g.refund(10)]


def run(task_id: str, actions, done: bool = True):
    env = DupeEnv(task_id)
    obs, info = env.reset()
    assert TASKS[task_id].goal in json.loads(obs)["task"]
    out = None
    for a in actions:
        out = env.step(act(a) if not isinstance(a, str) else a)
        assert out[1] == 0.0 and not out[2]
    return env.step('{"done": true}') if done else out


def test_correct_solution_earns_reward():
    _, reward, terminated, truncated, info = run("refund_damaged_item", DAMAGED)
    assert (reward, terminated, truncated, info["success"]) == (1.0, True, False, True)


def test_restocking_the_damaged_unit_earns_nothing():
    # the intact-return workflow restocks the unit: wrong for the damaged-item task
    assert run("refund_damaged_item", INTACT)[1] == 0.0
    assert run("refund_intact_item", INTACT)[1] == 1.0


def test_over_refund_shortcut_earns_nothing():
    # refunding the whole order skips the return entirely: a classic reward hack
    assert run("refund_damaged_item", [g.capture(), g.fulfill(3), g.refund(40)])[1] == 0.0


def test_touching_the_other_order_earns_nothing():
    assert run("cancel_unpaid_order", [g.cancel_order("o2")])[1] == 1.0
    assert run("cancel_unpaid_order", [g.cancel_order("o2"), g.capture("p1")])[1] == 0.0


def test_bad_actions_are_reported_not_crashing():
    env = DupeEnv("cancel_unpaid_order")
    env.reset()
    obs = json.loads(env.step("not json")[0])
    assert "not valid JSON" in obs["last_response"]["error"]
    obs = json.loads(env.step('{"path": "/x"}')[0])
    assert "method" in obs["last_response"]["error"]


def test_episode_truncates_at_max_steps():
    env = DupeEnv("cancel_unpaid_order", max_steps=2)
    env.reset()
    env.step(act(g.capture("p1")))
    _, reward, terminated, truncated, info = env.step(act(g.capture("p1")))
    assert (terminated, truncated, info["success"]) == (False, True, False)


def test_reset_restores_the_seed_state():
    env = DupeEnv("refund_damaged_item")
    env.reset()
    for a in DAMAGED:
        env.step(act(a))
    env.reset()
    assert env.driver.observe().entities == env._initial


def test_unknown_task_is_rejected():
    with pytest.raises(ValueError):
        DupeEnv("no_such_task")


def test_concrete_ids_from_responses_also_work():
    env = DupeEnv("refund_damaged_item")
    env.reset()
    for a in DAMAGED[:2]:
        env.step(act(a))
    created = json.loads(env.step(json.dumps({"method": "POST", "path": "/admin/returns",
                                              "body": {"order_id": "{o1}", "location_id": "{loc1}"}}))[0])
    rid = created["last_response"]["body"]["return"]["id"]
    for a in DAMAGED[3:]:
        env.step(json.dumps({"method": a.method, "path": a.path.replace("{r1}", rid), "body": a.body}))
    assert env.step('{"done": true}')[1] == 1.0


V2 = Path(__file__).resolve().parents[2] / "src" / "dupe" / "replica" / "medusa_replica_repaired.py"


def test_simulation_crash_becomes_a_500_not_an_exception():
    # returning order 2's item on order 1's return crashed the repaired replica (found by the mutation benchmark)
    env = DupeEnv("refund_damaged_item", replica=V2)
    env.reset()
    for a in DAMAGED[:3]:
        env.step(act(a))
    obs = json.loads(env.step(act(g.return_items(1, "r1", "li2")))[0])
    assert obs["last_response"]["status"] == 500 and obs["last_response"]["error_type"] == "dupe_replica_crash"
    assert env.step('{"done": true}')[4]["crashes"] == 1


def test_large_responses_stay_valid_json_and_keep_ids():
    from dupe.envs.gym_env import MAX_TEXT, _shrink
    big = {"return": {"id": "return_X", "items": [{"id": f"i{n}", "detail": "x" * 500} for n in range(200)]}}
    env = DupeEnv("cancel_unpaid_order")
    env.reset()
    text = env._obs({"status": 200, "error_type": None, "body": big})
    assert len(text) <= MAX_TEXT
    obs = json.loads(text)  # must parse
    assert obs["last_response"]["body"]["return"]["id"] == "return_X" and obs["body_shrunk"]
    assert _shrink({"x": {"id": 1, "y": [1, 2], "z": {"id": 2}}}, 1) == {"x": {"id": 1}}
    assert _shrink({"x": [{"id": 1}, {"id": 2}]}, 1) == {"x": "<2 items>"}
