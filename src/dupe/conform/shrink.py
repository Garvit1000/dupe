"""Shrink a diverging action sequence to a minimal one that still shows the same divergence.

Greedy delta debugging: cut everything after the first divergence, then try removing
one action at a time (last to first) and keep each removal that preserves the signature.
Every attempt runs on the real app, so the cost is O(n^2) real runs for length n.
"""

from __future__ import annotations

from typing import Callable

from dupe.contracts import Action

Oracle = Callable[[list[Action]], str | None]  # actions -> first-divergence signature (None = agree)


def shrink(actions: list[Action], oracle: Oracle, target: str, divergence_step: int) -> list[Action]:
    current = list(actions[: divergence_step + 1])
    changed = True
    while changed:
        changed = False
        for i in range(len(current) - 1, -1, -1):
            candidate = current[:i] + current[i + 1:]
            if candidate and oracle(candidate) == target:
                current = candidate
                changed = True
    return current
