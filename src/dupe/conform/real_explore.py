"""Explorer comparison on the REAL app: distinct replica-vs-real divergences found per real-app step.

For each explorer and seed: run online episodes on the real app (each action chosen from the real state), save the
raw traces, replay every episode on the replica, and record the first divergence signature of each episode. The
score is how many *distinct* signatures an explorer exposes within a fixed budget of real-app steps.
"""

from __future__ import annotations

import random
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

from dupe.adapters.medusa import SCOPE, MedusaDriver
from dupe.conform.compare import first_divergence
from dupe.conform.evaluate import load_replica_class
from dupe.conform.mutation_bench import POLICIES
from dupe.explore.online import run_episode
from dupe.traces.fixture import fixture_from_trace
from dupe.traces.record import append_jsonl, run_sequence


@dataclass
class RealRun:
    policy: str
    seed: int
    found: dict[str, int] = field(default_factory=dict)  # signature -> real-app step at which it was first exposed
    episodes: int = 0
    steps: int = 0
    transitions: int = 0
    seconds: float = 0.0


def run_compare(policies: list[str], seeds: list[int], budget: int, length: int, replica: Path | None,
                out_dir: Path, settle_s: float = 1.0, log=print) -> list[RealRun]:
    real = MedusaDriver()
    rep_cls = load_replica_class(replica)
    out_dir.mkdir(parents=True, exist_ok=True)
    runs: list[RealRun] = []
    for name in policies:
        for seed in seeds:
            rng, policy, run = random.Random(seed), POLICIES[name](), RealRun(name, seed)
            path = out_dir / f"{name}_seed{seed}.jsonl"
            path.unlink(missing_ok=True)
            t0 = time.perf_counter()
            while run.steps < budget:
                trace = run_episode(real, policy, rng, seed_id="s1", length=length, system="real",
                                    sequence_id=f"{name}-{seed}-{run.episodes}", settle_s=settle_s)
                append_jsonl(path, trace)
                rep = run_sequence(rep_cls(), system="replica", app="medusa", app_version="2.24.1", seed_id="s1",
                                   sequence_id=trace.sequence_id, actions=[s.action for s in trace.steps])
                div = first_divergence(fixture_from_trace(trace, SCOPE), fixture_from_trace(rep, SCOPE))
                if div is not None and div.signature not in run.found:
                    run.found[div.signature] = run.steps + div.step + 1
                    log(f"  [{name} seed {seed}] step {run.found[div.signature]}: {div.signature}")
                run.steps += length
                run.episodes += 1
            run.transitions = len(policy.transitions)
            run.seconds = time.perf_counter() - t0
            log(f"{name} seed {seed}: {len(run.found)} distinct divergences in {run.steps} real steps ({run.seconds:.0f}s)")
            runs.append(run)
    return runs


def summarize(runs: list[RealRun], replica_name: str, budget: int) -> str:
    by: dict[str, list[RealRun]] = {}
    for r in runs:
        by.setdefault(r.policy, []).append(r)
    lines = [f"# Explorer comparison on real Medusa 2.24.1 vs {replica_name}", "",
             f"Budget: {budget} real-app steps per seed. Score: distinct first-divergence signatures exposed.", "",
             "| explorer | seeds | distinct divergences (mean, min-max) | per 100 real steps | distinct abstract transitions | real steps/s |",
             "|---|---|---|---|---|---|"]
    for name, rs in by.items():
        n = [len(r.found) for r in rs]
        lines.append(f"| {name} | {len(rs)} | {statistics.mean(n):.1f} ({min(n)}-{max(n)}) | "
                     f"{100 * statistics.mean(n) / budget:.1f} | {statistics.mean(r.transitions for r in rs):.0f} | "
                     f"{statistics.mean(r.steps / r.seconds for r in rs):.2f} |")
    union = {s for r in runs for s in r.found}
    lines += ["", f"## All distinct divergences found ({len(union)})", "", "| signature | " + " | ".join(by) + " |",
              "|---|" + "---|" * len(by)]
    for sig in sorted(union):
        cells = [f"{sum(sig in r.found for r in rs)}/{len(rs)}" for rs in by.values()]
        lines.append(f"| `{sig}` | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
