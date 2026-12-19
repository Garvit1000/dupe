"""Turn mistakes into something a writer can act on: grouped by kind, the most basic and frequent first, each shown with
its shortest example. Pure text, so any model or person can be the writer."""

from __future__ import annotations

import json
from collections import Counter

from dupe.build.judge import LEVELS, Mistake, Test, Verdict
from dupe.build.workspace import readable, shorten
from dupe.contracts import Step


def request_line(s: Step) -> str:
    body = f" {json.dumps(s.action.body)}" if s.action.body else ""
    bind = f"  (the new ID is called {{{next(iter(s.action.bind))}}})" if s.action.bind else ""
    return f"{s.action.method} {s.action.path}{body}{bind}"


def result_line(s: Step, test: Test, i: int) -> str:
    fx = test.fixture["steps"][i]
    if s.response.status >= 400:
        return f"{s.response.status} {fx['error_message']}"
    n = len(fx["changes"])
    return f"{s.response.status}, {n} row change{'s' if n != 1 else ''}" if n else f"{s.response.status}, nothing visible changed"


def show(m: Mistake, count: int, number: int) -> str:
    steps = m.test.trace.steps
    lines = [f"### {number}. {m.level}: {steps[m.step].action.label} ({count} test{'s' if count != 1 else ''})", f"Store {m.test.trace.seed_id}. Requests:"]
    lines += [f"{i + 1}. {request_line(s)} -> real app: {result_line(s, m.test, i)}" for i, s in enumerate(steps[: m.step + 1])]
    gone = Counter(f"{s.action.label} ({s.response.status})" for s in m.test.left_out(m.step))
    if gone:
        lines.append("Refused requests sent in between, left out here because they changed nothing visible: "
                     + ", ".join(f"{n}x {k}" if n > 1 else k for k, n in gone.items()))
    lines += [f"Wrong at request {m.step + 1}:", *(f"  {x}" for x in m.detail)]
    return shorten(readable("\n".join(lines), m.test), m.test)


def render(v: Verdict, limit: int = 8) -> str:
    groups: dict[str, list[Mistake]] = {}
    for m in v.mistakes:
        groups.setdefault(m.signature, []).append(m)
    ranked = sorted(groups.values(), key=lambda ms: (LEVELS.index(ms[0].level) if ms[0].level == "crash" else 1, -len(ms)))
    c = v.counts()
    head = [f"{c['passed']} of {c['tests']} tests pass ({v.rate:.1%}). First mistakes by kind: " + ", ".join(f"{k} {c[k]}" for k in LEVELS),
            f"{len(groups)} different mistakes; the {min(limit, len(groups))} most important:" if groups else "No mistakes left.", ""]
    return "\n".join(head) + "\n\n".join(show(min(ms, key=lambda m: (m.step, len(m.test.trace.steps))), len(ms), i)
                                          for i, ms in enumerate(ranked[:limit], 1)) + "\n"
