"""Run an action sequence on a driver from a seed state and record a full trace."""

from __future__ import annotations

import gzip
import time
from pathlib import Path

from dupe.contracts import Action, Step, Trace
from dupe.probe.driver import AppDriver


def run_sequence(driver: AppDriver, *, system: str, app: str, app_version: str, seed_id: str,
                 sequence_id: str, actions: list[Action], settle_s: float = 2.0) -> Trace:
    driver.reset(seed_id)
    trace = Trace(system=system, app=app, app_version=app_version, seed_id=seed_id, sequence_id=sequence_id)
    before = driver.observe()
    for i, action in enumerate(actions):
        t0 = time.perf_counter()
        response = driver.call(action)
        elapsed = (time.perf_counter() - t0) * 1000
        driver.settle(settle_s)
        after = driver.observe()
        trace.steps.append(Step(index=i, action=action, response=response, before=before, after=after, elapsed_ms=elapsed))
        before = after
    return trace


def append_jsonl(path: Path, trace: Trace) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(trace.model_dump_json() + "\n")


def read_jsonl(path: Path) -> list[Trace]:
    text = gzip.decompress(path.read_bytes()).decode("utf-8") if path.suffix == ".gz" else path.read_text(encoding="utf-8")
    return [Trace.model_validate_json(line) for line in text.splitlines() if line.strip()]
