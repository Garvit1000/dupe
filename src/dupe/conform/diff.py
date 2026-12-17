"""Row-level diff between two observations of the same system (before/after one step).

Used for golden-trace review and unrelated-state checks now, and as the basis of the
real-vs-replica comparator in Phase B.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from dupe.probe.postgres import TableScope


@dataclass(frozen=True)
class Change:
    table: str
    key: tuple
    kind: str  # "added" | "removed" | "changed"
    fields: dict[str, tuple[Any, Any]]  # field -> (old, new); empty for added/removed

    def ids(self) -> set[str]:
        """Every string value touched by this change (used to find which entities it involves)."""
        vals: set[str] = {str(k) for k in self.key}
        for old, new in self.fields.values():
            vals.update(str(v) for v in (old, new) if v is not None)
        return vals


def _index(rows: list[dict[str, Any]], key: tuple[str, ...]) -> dict[tuple, dict[str, Any]]:
    return {tuple(r.get(k) for k in key): r for r in rows}


def diff(before: dict[str, list[dict]], after: dict[str, list[dict]], scope: dict[str, TableScope]) -> list[Change]:
    changes: list[Change] = []
    for table in sorted(set(before) | set(after)):
        key = scope[table].key if table in scope else ("id",)
        b, a = _index(before.get(table, []), key), _index(after.get(table, []), key)
        for k in sorted(set(b) | set(a), key=lambda t: tuple(str(x) for x in t)):
            if k not in b:
                changes.append(Change(table, k, "added", {f: (None, v) for f, v in a[k].items()}))
            elif k not in a:
                changes.append(Change(table, k, "removed", {f: (v, None) for f, v in b[k].items()}))
            else:
                fields = {f: (b[k].get(f), a[k].get(f)) for f in sorted(set(b[k]) | set(a[k])) if b[k].get(f) != a[k].get(f)}
                if fields:
                    changes.append(Change(table, k, "changed", fields))
    return changes


def touching(changes: list[Change], ids: set[str]) -> list[Change]:
    """Changes whose key or values mention any of the given IDs."""
    return [c for c in changes if c.ids() & ids]
