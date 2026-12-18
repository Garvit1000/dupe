import json
from pathlib import Path

import pytest

from dupe.envs.gym_env import DupeEnv
from dupe.replica.medusa_replica_v4 import MedusaReplica, seed_state_path
from dupe.replica.ulid import UlidGenerator
from dupe.traces.canonical import DEFAULT_ID_PATTERN, EMBEDDED_ID_PATTERN

RET = {"method": "POST", "path": "/admin/returns", "body": {"order_id": "{o1}", "location_id": "{loc1}"}}


def ids(seed=0, n=500):
    gen = UlidGenerator(seed_state_path("s1").read_text(), seed)
    return [gen.new("return") for _ in range(n)]


def return_id(env, **kw):
    env.reset(**kw)
    return json.loads(env.step(json.dumps(RET))[0])["last_response"]["body"]["return"]["id"]


def test_ids_have_the_real_shape_and_are_unique():
    made = ids()
    assert all(DEFAULT_ID_PATTERN.match(i) for i in made)
    assert len(set(made)) == len(made)


def test_ids_sort_in_creation_order_and_after_every_seed_id():
    made = ids()
    assert made == sorted(made)
    seed_ulids = [i.rsplit("_", 1)[1] for i in EMBEDDED_ID_PATTERN.findall(seed_state_path("s1").read_text())]
    assert made[0].rsplit("_", 1)[1] > max(seed_ulids)


def test_ids_do_not_look_sequential():
    tails = [i[-16:] for i in ids()]
    assert all(len(set(column)) > 20 for column in zip(*tails))  # every random position really varies


def test_ids_are_reproducible_from_the_seed():
    assert ids(seed=1) == ids(seed=1)
    assert ids(seed=1) != ids(seed=2)


def test_a_seed_state_without_ulids_is_rejected():
    with pytest.raises(ValueError):
        UlidGenerator("{}")


def test_env_seed_controls_ids():
    env = DupeEnv("refund_damaged_item")
    default = return_id(env)
    assert return_id(env) == default
    assert return_id(env, seed=7) == return_id(env, seed=7) != default


def test_env_seed_is_ignored_by_replicas_without_id_seeds():
    v3 = Path(__file__).resolve().parents[2] / "src" / "dupe" / "replica" / "medusa_replica_v3.py"
    env = DupeEnv("refund_damaged_item", replica=v3)
    assert return_id(env, seed=7) == return_id(env)


def test_replica_reset_restarts_the_id_sequence():
    r = MedusaReplica(id_seed=3)
    r.reset("s1")
    first = [r._new_id("capt"), r._new_id("ref")]
    r.reset("s1")
    assert [r._new_id("capt"), r._new_id("ref")] == first


def test_reset_restores_the_seed_state_after_changes():
    r = MedusaReplica()
    r.reset("s1")
    before, bindings = r.observe().entities, dict(r.bindings)
    r.state["order"][0]["status"] = "canceled"
    r.bindings["r1"] = "x"
    r.reset("s1")
    assert r.observe().entities == before
    assert r.bindings == bindings
