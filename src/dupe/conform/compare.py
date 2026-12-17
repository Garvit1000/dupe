"""Differential comparison of real vs replica behaviour on the same action sequence.

Only the first divergence of a sequence is meaningful: after it, the two states differ
and later mismatches are mostly knock-on effects. Each divergence gets a signature
(operation + what differed), so repeated findings of the same bug are counted once.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Divergence:
    step: int
    label: str
    kind: str  # "status" | "error_type" | "error_message" | "state"
    detail: str
    signature: str


def _change_index(changes: list[dict[str, Any]]) -> dict[tuple, dict[str, Any]]:
    return {(c["table"], c["kind"], tuple(c["key"])): c["fields"] for c in changes}


def _state_differences(real: list[dict], replica: list[dict]) -> list[str]:
    a, b = _change_index(real), _change_index(replica)
    parts: set[str] = set()
    lines: list[str] = []
    for k in sorted(set(a) | set(b), key=str):
        table, kind, key = k
        if k not in b:
            parts.add(f"{table}:{kind}-missing-in-replica")
            lines.append(f"real {kind} {table}{list(key)} {a[k]} ; replica: nothing")
        elif k not in a:
            parts.add(f"{table}:{kind}-extra-in-replica")
            lines.append(f"replica {kind} {table}{list(key)} {b[k]} ; real: nothing")
        elif a[k] != b[k]:
            for f in sorted(set(a[k]) | set(b[k])):
                if a[k].get(f) != b[k].get(f):
                    parts.add(f"{table}.{f}")
                    lines.append(f"{table}{list(key)}.{f}: real {a[k].get(f)} ; replica {b[k].get(f)}")
    return [",".join(sorted(parts)), "\n".join(lines)] if parts else []


def first_divergence(real_fx: dict[str, Any], replica_fx: dict[str, Any]) -> Divergence | None:
    for i, (r, p) in enumerate(zip(real_fx["steps"], replica_fx["steps"])):
        label = r["label"]
        for kind in ("status", "error_type", "error_message"):
            if r[kind] != p[kind]:
                sig = f"{label}|{kind}|real={r['status']}:{r['error_type']}|replica={p['status']}:{p['error_type']}"
                if kind == "error_message":
                    sig = f"{label}|error_message|{r['error_type']}"
                return Divergence(i, label, kind, f"real: {r[kind]!r}\nreplica: {p[kind]!r}", sig)
        state = _state_differences(r["changes"], p["changes"])
        if state:
            return Divergence(i, label, "state", state[1], f"{label}|state|{state[0]}")
    return None
