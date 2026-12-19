"""ID generators for dupes, chosen by the app file ([ids] style). All share one clock and are reproducible from a seed."""

from __future__ import annotations

import random
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from dupe.replica.ulid import UlidGenerator

# Times the app made itself; planned dates (2030 on) and "never" (year 0001) say nothing about now. See traces/canonical.py.
_TIME = re.compile(r'"(202[5-9]-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?)(?:Z|[+-]\d{2}:?\d{2})?"')


class _Clock:
    """Starts shortly after the newest timestamp in the seed state and only moves forward."""

    def __init__(self, seed_text: str, seed: int | str) -> None:
        self._random = random.Random(seed)
        newest = max(_TIME.findall(seed_text), default="2026-01-01T00:00:00")
        start = datetime.fromisoformat(newest.replace(" ", "T")).replace(tzinfo=timezone.utc)
        self._ms = int(start.timestamp() * 1000) + self._random.randint(60_000, 3_600_000)

    def tick(self) -> None:
        self._ms += self._random.randint(200, 3_000)

    def now(self) -> str:
        return datetime.fromtimestamp(self._ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


    def uuid(self) -> str:
        return str(uuid.UUID(int=self._random.getrandbits(128), version=4))


class UuidGenerator(_Clock):
    def new(self, prefix: str = "") -> str:
        self._ms += 1
        return prefix + self.uuid()


class SerialGenerator(_Clock):
    """Database sequences: 1, 2, 3 per name. The rules set where each sequence stands with `start`."""

    def __init__(self, seed_text: str, seed: int | str) -> None:
        super().__init__(seed_text, seed)
        self._last: dict[str, int] = {}

    def start(self, name: str, last: int) -> None:
        self._last[name] = last

    def new(self, prefix: str = "") -> Any:
        self._last[prefix] = self._last.get(prefix, 0) + 1
        return self._last[prefix]


STYLES = {"ulid": UlidGenerator, "uuid": UuidGenerator, "serial": SerialGenerator}


def make_ids(style: str, seed_text: str, seed: int | str) -> Any:
    if style not in STYLES:
        raise ValueError(f"unknown ID style {style!r}; expected one of {sorted(STYLES)}")
    return STYLES[style](seed_text, seed)
