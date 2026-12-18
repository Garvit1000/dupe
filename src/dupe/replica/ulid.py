"""Realistic, reproducible IDs for replicas: ULIDs shaped like the ones the real app returns.

A ULID is 10 characters of millisecond time followed by 16 random ones. The generator starts its clock shortly after
the newest ID in the seed state and moves it forward for every new ID, so new IDs sort after all seed IDs and in
creation order, and their time part looks like the seed's. The same seed always gives the same IDs.
"""

from __future__ import annotations

import random
import re
from datetime import datetime, timezone

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32: no I, L, O, U; sorts in ASCII order
_ULID = re.compile(r"_([0-7][0-9A-HJKMNP-TV-Z]{25})\b")


def _encode(n: int, length: int) -> str:
    out = []
    for _ in range(length):
        n, digit = divmod(n, 32)
        out.append(ALPHABET[digit])
    return "".join(reversed(out))


def _time_ms(ulid: str) -> int:
    ms = 0
    for c in ulid[:10]:
        ms = ms * 32 + ALPHABET.index(c)
    return ms


class UlidGenerator:
    def __init__(self, seed_text: str, seed: int | str = 0) -> None:
        """`seed_text` is any text holding the existing IDs, e.g. the seed state as JSON."""
        newest = max(_ULID.findall(seed_text), default=None)
        if newest is None:
            raise ValueError("no ULIDs in the seed state to start after")
        self._random = random.Random(seed)
        self._ms = _time_ms(newest) + self._random.randint(60_000, 3_600_000)

    def tick(self) -> None:
        """Time passes between two requests."""
        self._ms += self._random.randint(200, 3_000)

    def now(self) -> str:
        """The same clock as a timestamp, so created_at agrees with the time inside an ID, as in the real app."""
        return datetime.fromtimestamp(self._ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def new(self, prefix: str) -> str:
        self._ms += self._random.randint(1, 12)
        return f"{prefix}_{_encode(self._ms, 10)}{_encode(self._random.getrandbits(80), 16)}"
