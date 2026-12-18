"""Speed benchmark: the same correct episodes on the real app and on a dupe, through the same DupeEnv interface.

Time is split into app calls, resets, settling (our wait for the real app's async effects) and the rest, so the
harness's own waiting is never mistaken for the app being slow. Every episode must earn reward 1 on both systems;
otherwise they did not do the same work and the benchmark stops.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

from dupe.conform.mutate import to_dicts
from dupe.envs.gym_env import DupeEnv
from dupe.envs.tasks_medusa import get_task, task_ids

PARTS = ("reset", "call", "settle", "observe")


@dataclass
class Timing:
    episodes: int = 0
    steps: int = 0
    wall: float = 0.0
    parts: dict[str, list[float]] = field(default_factory=lambda: {p: [] for p in PARTS})

    @property
    def calls_per_s(self) -> float:
        return len(self.parts["call"]) / sum(self.parts["call"])

    @property
    def steps_per_s(self) -> float:
        return self.steps / self.wall

    @property
    def steps_per_s_no_settle(self) -> float:
        return self.steps / (self.wall - sum(self.parts["settle"]))


def _instrument(env: DupeEnv, parts: dict[str, list[float]]) -> None:
    def timed(fn, bucket):
        def run(*a, **kw):
            t0 = time.perf_counter()
            try:
                return fn(*a, **kw)
            finally:
                bucket.append(time.perf_counter() - t0)
        return run

    for part in PARTS:
        setattr(env.driver, part, timed(getattr(env.driver, part), parts[part]))


def play(env: DupeEnv, actions: list[str]) -> None:
    env.reset()
    for a in actions:
        env.step(a)
    _, reward, _, _, _ = env.step('{"done": true}')
    if reward != 1.0:
        raise RuntimeError(f"{env.task.task_id} on {env.backend}: the reference solution earned {reward}, expected 1")


def episodes() -> list[tuple[str, list[str]]]:
    return [(t, [json.dumps(a) for a in to_dicts(get_task(t).solution)]) for t in task_ids("core")]


def measure(backend: str, budget_s: float, warmup: int = 3) -> Timing:
    """Whole passes over all core tasks until the budget is used (at least one pass, so the task mix is identical)."""
    timing = Timing()
    work = [(DupeEnv(t, backend=backend, max_steps=10_000), acts) for t, acts in episodes()]
    for env, acts in work[:warmup]:
        play(env, acts)
    for env, _ in work:
        _instrument(env, timing.parts)
        if backend == "real":  # log in now; a login is not part of any step
            env.driver._headers("admin")
    start = time.perf_counter()
    while True:
        for env, acts in work:
            play(env, acts)
            timing.episodes += 1
            timing.steps += len(acts)
        timing.wall = time.perf_counter() - start
        if timing.wall >= budget_s:
            return timing


def _worker(barrier, seconds: float, out) -> None:
    work = [(DupeEnv(t, max_steps=10_000), acts) for t, acts in episodes()]
    for env, acts in work:
        play(env, acts)
    barrier.wait()
    start, steps = time.perf_counter(), 0
    while time.perf_counter() - start < seconds:
        for env, acts in work:
            play(env, acts)
            steps += len(acts)
    out.put(steps / (time.perf_counter() - start))


def parallel(workers: int, seconds: float) -> float:
    """Total dupe steps per second over independent processes."""
    ctx = mp.get_context("spawn")
    barrier, out = ctx.Barrier(workers), ctx.Queue()
    procs = [ctx.Process(target=_worker, args=(barrier, seconds, out), daemon=True) for _ in range(workers)]
    for p in procs:
        p.start()
    total = sum(out.get(timeout=seconds + 120) for _ in procs)
    for p in procs:
        p.join()
    return total


def _ms(xs: list[float]) -> str:
    p95 = statistics.quantiles(xs, n=20)[-1]
    return f"{statistics.median(xs) * 1000:.3g} / {p95 * 1000:.3g}"


def report(real: Timing, dupe: Timing, scaling: dict[int, float]) -> str:
    def row(name, r, d, ratio):
        return f"| {name} | {r} | {d} | {ratio:,.0f}x |"

    def med(t, p):
        return statistics.median(t.parts[p])

    lines = ["# Speed: dupe v4 vs real Medusa 2.24.1", "",
             f"Same {len(task_ids('core'))} reference solutions, one at a time, all earning reward 1 on both. "
             f"Real: {real.episodes} episodes, {real.steps} steps, {real.wall:.0f} s. "
             f"Dupe: {dupe.episodes} episodes, {dupe.steps} steps, {dupe.wall:.0f} s.", "",
             "| | real app | dupe | ratio |", "|---|---|---|---|",
             row("steps/s, app calls only", f"{real.calls_per_s:,.1f}", f"{dupe.calls_per_s:,.0f}",
                 dupe.calls_per_s / real.calls_per_s),
             row("steps/s, full episodes without settle waits", f"{real.steps_per_s_no_settle:,.1f}",
                 f"{dupe.steps_per_s_no_settle:,.0f}", dupe.steps_per_s_no_settle / real.steps_per_s_no_settle),
             row("steps/s, full episodes as run", f"{real.steps_per_s:,.2f}", f"{dupe.steps_per_s:,.0f}",
                 dupe.steps_per_s / real.steps_per_s),
             row("one call, ms (median / p95)", _ms(real.parts["call"]), _ms(dupe.parts["call"]),
                 med(real, "call") / med(dupe, "call")),
             row("one reset, ms (median / p95)", _ms(real.parts["reset"]), _ms(dupe.parts["reset"]),
                 med(real, "reset") / med(dupe, "reset")), "",
             "| dupe processes | total steps/s (full episodes) |", "|---|---|"]
    lines += [f"| {n} | {v:,.0f} |" for n, v in scaling.items()]
    lines += ["", "Read with care: the dupe runs in the caller's process and returns only IDs; the real app is called over HTTP "
              "through Docker, returns full objects, and runs in development mode (`medusa develop`), which may be slower "
              "than production. One laptop, small store."]
    return "\n".join(lines) + "\n"


def run(budget_s: float, workers: list[int], out: Path, log=print) -> str:
    real = measure("real", budget_s)
    log(f"real: {real.steps} steps in {real.wall:.0f}s")
    dupe = measure("replica", min(budget_s, 5.0))
    log(f"dupe: {dupe.steps} steps in {dupe.wall:.0f}s")
    text = report(real, dupe, {n: parallel(n, 3.0) for n in workers})
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    return text
