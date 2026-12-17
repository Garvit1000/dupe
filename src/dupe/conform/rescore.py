"""Score any simulator against stored real-app verdicts in seconds (no real app needed).

The expensive part of a fidelity benchmark is running every trajectory on the real application. That is done once
(`dupe mutate-bench`), and the real verdicts are stored. A new simulator (a repaired dupe, someone else's simulator)
is then scored by replaying the same trajectories on it alone, and compared with any other simulator on the *same*
trajectories with McNemar's exact test (the standard paired test for two judges of the same cases).
"""

from __future__ import annotations

import json
from math import comb
from pathlib import Path

from dupe.conform.mutate import generate
from dupe.conform.trust_gap import _kappa, _wilson
from dupe.envs.gym_env import DupeEnv


def score_on_replica(task: str, actions: list[dict], replica: Path) -> tuple[float, int]:
    env = DupeEnv(task, backend="replica", replica=replica, max_steps=10_000)
    env.reset()
    for a in actions:
        if a.get("done"):
            break
        env.step(json.dumps(a))
    _, reward, _, _, info = env.step('{"done": true}')
    return reward, info.get("crashes", 0)


def load(results: Path, per_task: int, seed: int) -> list[dict]:
    """Stored rows, each with its action sequence (stored, or regenerated deterministically from the seed)."""
    rows = [json.loads(l) for l in results.read_text().splitlines() if l.strip()]
    cache: dict[str, list] = {}
    for r in rows:
        if r.get("actions") is None:
            task, k = r["episode"].rsplit("#", 1)
            if task not in cache:
                cache[task] = generate(task, per_task, seed)
            r["actions"] = cache[task][int(k)][1]
    return rows


def mcnemar(a_correct: list[bool], b_correct: list[bool]) -> tuple[int, int, float]:
    """(cases only A got right, cases only B got right, exact two-sided p-value)."""
    b = sum(x and not y for x, y in zip(a_correct, b_correct))
    c = sum(y and not x for x, y in zip(a_correct, b_correct))
    n = b + c
    if n == 0:
        return b, c, 1.0
    p = sum(comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n
    return b, c, min(1.0, 2 * p)


def rescore(rows: list[dict], candidates: dict[str, Path], log=print) -> dict[str, list[tuple[float, int]]]:
    out: dict[str, list[tuple[float, int]]] = {}
    for name, path in candidates.items():
        out[name] = [score_on_replica(r["task"], r["actions"], path) for r in rows]
        log(f"scored {name}: {len(rows)} trajectories")
    return out


def report(rows: list[dict], scores: dict[str, list[tuple[float, int]]], baselines: tuple[str, ...] = ("handwritten", "dupe")) -> str:
    real = [r["rewards"]["real"] for r in rows]
    judges: dict[str, list[float]] = {b: [r["rewards"][b] for r in rows] for b in baselines}
    crashes: dict[str, int] = {b: sum(1 for r in rows if (r.get("crashes") or {}).get(b)) for b in baselines}
    for name, vals in scores.items():
        judges[name] = [v for v, _ in vals]
        crashes[name] = sum(1 for _, c in vals if c)
    n = len(rows)
    lines = [f"# Rescore against stored real-app verdicts ({n} trajectories, real pass rate {sum(real) / n:.0%})", "",
             "| simulator | agreement with real | false pass | false fail | Cohen's kappa | trajectories with a crash |",
             "|---|---|---|---|---|---|"]
    for name, vals in judges.items():
        agree = sum(v == t for v, t in zip(vals, real))
        lo, hi = _wilson(agree, n)
        fp = sum(v == 1 and t == 0 for v, t in zip(vals, real))
        ff = sum(v == 0 and t == 1 for v, t in zip(vals, real))
        k = _kappa(list(zip(vals, real)))
        lines.append(f"| {name} | {agree}/{n} ({agree / n:.1%}, 95% CI {lo:.1%}-{hi:.1%}) | {fp} | {ff} | "
                     f"{'n/a' if k is None else f'{k:.2f}'} | {crashes[name]} |")
    names = list(judges)
    lines += ["", "## Paired comparison (McNemar exact test on the same trajectories)", "",
              "| A vs B | only A right | only B right | p-value |", "|---|---|---|---|"]
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ca = [v == t for v, t in zip(judges[a], real)]
            cb = [v == t for v, t in zip(judges[b], real)]
            x, y, p = mcnemar(ca, cb)
            lines.append(f"| {a} vs {b} | {x} | {y} | {p:.3g} |")
    return "\n".join(lines) + "\n"
