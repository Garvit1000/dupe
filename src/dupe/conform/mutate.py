"""Token-free trajectory generation: mutate known-good solutions the way real agents slip.

Agents rarely fail randomly; they do the right steps with one slip: a step skipped, done twice, done too early,
the wrong amount, the wrong order. Mutating each task's reference solution (and its traps) produces thousands of
such realistic trajectories by code alone. Each one is graded on the real app and on every simulation with the
same state verifiers, so the benchmark needs no LLM at any point and regenerates identically from a seed.
"""

from __future__ import annotations

import copy
import json
import random
import re
from pathlib import Path
from typing import Callable

from dupe.conform.trust_gap import BACKENDS, Row, _breakdown, _kappa, _wilson, replay_detail
from dupe.envs.tasks_medusa import get_task, task_ids

Act = dict
NUMBERS = (1, 2, 3, 5, 10, 20, 30, 40, 50)
SWAP = {"o1": "o2", "o2": "o1", "li1": "li2", "li2": "li1", "p1": "p2", "p2": "p1", "pc1": "pc2", "pc2": "pc1"}
SYMBOL = re.compile(r"\{([a-z][a-z0-9_]*)\}")
SEED_SYMBOLS = {"o1", "o2", "li1", "li2", "p1", "p2", "pc1", "pc2", "loc1"}
EXTRA_POOL: list[Act] = [
    {"method": "POST", "path": "/admin/payments/{p1}/capture", "body": {}},
    {"method": "POST", "path": "/admin/payments/{p1}/refund", "body": {"amount": 10}},
    {"method": "POST", "path": "/admin/orders/{o1}/cancel", "body": {}},
    {"method": "POST", "path": "/admin/orders/{o1}/fulfillments", "body": {"items": [{"id": "{li1}", "quantity": 1}]}},
    {"method": "POST", "path": "/admin/payments/{p2}/capture", "body": {}},
]


def to_dicts(actions) -> list[Act]:
    return [{"method": a.method, "path": a.path, "body": a.body, **({"bind": a.bind} if a.bind else {})} for a in actions]


def _numbers(a: Act) -> list[tuple[list, object]]:
    """(container, key) pairs holding mutable numbers: refund amounts and item quantities."""
    body = a.get("body") or {}
    out = []
    if "amount" in body:
        out.append((body, "amount"))
    for it in body.get("items", []) if isinstance(body.get("items"), list) else []:
        out.append((it, "quantity"))
    return out


def _m_drop(acts, rng):
    i = rng.randrange(len(acts))
    return acts[:i] + acts[i + 1:]


def _m_duplicate(acts, rng):
    i = rng.randrange(len(acts))
    return acts[:i + 1] + [copy.deepcopy(acts[i])] + acts[i + 1:]


def _m_swap_adjacent(acts, rng):
    if len(acts) < 2:
        return None
    i = rng.randrange(len(acts) - 1)
    return acts[:i] + [acts[i + 1], acts[i]] + acts[i + 2:]


def _m_move_earlier(acts, rng):
    if len(acts) < 2:
        return None
    i = rng.randrange(1, len(acts))
    j = rng.randrange(0, i)
    rest = acts[:i] + acts[i + 1:]
    return rest[:j] + [acts[i]] + rest[j:]


def _m_change_number(acts, rng):
    idx = [i for i, a in enumerate(acts) if _numbers(a)]
    if not idx:
        return None
    out = copy.deepcopy(acts)
    container, key = rng.choice(_numbers(out[rng.choice(idx)]))
    container[key] = rng.choice([n for n in NUMBERS if n != container[key]])
    return out


def _m_retarget(acts, rng):
    out = copy.deepcopy(acts)
    i = rng.randrange(len(out))
    text = SYMBOL.sub(lambda m: "{" + SWAP.get(m.group(1), m.group(1)) + "}", json.dumps(out[i]))
    if text == json.dumps(out[i]):
        return None
    out[i] = json.loads(text)
    return out


def _m_insert_extra(acts, rng):
    i = rng.randrange(len(acts) + 1)
    return acts[:i] + [copy.deepcopy(rng.choice(EXTRA_POOL))] + acts[i:]


MUTATORS: dict[str, Callable] = {
    "drop": _m_drop, "duplicate": _m_duplicate, "swap_adjacent": _m_swap_adjacent, "move_earlier": _m_move_earlier,
    "change_number": _m_change_number, "retarget": _m_retarget, "insert_extra": _m_insert_extra,
}


def well_formed(acts: list[Act]) -> bool:
    """Reject mutants an agent could not produce: using a created symbol (e.g. {r2}) before anything binds it."""
    bound = set(SEED_SYMBOLS)
    for a in acts:
        used = set(SYMBOL.findall(a["path"] + json.dumps(a.get("body"))))
        if not used <= bound:
            return False
        bound |= set((a.get("bind") or {}).keys())
    return bool(acts)


def generate(task_id: str, per_task: int, seed: int) -> list[tuple[str, list[Act]]]:
    """Reference solution + traps + `per_task` distinct well-formed mutants, deterministic for a seed."""
    task = get_task(task_id)
    rng = random.Random(f"{seed}:{task_id}")
    bases = [("reference", to_dicts(task.solution))] + [(f"trap{k}", to_dicts(t)) for k, t in enumerate(task.traps)]
    seen = {json.dumps(acts, sort_keys=True) for _, acts in bases}
    out = list(bases)
    attempts = 0
    while len(out) < len(bases) + per_task and attempts < per_task * 50:
        attempts += 1
        name = rng.choice(sorted(MUTATORS))
        base_name, base = rng.choice(bases)
        acts = MUTATORS[name](copy.deepcopy(base), rng)
        if not acts or not well_formed(acts):
            continue
        key = json.dumps(acts, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        out.append((f"{name}<{base_name}", acts))
    return out


def evaluate(results: Path, per_task: int, seed: int, tasks: list[str] | None = None, log=print,
             suite: str = "core") -> list[Row]:
    """Grade every generated trajectory on all backends; appends to `results` and resumes if it exists."""
    done = {}
    if results.exists():
        for line in results.read_text().splitlines():
            r = json.loads(line)
            done[r["episode"]] = r
    rows: list[Row] = [Row(**{k: v for k, v in r.items() if k != "actions"}) for r in done.values()]
    results.parent.mkdir(parents=True, exist_ok=True)
    for tid in tasks or task_ids(suite):
        for k, (kind, acts) in enumerate(generate(tid, per_task, seed)):
            key = f"{tid}#{k}"
            if key in done:
                continue
            seq = acts + [{"done": True}]
            detail = {be: replay_detail(tid, seq, "dupe", be) for be in BACKENDS}
            rewards = {be: r for be, (r, _) in detail.items()}
            crashes = {be: c for be, (_, c) in detail.items() if c}
            row = Row(key, tid, "generated", -1.0, rewards, kind.split("<")[0], crashes)
            rows.append(row)
            with results.open("a", encoding="utf-8") as f:  # actions stored so any simulator can be rescored later
                f.write(json.dumps({**row.__dict__, "actions": acts}) + "\n")
            log(f"{key:40s} {kind:28s} real {rewards['real']:.0f} dupe {rewards['dupe']:.0f} "
                f"hand-written {rewards['handwritten']:.0f}" + (f"  crashes {crashes}" if crashes else ""))
    return rows


def summarize(rows: list[Row], per_task: int, seed: int) -> str:
    n = len(rows)
    lines = [f"# Mutated-trajectory benchmark (token-free): simulation verdict vs real app", "",
             f"{n} trajectories over {len({r.task for r in rows})} tasks: reference solutions, traps and up to "
             f"{per_task} seeded mutants per task (seed {seed}). Real-app pass rate: "
             f"{sum(r.rewards['real'] for r in rows) / max(n, 1):.0%}.", "",
             "| simulation | agreement with real | false pass (sim 1, real 0) | false fail (sim 0, real 1) | Cohen's kappa |",
             "|---|---|---|---|---|"]
    for sim in ("handwritten", "dupe"):
        pairs = [(r.rewards[sim], r.rewards["real"]) for r in rows]
        agree = sum(a == b for a, b in pairs)
        fp = sum(a == 1 and b == 0 for a, b in pairs)
        ff = sum(a == 0 and b == 1 for a, b in pairs)
        lo, hi = _wilson(agree, n)
        k = _kappa(pairs)
        lines.append(f"| {sim} | {agree}/{n} ({agree / max(n, 1):.1%}, 95% CI {lo:.1%}-{hi:.1%}) | {fp} | {ff} | "
                     f"{'n/a' if k is None else f'{k:.2f}'} |")
    for sim in ("handwritten", "dupe"):
        crashed = sum(1 for r in rows if (r.crashes or {}).get(sim))
        lines.append(f"\n{sim}: crashed (threw an exception) in {crashed} of {n} trajectories")
    lines += _breakdown(rows, "trajectory kind", lambda r: r.agent)
    lines += _breakdown(rows, "task difficulty", lambda r: get_task(r.task).difficulty)
    lines += ["", "## Tasks where a simulation disagrees with the real app", "",
              "| task | trajectories | hand-written wrong | dupe wrong |", "|---|---|---|---|"]
    for tid in dict.fromkeys(r.task for r in rows):
        rs = [r for r in rows if r.task == tid]
        hw = sum(r.rewards["handwritten"] != r.rewards["real"] for r in rs)
        du = sum(r.rewards["dupe"] != r.rewards["real"] for r in rs)
        if hw or du:
            lines.append(f"| {tid} | {len(rs)} | {hw} | {du} |")
    return "\n".join(lines) + "\n"
