"""Cut recorded sequences into short, independent tests.

Comparing a whole sequence shows only its first mistake. But a request that was refused and changed nothing does not matter
for what follows, so every request of a recording can be tested on its own: the earlier requests that did something, then
this one. Each test keeps the real answers, so no further real-app time is needed.

The assumption is that a refused request without a visible change also left nothing hidden behind. `full=True` keeps the
whole recording as one more test, which catches the cases where that is wrong.
"""

from __future__ import annotations

import json

from dupe.contracts import Step, Trace


def did_something(s: Step) -> bool:
    if s.action.method == "GET":
        return False
    if s.response.status < 400:
        return s.response.status != 0
    if s.action.bind:  # a refused attempt to create something can still use up a number (an ID or a "return #3")
        return True
    return _touched_existing_rows(s)


def _touched_existing_rows(s: Step) -> bool:
    """A refused request can still change things. Rows it only left behind (a canceled shipment) do not matter for later
    requests; a change to a row that already existed does."""
    for table, rows in s.before.entities.items():
        after = s.after.entities.get(table, [])
        if rows != after and any(r not in after for r in rows):
            return True
    return False


def split(trace: Trace, full: bool = True) -> list[Trace]:
    out: list[Trace] = []
    path: list[Step] = []
    start = trace.start or (trace.steps[0].before if trace.steps else None)
    for s in trace.steps:
        steps = [x.model_copy(update={"index": i}) for i, x in enumerate([*path, s])]
        out.append(trace.model_copy(update={"steps": steps, "start": start, "sequence_id": f"{trace.sequence_id}@{s.index}"}))
        if did_something(s):
            path.append(s)
    if full and len(path) < len(trace.steps) - 1:
        out.append(trace)
    return out


def split_all(traces: list[Trace], full: bool = True, beginnings: bool = False) -> list[Trace]:
    """All tests from all recordings, each distinct sequence of requests once, shortest first. A test whose requests are
    the beginning of another test is dropped (unless `beginnings`): the longer one covers it."""
    unique: dict[str, Trace] = {}
    for t in traces:
        for c in split(t, full):
            unique.setdefault(_key(c.steps), c)
    inner = {_key(c.steps[:-1]) for c in unique.values()}
    return sorted((c for k, c in unique.items() if beginnings or k not in inner), key=lambda c: len(c.steps))


def _key(steps: list[Step]) -> str:
    return json.dumps([(s.action.method, s.action.path, s.action.body, sorted(s.action.bind.items())) for s in steps], sort_keys=True)
