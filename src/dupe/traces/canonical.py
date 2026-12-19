"""Canonicalization: make real-app and replica observations comparable.

Generated IDs and timestamps differ between runs and systems even when behaviour
is identical. We replace each generated ID with a placeholder numbered by order of
first appearance ("<id:1>", "<id:2>", ...), so identity relationships are preserved:
the same ID always maps to the same placeholder within one canonicalization.
Timestamps are replaced by "<ts>"; their ordering is checked separately by invariants.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

# Medusa-style IDs: lowercase prefix + "_" + 26-char ULID, e.g. "order_01J9Z...".
DEFAULT_ID_PATTERN = re.compile(r"^[a-z]+(?:[a-z_]*[a-z])?_[0-9A-HJKMNP-TV-Z]{26}$")
# The same IDs embedded in longer text, e.g. error messages ("... for item ordli_01J...").
EMBEDDED_ID_PATTERN = re.compile(r"\b[a-z]+(?:[a-z_]*[a-z])?_[0-9A-HJKMNP-TV-Z]{26}\b")
# The default format above; an app file sets its own ([ids] pattern).
# Only times the app makes itself (now) are unpredictable. Dates far away are data: a send date somebody chose, or the year 0001
# that some apps write for "never". So recordings use chosen dates before 2025 or from 2030 on.
ISO_TS_PATTERN = re.compile(r"^202[5-9]-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$")

# A time inside longer text, e.g. a database error that quotes a row.
EMBEDDED_TS_PATTERN = re.compile(r"\b202[5-9]-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}(?::?\d{2})?)?")


@dataclass(frozen=True)
class IdFormat:
    """What an app's generated IDs look like. Without a pattern (plain numbers) IDs repeat after a reset, so they are
    compared as ordinary values."""

    pattern: str | None = None
    style: str = "ulid"
    numbers_in_body: bool = False  # numeric IDs are sent as numbers, not as text
    full: re.Pattern[str] = field(init=False)  # a string that is an ID
    embedded: re.Pattern[str] = field(init=False)  # IDs inside longer text

    def __post_init__(self) -> None:
        core = self.pattern or "(?!)"  # (?!) never matches
        object.__setattr__(self, "full", re.compile(f"^(?:{core})$"))
        object.__setattr__(self, "embedded", re.compile(rf"\b(?:{core})\b"))


DEFAULT_IDS = IdFormat(r"[a-z]+(?:[a-z_]*[a-z])?_[0-9A-HJKMNP-TV-Z]{26}")


class Canonicalizer:
    def __init__(self, ids: IdFormat = DEFAULT_IDS, premap: dict[str, str] | None = None) -> None:
        self.ids = ids
        self.mapping: dict[str, str] = dict(premap or {})
        self._fresh = 0  # IDs not in premap (created during a trace) get <id:N> by first appearance

    def _id(self, value: str) -> str:
        if value not in self.mapping:
            self._fresh += 1
            self.mapping[value] = f"<id:{self._fresh}>"
        return self.mapping[value]

    def canon(self, value: Any) -> Any:
        if isinstance(value, dict):
            # Sort keys so dict ordering never causes a false mismatch.
            return {k: self.canon(value[k]) for k in sorted(value)}
        if isinstance(value, list):
            return [self.canon(v) for v in value]
        if isinstance(value, str):
            if self.ids.full.match(value):
                return self._id(value)
            if ISO_TS_PATTERN.match(value):
                return "<ts>"
            return EMBEDDED_TS_PATTERN.sub("<ts>", self.ids.embedded.sub(lambda m: self._id(m.group(0)), value))
        return value


def canonicalize(value: Any, ids: IdFormat = DEFAULT_IDS) -> Any:
    """Canonicalize one value with a fresh ID mapping."""
    return Canonicalizer(ids).canon(value)


def _plain(value: Any) -> Any:
    if isinstance(value, str) and ISO_TS_PATTERN.match(value):
        return "<ts>"
    return value


_labels_cache: dict[tuple[str, str], dict[str, str]] = {}


def seed_labels(entities: dict[str, list[dict[str, Any]]], id_pattern: re.Pattern[str] = DEFAULT_ID_PATTERN) -> dict[str, str]:
    """role_labels, remembered: thousands of tests start from the same few seed states."""
    key = (id_pattern.pattern, json.dumps(entities, sort_keys=True, default=str))
    if key not in _labels_cache:
        if len(_labels_cache) > 64:
            _labels_cache.clear()
        _labels_cache[key] = role_labels(entities, id_pattern)
    return _labels_cache[key]


def role_labels(entities: dict[str, list[dict[str, Any]]], id_pattern: re.Pattern[str] = DEFAULT_ID_PATTERN,
                rounds: int = 6) -> dict[str, str]:
    """Name every ID in a seed state by its structural role, not by its value or sort position.

    Two fresh boots of the same app create the same entities with different IDs, in a different order. Numbering IDs
    by sorted position (the old scheme) then breaks fixtures across boots. Here each ID is labelled by the rows that
    mention it: table, column and the row's other values, where other IDs are replaced by their current labels.
    Labels are refined over several rounds (colour refinement, as in the Weisfeiler-Lehman graph test), so "the stock
    record linked to the line item of the order bought by buyer1@example.com" gets the same name on every boot.
    IDs with identical roles (e.g. untouched stock rows of interchangeable products) stay tied; ties are broken by sort
    order, which is harmless because such IDs are interchangeable.
    """
    rows = [(table, row) for table, rs in entities.items() for row in rs]
    ids = sorted({v for _, row in rows for v in row.values() if isinstance(v, str) and id_pattern.match(v)})
    label = {i: "" for i in ids}
    for _ in range(rounds):
        mentions: dict[str, list] = {i: [] for i in ids}
        for table, row in rows:
            for col, v in row.items():
                if isinstance(v, str) and v in label:
                    others = tuple(sorted((c, label.get(w, _plain(w)) if isinstance(w, str) else w)
                                          for c, w in row.items() if c != col))
                    mentions[v].append((table, col, others))
        new = {i: hashlib.sha1(repr(sorted(mentions[i], key=repr)).encode()).hexdigest()[:10] for i in ids}
        stable = len(set(new.values())) == len(set(label.values()))  # no group was split further
        label = new
        if stable:
            break
    out: dict[str, str] = {}
    seen: dict[str, int] = {}
    for i in sorted(ids, key=lambda x: (label[x], x)):
        n = seen.get(label[i], 0)
        seen[label[i]] = n + 1
        out[i] = f"<r:{label[i][:8]}{'' if n == 0 else '.' + str(n)}>"
    return out
