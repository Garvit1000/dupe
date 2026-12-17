"""The AppDriver interface: the only way Dupe touches a real application.

A replica implements the same interface, so the conformance engine can run one
sequence against both systems without knowing which is which.
"""

from __future__ import annotations

from typing import Protocol

from dupe.contracts import Action, Observation, Response


class AppDriver(Protocol):
    def reset(self, seed_id: str) -> None:
        """Restore the app to a named seed state. Must be repeatable."""

    def call(self, action: Action) -> Response:
        """Execute one action and return the normalized response."""

    def observe(self) -> Observation:
        """Read the scoped state (read-only)."""

    def settle(self, timeout_s: float) -> None:
        """Wait for asynchronous effects (jobs, events) to finish or time out."""
