"""Tiny HTTP server for task episodes, so any agent (LLM via API, coding agent, a human with curl) can play.

    dupe serve-env --port 8765

    POST /episodes                {"task": "refund_damaged_item", "backend": "dupe" | "handwritten" | "real"}
                                  -> {"episode": "<id>", "observation": {...}}
                                  Optional "seed": the IDs a dupe generates. Random by default, so they differ per episode.
    POST /episodes/<id>/step      {"action": {"method": ..., "path": ..., "body": ..., "bind": ...}} or {"action": {"done": true}}
                                  -> {"observation": {...}, "reward": 0|1, "terminated": bool, "truncated": bool, "info": {...}}
    GET  /episodes/<id>           -> the recorded actions so far (the trajectory)
    GET  /tasks                   -> task ids and goals

Requests are served one at a time: the real backend is a single shared database, so episodes on it must not interleave.
"""

from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from dupe.envs.gym_env import DupeEnv
from dupe.envs.tasks_medusa import TASKS

REPLICAS = {
    "dupe": Path(__file__).resolve().parent.parent / "replica" / "medusa_replica_v4.py",
    "dupe-v2": Path(__file__).resolve().parent.parent / "replica" / "medusa_replica_repaired.py",
    "handwritten": Path(__file__).resolve().parent.parent / "replica" / "medusa_replica.py",
}


class EpisodeStore:
    def __init__(self, trajectory_dir: Path | None = None) -> None:
        self.lock = threading.Lock()
        self.episodes: dict[str, dict] = {}
        self.trajectory_dir = trajectory_dir
        self.active_real: str | None = None  # only one real-app episode may be open at a time

    def create(self, task: str, backend: str, max_steps: int = 20, seed: int | None = None) -> dict:
        if backend == "real":
            if self.active_real and not self.episodes[self.active_real]["done"]:
                raise ValueError(f"a real-app episode is still open ({self.active_real}); finish it first")
            env = DupeEnv(task, backend="real", max_steps=max_steps)
        elif backend in REPLICAS:
            env = DupeEnv(task, backend="replica", replica=REPLICAS[backend], max_steps=max_steps)
        else:
            raise ValueError("backend must be one of: dupe, handwritten, real")
        eid = uuid.uuid4().hex[:10]
        seed = int(eid[:8], 16) if seed is None else seed
        obs, info = env.reset(seed=seed)
        self.episodes[eid] = {"env": env, "task": task, "backend": backend, "seed": seed, "actions": [], "done": False}
        if backend == "real":
            self.active_real = eid
        return {"episode": eid, "observation": json.loads(obs), "info": info}

    def step(self, eid: str, action: dict) -> dict:
        ep = self.episodes.get(eid)
        if ep is None:
            raise KeyError(f"unknown episode {eid}")
        if ep["done"]:
            raise ValueError("episode is finished")
        obs, reward, terminated, truncated, info = ep["env"].step(json.dumps(action))
        ep["actions"].append(action)
        if terminated or truncated:
            ep["done"] = True
            ep["reward"] = reward
            self._save(eid, ep)
        return {"observation": json.loads(obs), "reward": reward, "terminated": terminated, "truncated": truncated,
                "info": info}

    def _save(self, eid: str, ep: dict) -> None:
        if self.trajectory_dir is None:
            return
        self.trajectory_dir.mkdir(parents=True, exist_ok=True)
        record = {"episode": eid, "task": ep["task"], "backend": ep["backend"], "seed": ep["seed"], "reward": ep["reward"],
                  "actions": ep["actions"]}
        with (self.trajectory_dir / "trajectories.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")


def make_handler(store: EpisodeStore):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            parts = self.path.strip("/").split("/")
            if parts == ["tasks"]:
                return self._send(200, {t.task_id: t.goal for t in TASKS.values()})
            if len(parts) == 2 and parts[0] == "episodes" and parts[1] in store.episodes:
                ep = store.episodes[parts[1]]
                return self._send(200, {k: ep[k] for k in ("task", "backend", "actions", "done")})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            parts = self.path.strip("/").split("/")
            try:
                body = self._json()
                with store.lock:
                    if parts == ["episodes"]:
                        return self._send(200, store.create(body["task"], body.get("backend", "dupe"),
                                                            int(body.get("max_steps", 20)), body.get("seed")))
                    if len(parts) == 3 and parts[0] == "episodes" and parts[2] == "step":
                        return self._send(200, store.step(parts[1], body["action"]))
                self._send(404, {"error": "not found"})
            except (KeyError, ValueError, json.JSONDecodeError) as e:
                self._send(400, {"error": str(e)})

        def log_message(self, fmt, *args):  # keep the console quiet
            return

    return Handler


def serve(host: str = "0.0.0.0", port: int = 8765, trajectory_dir: Path | None = None) -> None:
    store = EpisodeStore(trajectory_dir)
    server = ThreadingHTTPServer((host, port), make_handler(store))
    print(f"dupe env server on http://{host}:{port}  (tasks: {', '.join(TASKS)})", flush=True)
    server.serve_forever()
