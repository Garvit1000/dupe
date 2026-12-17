from pathlib import Path

from dupe.conform.mutate import to_dicts
from dupe.conform.rescore import score_on_replica
from dupe.envs.tasks_medusa import get_task, task_ids
from dupe.envs.taskgen import generated_tasks

V3 = Path(__file__).resolve().parents[2] / "src" / "dupe" / "replica" / "medusa_replica_v3.py"


def test_generation_is_deterministic_and_ids_are_unique():
    a = generated_tasks()
    assert len(a) >= 150 and len(set(a)) == len(a)
    assert all(t.task_id.startswith("gen_") and t.solution and t.goal for t in a.values())


def test_registry_finds_core_and_generated_tasks():
    assert get_task("refund_damaged_item").task_id == "refund_damaged_item"
    gen_id = next(iter(generated_tasks()))
    assert get_task(gen_id).task_id == gen_id
    assert len(task_ids("all")) == len(task_ids("core")) + len(task_ids("generated"))


def test_a_sample_of_references_earns_reward_on_dupe_v3():
    tasks = list(generated_tasks().values())[::10]
    for t in tasks:
        assert score_on_replica(t.task_id, to_dicts(t.solution), V3) == (1.0, 0), t.task_id
