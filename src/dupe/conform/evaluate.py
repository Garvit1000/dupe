"""Score a replica against recorded real behaviour: agreement, divergence signatures, examples."""

from __future__ import annotations

import importlib.util
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from dupe.adapters.medusa import SCOPE
from dupe.conform.compare import Divergence, first_divergence
from dupe.contracts import Action
from dupe.traces.fixture import fixture_from_trace
from dupe.traces.record import read_jsonl, run_sequence

GOLDEN_DIR = Path("tests/golden/medusa")

Case = tuple[str, dict[str, Any], list[Action]]  # (sequence id, real fixture, actions)


def load_cases(traces: list[Path], include_golden: bool) -> list[Case]:
    cases: list[Case] = []
    if include_golden:
        from dupe.adapters.medusa_golden import GOLDEN
        for name, actions in GOLDEN.items():
            cases.append((f"golden/{name}", json.loads((GOLDEN_DIR / f"{name}.json").read_text()), actions))
    for path in traces:
        for t in read_jsonl(path):
            cases.append((t.sequence_id, fixture_from_trace(t, SCOPE), [s.action for s in t.steps]))
    return cases


def load_replica_class(path: Path | None):
    """The hand-written replica by default, or a candidate replica module from a file."""
    if path is None:
        from dupe.replica.medusa_replica import MedusaReplica
        return MedusaReplica
    spec = importlib.util.spec_from_file_location(f"replica_candidate_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.MedusaReplica


@dataclass
class Evaluation:
    sequences: int = 0
    agreeing: int = 0
    steps_total: int = 0
    steps_before_divergence: int = 0
    crashes: int = 0  # replica raised an exception (counted as a divergence)
    signatures: dict[str, list[tuple[str, Divergence]]] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        return {"sequences": self.sequences, "agreeing": self.agreeing,
                "sequence_agreement": round(self.agreeing / max(self.sequences, 1), 3),
                "step_agreement_before_divergence": round(self.steps_before_divergence / max(self.steps_total, 1), 3),
                "distinct_signatures": len(self.signatures), "replica_crashes": self.crashes}


def evaluate(replica_factory: Callable[[], Any], cases: list[Case]) -> Evaluation:
    ev = Evaluation()
    for seq_id, real_fx, actions in cases:
        ev.sequences += 1
        ev.steps_total += len(actions)
        try:
            rep = run_sequence(replica_factory(), system="replica", app="medusa", app_version="2.24.1",
                               seed_id=real_fx["seed_id"], sequence_id=seq_id, actions=actions)
            div = first_divergence(real_fx, fixture_from_trace(rep, SCOPE))
        except Exception as e:  # a broken replica must not stop the evaluation
            ev.crashes += 1
            div = Divergence(0, "replica_crash", "crash", repr(e), f"replica_crash|{type(e).__name__}")
        if div is None:
            ev.agreeing += 1
            ev.steps_before_divergence += len(actions)
        else:
            ev.steps_before_divergence += div.step
            ev.signatures.setdefault(div.signature, []).append((seq_id, div))
    return ev


def markdown_report(title: str, ev: Evaluation) -> str:
    s = ev.summary()
    lines = [f"# {title}", "",
             f"- Sequences: {s['sequences']}; fully agreeing: {s['agreeing']} ({s['sequence_agreement']:.0%})",
             f"- Steps executed before the first divergence: {ev.steps_before_divergence}/{ev.steps_total} "
             f"({s['step_agreement_before_divergence']:.0%})",
             f"- Distinct divergence signatures: {s['distinct_signatures']}; replica crashes: {s['replica_crashes']}", ""]
    for sig, hits in sorted(ev.signatures.items(), key=lambda kv: -len(kv[1])):
        seq_id, div = hits[0]
        lines += [f"## {sig}", f"- occurrences: {len(hits)}; first seen in `{seq_id}` at step {div.step}",
                  "```", div.detail, "```", ""]
    return "\n".join(lines)
