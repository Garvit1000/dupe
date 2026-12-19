"""Compare full response bodies of a replica with recorded real ones, value by value.

IDs and timestamps cannot be equal across systems, so they are compared by meaning: an ID must have the same prefix and
map one-to-one to the real ID for the whole sequence, and a timestamp must be a timestamp. Everything else (keys, amounts,
statuses, texts) must be equal. A body counts as matching only if every value in it matches.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dupe.app import load_app
from dupe.contracts import Trace
from dupe.traces.canonical import DEFAULT_IDS, EMBEDDED_TS_PATTERN, ISO_TS_PATTERN, IdFormat
from dupe.traces.record import read_jsonl


class IdMap:
    """One-to-one mapping between real and replica IDs, built as they are first seen."""

    def __init__(self, ids: IdFormat = DEFAULT_IDS, time_fields: tuple[str, ...] = ()) -> None:
        self.format, self.time_fields = ids, time_fields
        self.to_replica: dict[str, str] = {}
        self.to_real: dict[str, str] = {}

    def same(self, real: str, rep: str) -> bool:
        if "_" in real + rep and real.rsplit("_", 1)[0] != rep.rsplit("_", 1)[0]:
            return False
        return self.to_replica.setdefault(real, rep) == rep and self.to_real.setdefault(rep, real) == real


def differences(real: Any, rep: Any, ids: IdMap, path: str = "") -> list[tuple[str, Any, Any]]:
    if isinstance(real, dict) and isinstance(rep, dict):
        out = []
        for k in sorted(set(real) | set(rep)):
            p = f"{path}.{k}" if path else k
            if k not in rep:
                out.append((p, real[k], "<missing>"))
            elif k not in real:
                out.append((p, "<absent>", rep[k]))
            elif k in ids.time_fields and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (real[k], rep[k])):
                continue  # two times, given as numbers
            else:
                out += differences(real[k], rep[k], ids, p)
        return out
    if isinstance(real, list) and isinstance(rep, list):
        if len(real) != len(rep):
            return [(f"{path}[]", f"{len(real)} entries", f"{len(rep)} entries")]
        return [d for i, (a, b) in enumerate(zip(real, rep)) for d in differences(a, b, ids, f"{path}[]")]
    if isinstance(real, str) and isinstance(rep, str):
        fmt = ids.format
        shown = (path, real, rep)
        real, rep = EMBEDDED_TS_PATTERN.sub("<ts>", real), EMBEDDED_TS_PATTERN.sub("<ts>", rep)
        if fmt.full.match(real) and fmt.full.match(rep):
            return [] if ids.same(real, rep) else [shown]
        if ISO_TS_PATTERN.match(real) and ISO_TS_PATTERN.match(rep):
            return []
        a, b = fmt.embedded.findall(real), fmt.embedded.findall(rep)
        if a and len(a) == len(b) and fmt.embedded.sub("#", real) == fmt.embedded.sub("#", rep):
            return [] if all(ids.same(x, y) for x, y in zip(a, b)) else [shown]
        return [] if real == rep else [shown]
    return [] if type(real) is type(rep) and real == rep else [(path, real, rep)]


@dataclass
class BodyScore:
    responses: Counter = field(default_factory=Counter)  # operation -> responses compared
    matching: Counter = field(default_factory=Counter)
    paths: Counter = field(default_factory=Counter)  # (operation, path) -> how often it differed
    examples: dict[tuple[str, str], tuple[str, Any, Any]] = field(default_factory=dict)
    diverged: int = 0  # sequences cut short because the status already differed

    def markdown(self, title: str) -> str:
        n, ok = sum(self.responses.values()), sum(self.matching.values())
        lines = [f"# {title}", "", f"- Responses matching in every value: {ok}/{n} ({ok / max(n, 1):.1%})",
                 f"- Sequences cut short by a different status: {self.diverged}", "", "| operation | matching |", "|---|---|"]
        lines += [f"| {op} | {self.matching[op]}/{k} |" for op, k in sorted(self.responses.items())]
        if self.paths:
            lines += ["", "| differs | times | example (sequence: real vs replica) |", "|---|---|---|"]
            for key, k in self.paths.most_common(60):
                seq, a, b = self.examples[key]
                lines.append(f"| {key[0]} `{key[1]}` | {k} | {seq}: `{str(a)[:80]}` vs `{str(b)[:80]}` |")
        return "\n".join(lines) + "\n"


def score(replica: Any, traces: list[Trace]) -> BodyScore:
    """Replay each recorded sequence; errors are compared too. Stop a sequence once the status differs."""
    s = BodyScore()
    for t in traces:
        app = load_app(t.app)
        replica.reset(t.seed_id)
        ids = IdMap(app.ids, app.time_fields)
        for step in t.steps:
            op = step.action.label or f"{step.action.method} {step.action.path}"
            got = replica.call(step.action)
            if got.status != step.response.status:
                s.diverged += 1
                s.responses[op] += 1
                s.paths[(op, "<status>")] += 1
                s.examples.setdefault((op, "<status>"), (t.sequence_id, step.response.status, got.status))
                break
            diffs = differences(step.response.body, got.body, ids)
            s.responses[op] += 1
            s.matching[op] += not diffs
            for p in {d[0] for d in diffs}:
                s.paths[(op, p)] += 1
            for p, a, b in diffs:
                s.examples.setdefault((op, p), (t.sequence_id, a, b))
    return s


def score_files(replica: Any, files: list[Path]) -> BodyScore:
    return score(replica, [t for f in files for t in read_jsonl(f)])
