"""Core data contracts shared by the probe, replica, conformance engine and trace store.

Everything that crosses a module boundary is one of these models, so traces recorded
from the real app and from a replica are directly comparable.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]


class Action(BaseModel):
    """One abstract API call. Path params may hold symbolic IDs like "{o1}"."""

    method: HttpMethod
    path: str
    params: dict[str, Any] = Field(default_factory=dict)
    body: dict[str, Any] | None = None
    actor: str = "admin"  # role used for the call ("admin", "store", "anonymous")
    # Symbols to capture from the response, e.g. {"r1": "return.id"} (dotted path into the JSON body).
    bind: dict[str, str] = Field(default_factory=dict)
    label: str = ""  # human-readable operation name, e.g. "refund_payment"


class Response(BaseModel):
    status: int
    body: Any = None
    error_type: str | None = None  # normalized error category, if any


class Observation(BaseModel):
    """Scoped application state: table/entity name -> list of rows."""

    entities: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    events: list[dict[str, Any]] = Field(default_factory=list)
    complete: bool = True  # False if some scoped state could not be read


class Step(BaseModel):
    index: int
    action: Action
    response: Response
    before: Observation
    after: Observation
    elapsed_ms: float


class Trace(BaseModel):
    """One sequence of actions run from a known seed state on one system."""

    system: Literal["real", "replica"]
    app: str
    app_version: str
    seed_id: str
    sequence_id: str
    steps: list[Step] = Field(default_factory=list)
    start: Observation | None = None  # the seed state, if the first step here was not the first one played (see traces/cases.py)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
