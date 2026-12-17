"""Exploration benchmark: how fast does an explorer expose planted bugs (mutants)?

For each explorer and seed: generate online episodes on the unmodified replica (the reference), replay each
episode on every still-alive mutant, and record the step at which each mutant is first exposed ("killed").
Budget = steps executed on the reference, i.e. what would be real-app calls in the real setting.
"""

from __future__ import annotations

import random
import statistics
from dataclasses import dataclass, field

from dupe.adapters.medusa import SCOPE
from dupe.conform.compare import first_divergence
from dupe.conform.mutants import MUTANTS
from dupe.explore.online import CoveragePolicy, RandomPolicy, run_episode
from dupe.replica.medusa_replica_repaired import MedusaReplica
from dupe.traces.fixture import fixture_from_trace
from dupe.traces.record import run_sequence

POLICIES = {"random": RandomPolicy, "coverage": CoveragePolicy}


@dataclass
class SeedResult:
    policy: str
    seed: int
    kill_step: dict[str, int] = field(default_factory=dict)  # mutant -> budget step at which it was killed
    transitions: int = 0  # distinct abstract transitions observed


def run_seed(policy_name: str, seed: int, budget: int, length: int, mutants: dict[str, type]) -> SeedResult:
    rng = random.Random(seed)
    policy = POLICIES[policy_name]()
    res = SeedResult(policy_name, seed)
    alive = dict(mutants)
    steps = 0
    ep = 0
    while steps < budget and alive:
        ref = run_episode(MedusaReplica(), policy, rng, seed_id="s1", length=length, system="replica",
                          sequence_id=f"{policy_name}-{seed}-{ep}")
        ref_fx = fixture_from_trace(ref, SCOPE)
        actions = [s.action for s in ref.steps]
        for name, cls in list(alive.items()):
            mut = run_sequence(cls(), system="replica", app="medusa", app_version="2.24.1", seed_id="s1",
                               sequence_id=ref.sequence_id, actions=actions)
            div = first_divergence(ref_fx, fixture_from_trace(mut, SCOPE))
            if div is not None:
                res.kill_step[name] = steps + div.step + 1
                del alive[name]
        steps += length
        ep += 1
    res.transitions = len(policy.transitions)
    return res


def summarize(results: list[SeedResult], mutants: dict[str, type], budget: int) -> str:
    lines = [f"# Mutation benchmark (budget {budget} reference steps per seed, {len(mutants)} mutants)", "",
             "| explorer | mutants killed (mean over seeds) | mean steps to kill (killed only) | distinct abstract transitions |",
             "|---|---|---|---|"]
    by_policy: dict[str, list[SeedResult]] = {}
    for r in results:
        by_policy.setdefault(r.policy, []).append(r)
    for name, rs in by_policy.items():
        killed = [len(r.kill_step) for r in rs]
        kill_steps = [s for r in rs for s in r.kill_step.values()]
        lines.append(f"| {name} | {statistics.mean(killed):.1f} / {len(mutants)} (min {min(killed)}, max {max(killed)}) "
                     f"| {statistics.mean(kill_steps):.0f} | {statistics.mean(r.transitions for r in rs):.0f} |"
                     if kill_steps else f"| {name} | 0 / {len(mutants)} | - | {statistics.mean(r.transitions for r in rs):.0f} |")
    lines += ["", "## Per mutant: seeds that killed it, mean step to kill", "",
              "| mutant | family | " + " | ".join(by_policy) + " |", "|---|---|" + "---|" * len(by_policy)]
    for m, cls in mutants.items():
        cells = []
        for rs in by_policy.values():
            hits = [r.kill_step[m] for r in rs if m in r.kill_step]
            cells.append(f"{len(hits)}/{len(rs)}" + (f", step {statistics.mean(hits):.0f}" if hits else ""))
        lines.append(f"| {m} | {cls.family} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
