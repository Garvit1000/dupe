"""Trust-gap experiment: does a simulation's verdict on an agent match the real app's verdict?

Agents play tasks on a simulation (the hand-written replica or the dupe); every finished episode is logged as a
trajectory (task, actions, reward). Here each trajectory is replayed, action for action, on the real app and on
every simulation, and the task verifier scores each final state. Replaying the *same* actions isolates the
environment: any disagreement is the simulation's fault, not the agent's.

Returns created during an episode get different IDs on each system, so a POST /admin/returns on the source maps
its returned id to the id created on the target; later actions that mention the source id are rewritten.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from dupe.envs.gym_env import DupeEnv
from dupe.envs.server import REPLICAS

BACKENDS = ("real", "dupe", "handwritten")


def _env(task: str, backend: str) -> DupeEnv:
    if backend == "real":
        return DupeEnv(task, backend="real", max_steps=10_000)
    return DupeEnv(task, backend="replica", replica=REPLICAS[backend], max_steps=10_000)


def _created_return_ids(task: str, backend: str, actions: list[dict], seed: int | None = None) -> list[str | None]:
    """Play actions on `backend` and collect the id of each return created, in order (None if creation failed)."""
    env = _env(task, backend)
    env.reset(seed=seed)
    out: list[str | None] = []
    for a in actions:
        if a.get("done"):
            break
        obs = json.loads(env.step(json.dumps(a))[0])
        if a.get("method") == "POST" and a.get("path") == "/admin/returns":
            body = (obs.get("last_response") or {}).get("body") or {}
            out.append(((body.get("return") or {}).get("id")) if isinstance(body, dict) else None)
    return out


def replay(task: str, actions: list[dict], source: str, target: str, seed: int | None = None) -> float:
    """Reward the target backend gives to the exact action sequence the agent produced on `source`."""
    return replay_detail(task, actions, source, target, seed)[0]


def replay_detail(task: str, actions: list[dict], source: str, target: str, seed: int | None = None) -> tuple[float, int]:
    """(reward, number of simulation crashes) for the action sequence replayed on `target`.
    `seed` is the episode's ID seed, needed to recognise the return IDs the agent saw."""
    src_ids = _created_return_ids(task, source, actions, seed)
    env = _env(task, target)
    env.reset()
    created = 0
    mapping: dict[str, str] = {}
    for a in actions:
        if a.get("done"):
            break
        text = json.dumps(a)
        for s, t in mapping.items():
            text = text.replace(s, t)
        obs = json.loads(env.step(text)[0])
        if a.get("method") == "POST" and a.get("path") == "/admin/returns":
            body = (obs.get("last_response") or {}).get("body") or {}
            tgt = (body.get("return") or {}).get("id") if isinstance(body, dict) else None
            src = src_ids[created] if created < len(src_ids) else None
            if src and tgt:
                mapping[src] = tgt
            created += 1
    _, reward, _, _, info = env.step('{"done": true}')
    return reward, info.get("crashes", 0)


@dataclass
class Row:
    episode: str
    task: str
    played_on: str
    logged_reward: float
    rewards: dict[str, float]
    agent: str = "unknown"  # model or agent family that produced the trajectory
    crashes: dict = field(default_factory=dict)  # backend -> simulation exceptions during the replay


def load_agent_labels(episodes_tsv: Path | None) -> dict[str, str]:
    """episodes.tsv rows: episode, backend, task[, agent label]. Returns episode -> agent label."""
    if episodes_tsv is None or not episodes_tsv.exists():
        return {}
    out = {}
    for line in episodes_tsv.read_text().splitlines():
        parts = line.split("\t")
        if len(parts) >= 4:
            out[parts[0]] = parts[3]
    return out


def run(trajectories: Path, log=print, agents: dict[str, str] | None = None) -> list[Row]:
    rows = []
    for line in trajectories.read_text().splitlines():
        t = json.loads(line)
        rewards = {be: replay(t["task"], t["actions"], t["backend"], be, t.get("seed")) for be in BACKENDS}
        rows.append(Row(t["episode"], t["task"], t["backend"], t["reward"], rewards,
                        (agents or {}).get(t["episode"], "unknown")))
        log(f"{t['backend']:11s} {t['task']:30s} logged {t['reward']:.0f} | "
            + " ".join(f"{be} {r:.0f}" for be, r in rewards.items()))
    return rows


def _kappa(pairs: list[tuple[float, float]]) -> float | None:
    n = len(pairs)
    if n == 0:
        return None
    po = sum(a == b for a, b in pairs) / n
    pa, pb = sum(a for a, _ in pairs) / n, sum(b for _, b in pairs) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return None if math.isclose(pe, 1.0) else (po - pe) / (1 - pe)


def _wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def _breakdown(rows: list[Row], name: str, key) -> list[str]:
    groups: dict[str, list[Row]] = {}
    for r in rows:
        groups.setdefault(key(r), []).append(r)
    if len(groups) < 2:
        return []
    out = ["", f"## By {name}", "",
           f"| {name} | trajectories | real pass rate | hand-written: agree / false pass / false fail | dupe: agree / false pass / false fail |",
           "|---|---|---|---|---|"]
    for g, rs in sorted(groups.items()):
        cells = []
        for sim in ("handwritten", "dupe"):
            agree = sum(r.rewards[sim] == r.rewards["real"] for r in rs)
            fp = sum(r.rewards[sim] == 1 and r.rewards["real"] == 0 for r in rs)
            ff = sum(r.rewards[sim] == 0 and r.rewards["real"] == 1 for r in rs)
            cells.append(f"{agree}/{len(rs)} / {fp} / {ff}")
        out.append(f"| {g} | {len(rs)} | {sum(r.rewards['real'] for r in rs) / len(rs):.0%} | " + " | ".join(cells) + " |")
    return out


def summarize(rows: list[Row]) -> str:
    lines = ["# Trust gap: simulation verdict vs real-app verdict on identical agent trajectories", "",
             f"{len(rows)} agent trajectories ({sum(r.played_on == 'handwritten' for r in rows)} played on the hand-written "
             f"simulation, {sum(r.played_on == 'dupe' for r in rows)} on the dupe), each replayed on all backends.", "",
             "| simulation | agreement with real | false pass (sim 1, real 0) | false fail (sim 0, real 1) | Cohen's kappa |",
             "|---|---|---|---|---|"]
    for sim in ("handwritten", "dupe"):
        pairs = [(r.rewards[sim], r.rewards["real"]) for r in rows]
        n = len(pairs)
        agree = sum(a == b for a, b in pairs)
        fp = sum(a == 1 and b == 0 for a, b in pairs)
        ff = sum(a == 0 and b == 1 for a, b in pairs)
        lo, hi = _wilson(agree, n)
        k = _kappa(pairs)
        lines.append(f"| {sim} | {agree}/{n} ({agree / n:.0%}, 95% CI {lo:.0%}-{hi:.0%}) | {fp} | {ff} | "
                     f"{'n/a' if k is None else f'{k:.2f}'} |")
    lines += ["", "## Verdict as the agent experienced it (each agent judged by the simulation it played on)", "",
              "| played on | episodes | sim said pass | real says pass | sim said pass but real says fail |", "|---|---|---|---|---|"]
    for sim in ("handwritten", "dupe"):
        rs = [r for r in rows if r.played_on == sim]
        lines.append(f"| {sim} | {len(rs)} | {sum(r.rewards[sim] for r in rs):.0f} | {sum(r.rewards['real'] for r in rs):.0f} | "
                     f"{sum(r.rewards[sim] == 1 and r.rewards['real'] == 0 for r in rs)} |")
    lines += _breakdown(rows, "agent", lambda r: r.agent)
    from dupe.envs.tasks_medusa import get_task
    lines += _breakdown(rows, "task difficulty", lambda r: get_task(r.task).difficulty)
    lines += ["", "## Disagreements", "", "| episode | task | played on | real | dupe | hand-written |", "|---|---|---|---|---|---|"]
    for r in rows:
        if len({r.rewards[b] for b in BACKENDS}) > 1:
            lines.append(f"| {r.episode} | {r.task} | {r.played_on} | {r.rewards['real']:.0f} | {r.rewards['dupe']:.0f} | "
                         f"{r.rewards['handwritten']:.0f} |")
    return "\n".join(lines) + "\n"
