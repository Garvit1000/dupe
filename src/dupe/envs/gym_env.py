"""Gymnasium-style environment: an agent completes a task by calling the app's API, on a dupe or on the real app.

    env = DupeEnv("refund_damaged_item")            # fast replica (default)
    env = DupeEnv("refund_damaged_item", backend="real")
    obs, info = env.reset()
    obs, reward, terminated, truncated, info = env.step('{"method": "POST", "path": "/admin/payments/{p1}/capture", "body": {}}')
    ...
    env.step('{"done": true}')                      # agent declares it is finished -> reward 1.0 or 0.0

Actions may use seed symbols ({o1}, {p1}, ...) or concrete IDs from earlier responses. An action may also name what
it creates: {"method": "POST", "path": "/admin/returns", "body": {...}, "bind": {"r1": "return.id"}}.

Observations and actions are JSON strings (gymnasium Text spaces), the natural interface for LLM agents.
The reward is 0 until the episode ends; then it is the task verifier's verdict on the final state.

On a dupe, `env.reset(seed=n)` picks the IDs the app generates: the same seed gives the same IDs. Without a seed the
previous one is kept (0 at first), so episodes are identical by default; pass different seeds to vary them in training.
"""

from __future__ import annotations

import json
import string
from pathlib import Path
from typing import Any

import gymnasium as gym
from gymnasium import spaces

from dupe.contracts import Action
from dupe.envs.tasks_medusa import get_task

MAX_TEXT = 20_000
ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


KEEP_KEYS = ("id", "status", "type", "message", "display_id", "amount", "quantity")


def _shrink(value: Any, depth: int) -> Any:
    """Keep the structure up to `depth`; below it, objects keep only identifying keys and lists keep their length."""
    if isinstance(value, dict):
        if depth <= 0:
            return {k: value[k] for k in KEEP_KEYS if k in value and not isinstance(value[k], (dict, list))}
        return {k: _shrink(v, depth - 1) for k, v in value.items()}
    if isinstance(value, list):
        if depth <= 0:
            return f"<{len(value)} items>"
        return [_shrink(v, depth - 1) for v in value]
    return value


class DupeEnv(gym.Env):
    metadata = {"render_modes": []}

    def __init__(self, task_id: str, backend: str = "replica", replica: Path | None = None, seed_id: str = "s1",
                 max_steps: int = 20) -> None:
        try:
            task = get_task(task_id)
        except KeyError:
            raise ValueError(f"unknown task {task_id!r}") from None
        self.task, self.seed_id, self.max_steps, self.backend = task, seed_id, max_steps, backend
        if backend == "real":
            from dupe.adapters.medusa import MedusaDriver
            self.driver = MedusaDriver()
        elif backend == "replica":
            from dupe.conform.evaluate import load_replica_class
            default = Path(__file__).resolve().parent.parent / "replica" / "medusa_replica_v4.py"
            self.driver = load_replica_class(replica or default)()
        else:
            raise ValueError("backend must be 'replica' or 'real'")
        charset = string.printable
        self.observation_space = spaces.Text(max_length=MAX_TEXT, min_length=0, charset=charset)
        self.action_space = spaces.Text(max_length=MAX_TEXT, min_length=1, charset=charset)
        self._initial: dict = {}
        self._steps = 0
        self.crashes = 0  # simulation exceptions in the current episode (each returned to the agent as a 500)

    def _obs(self, last: dict[str, Any] | None) -> str:
        """Always valid JSON within MAX_TEXT: large response bodies (real orders are big) are shrunk from the deepest
        level up, keeping ids, statuses and messages, instead of being cut mid-string."""
        for depth in (None, 6, 4, 3, 2, 1):
            shown = last if depth is None or not isinstance(last, dict) else {**last, "body": _shrink(last.get("body"), depth)}
            text = json.dumps({"task": self.task.goal, "step": self._steps, "max_steps": self.max_steps,
                               "last_response": shown, **({"body_shrunk": True} if depth else {})}, default=str)
            if len(text) <= MAX_TEXT:
                return text
        return json.dumps({"task": self.task.goal, "step": self._steps, "max_steps": self.max_steps,
                           "last_response": {k: last.get(k) for k in ("status", "error_type")} if isinstance(last, dict) else None,
                           "body_shrunk": True})

    def reset(self, *, seed: int | None = None, options: dict | None = None):
        super().reset(seed=seed)
        if seed is not None and hasattr(self.driver, "id_seed"):
            self.driver.id_seed = seed
        self.driver.reset(self.seed_id)
        self._initial = self.driver.observe().entities
        self._steps = 0
        self.crashes = 0
        return self._obs(None), {"task_id": self.task.task_id, "backend": self.backend}

    def step(self, action: str):
        self._steps += 1
        try:
            a = json.loads(action)
        except json.JSONDecodeError as e:
            return self._finish_or_continue({"error": f"action is not valid JSON: {e}"})
        if a.get("done"):
            return self._end(truncated=False)
        if a.get("method") not in ALLOWED_METHODS or not isinstance(a.get("path"), str):
            return self._finish_or_continue({"error": "action needs 'method' and 'path' (or {\"done\": true})"})
        bind = a.get("bind") or {}  # optional: name a created entity, e.g. {"r1": "return.id"}, then use "{r1}"
        if not (isinstance(bind, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in bind.items())):
            return self._finish_or_continue({"error": "'bind' must map symbol names to response paths"})
        try:
            resp = self.driver.call(Action(method=a["method"], path=a["path"], body=a.get("body"),
                                           params=a.get("params") or {}, bind=bind, label="agent"))
        except Exception as e:  # a simulation bug must not kill the episode; it is recorded as a server error
            if self.backend == "real":
                raise
            self.crashes += 1
            return self._finish_or_continue({"status": 500, "error_type": "dupe_replica_crash", "body": {"message": repr(e)}})
        if hasattr(self.driver, "settle"):
            self.driver.settle(1.0 if self.backend == "real" else 0.0)
        return self._finish_or_continue({"status": resp.status, "error_type": resp.error_type, "body": resp.body})

    def _finish_or_continue(self, last: dict):
        if self._steps >= self.max_steps:
            return self._end(truncated=True, last=last)
        return self._obs(last), 0.0, False, False, {}

    def _end(self, truncated: bool, last: dict | None = None):
        final = self.driver.observe().entities
        success = bool(self.task.verify(self._initial, final, self.driver.bindings))
        return self._obs(last), float(success), not truncated, truncated, {"success": success, "crashes": self.crashes}
