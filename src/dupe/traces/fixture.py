"""Slim, reviewable golden fixtures built from full traces.

A fixture keeps, per step: the symbolic action, the response status/error, and the
canonical row-level state changes. Full response bodies stay in the (git-ignored) raw traces.
One Canonicalizer is shared across the whole trace so IDs keep consistent placeholders.
"""

from __future__ import annotations

from typing import Any, Callable

from dupe.conform.diff import diff
from dupe.contracts import Trace
from dupe.probe.postgres import TableScope
from dupe.traces.canonical import DEFAULT_IDS, Canonicalizer, IdFormat, role_labels


def fixture_from_trace(trace: Trace, scope: dict[str, TableScope], ids: IdFormat = DEFAULT_IDS,
                       error_text: Callable[[Any], Any] | None = None) -> dict[str, Any]:
    """`error_text` reads the message out of a failed response; by default its "message" field."""
    # Seed-state IDs are named by structural role, so fixtures stay valid across fresh boots of the app;
    # IDs created during the trace are numbered by first appearance.
    start = trace.start or (trace.steps[0].before if trace.steps else None)
    c = Canonicalizer(ids, premap=role_labels(start.entities if start else {}, ids.full))
    steps = []
    for s in trace.steps:
        changes = diff(s.before.entities, s.after.entities, scope)
        err = None
        if s.response.status >= 400:
            body = s.response.body
            err = error_text(body) if error_text else body.get("message") if isinstance(body, dict) else None
        steps.append({
            "label": s.action.label,
            "action": {"method": s.action.method, "path": s.action.path, "body": s.action.body},
            "status": s.response.status,
            "error_type": s.response.error_type,
            "error_message": c.canon(err),
            "changes": [
                {"table": ch.table, "kind": ch.kind, "key": c.canon(list(ch.key)),
                 "fields": {f: c.canon(list(v)) for f, v in ch.fields.items()}}
                for ch in changes
            ],
        })
    return {"app": trace.app, "app_version": trace.app_version, "seed_id": trace.seed_id,
            "sequence_id": trace.sequence_id, "steps": steps}


def compare_fixtures(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Human-readable differences between two fixtures (empty list = identical behaviour)."""
    problems: list[str] = []
    es, as_ = expected["steps"], actual["steps"]
    if len(es) != len(as_):
        problems.append(f"step count {len(es)} != {len(as_)}")
    for i, (e, a) in enumerate(zip(es, as_)):
        for k in ("status", "error_type", "error_message", "changes"):
            if e[k] != a[k]:
                problems.append(f"step {i} ({e['label']}): {k} differs:\n  expected {e[k]}\n  actual   {a[k]}")
    return problems
