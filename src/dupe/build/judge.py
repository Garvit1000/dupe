"""Judge a dupe by recordings of the real app, cut into short tests.

A test passes only if every request in it gets the same status, the same error, the same state changes and the same full
answer (IDs compared by meaning, times by being times). A failed test is described by its first mistake.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from dupe.app import load_app
from dupe.conform.bodies import IdMap, differences
from dupe.conform.compare import first_divergence
from dupe.conform.evaluate import app_fixture
from dupe.contracts import Step, Trace
from dupe.traces.cases import did_something, split_all
from dupe.traces.record import read_jsonl, run_sequence

LEVELS = ("crash", "status", "error", "state", "answer")  # kinds of mistake, the most basic first


@dataclass
class Test:
    trace: Trace
    fixture: dict[str, Any]
    source: str = ""  # the file it comes from
    whole: Trace | None = None  # the recording it was cut from
    whole_fixture: dict[str, Any] | None = None

    @property
    def name(self) -> str:
        return f"{self.source}:{self.trace.seed_id}:{self.trace.sequence_id}"

    def place(self, step: int) -> int | None:
        """Where a request of this test stood in the whole recording."""
        if "@" not in self.trace.sequence_id or self.whole is None:
            return None
        last = int(self.trace.sequence_id.rsplit("@", 1)[1])
        return [*(i for i in range(last) if did_something(self.whole.steps[i])), last][step]

    def left_out(self, step: int) -> list[Step]:
        """Refused requests before this one that the cutting removed."""
        at = self.place(step)
        return [] if at is None or self.whole is None else [
            s for s in self.whole.steps[:at] if not did_something(s) and s.action.method != "GET" and s.response.status >= 400]


@dataclass
class Mistake:
    test: Test
    step: int
    level: str
    signature: str  # the same for tests that fail in the same way
    detail: list[str]


@dataclass
class Verdict:
    total: int = 0
    passed: set[str] = field(default_factory=set)
    mistakes: list[Mistake] = field(default_factory=list)
    bad_cuts: int = 0  # tests that failed only because of how they were cut; not counted

    def counts(self) -> dict[str, int]:
        c = Counter(m.level for m in self.mistakes)
        return {"tests": self.total, "passed": len(self.passed), **{k: c[k] for k in LEVELS}}

    @property
    def rate(self) -> float:
        return len(self.passed) / max(self.total, 1)


def load_tests(files: list[Path], beginnings: bool = False) -> list[Test]:
    out = []
    for f in files:
        whole = {t.sequence_id: (t, app_fixture(t)) for t in read_jsonl(f)}
        for c in split_all([t for t, _ in whole.values()], beginnings=beginnings):
            out.append(Test(c, app_fixture(c), f.stem, *whole[c.sequence_id.rsplit("@", 1)[0]]))
    return out


def _state_lines(real: list[dict], mine: list[dict]) -> list[str]:
    def text(c: dict) -> str:
        return f"{c['kind']} {c['table']} {json.dumps(c['key'])} {json.dumps(c['fields'])}"

    a, b = Counter(map(text, real)), Counter(map(text, mine))
    return [f"real app: {x}" for x in (a - b)] + [f"your dupe: {x}" for x in (b - a)] or ["(same changes, other order)"]


def judge_one(make: Callable[[], Any], test: Test) -> Mistake | None:
    t = test.trace
    app = load_app(t.app)
    actions = [s.action for s in t.steps]
    done = 0
    try:
        replica = make()
        mine = run_sequence(replica, system="replica", app=t.app, app_version=t.app_version, seed_id=t.seed_id,
                            sequence_id="mine", actions=actions)
        got = app_fixture(mine)
    except Exception as e:
        # find the request that crashed
        for done in range(1, len(actions) + 1):
            try:
                run_sequence(make(), system="replica", app=t.app, app_version=t.app_version, seed_id=t.seed_id,
                             sequence_id="mine", actions=actions[:done])
            except Exception:
                break
        tb = e.__traceback__
        while tb and tb.tb_next:
            tb = tb.tb_next
        line = tb.tb_lineno if tb else "?"
        return Mistake(test, max(done - 1, 0), "crash", f"{actions[max(done - 1, 0)].label}|crash|{type(e).__name__}|{line}",
                       [f"{type(e).__name__}: {e} (line {line})"])
    div = first_divergence(test.fixture, got)
    ids = IdMap(app.ids, app.time_fields)
    for i, (r, m) in enumerate(zip(t.steps, mine.steps)):
        if div and div.step == i:
            if div.kind == "state":
                return Mistake(test, i, "state", div.signature, _state_lines(test.fixture["steps"][i]["changes"], got["steps"][i]["changes"]))
            level = "status" if div.kind == "status" else "error"
            a, b = test.fixture["steps"][i], got["steps"][i]
            sig = f"{r.action.label}|{level}|{a['status']}|{app.ids.embedded.sub('#', _plain(a['error_message']))}|{b['status']}"
            return Mistake(test, i, level, sig, [f"real app: {a['status']} {a['error_type'] or ''} {a['error_message'] or ''}".rstrip(),
                                                f"your dupe: {b['status']} {b['error_type'] or ''} {b['error_message'] or ''}".rstrip()])
        diffs = differences(r.response.body, m.response.body, ids)
        if diffs:
            paths = list(dict.fromkeys(p for p, _, _ in diffs))
            lines = [f"{p}: real app {_short(a)} | your dupe {_short(b)}" for p, a, b in diffs[:14]]
            if len(diffs) > 14:
                lines.append(f"... and {len(diffs) - 14} more differences")
            return Mistake(test, i, "answer", f"{r.action.label}|answer|{','.join(paths[:3])}", lines)
    return None


def right_in_the_recording(make: Callable[[], Any], test: Test, step: int) -> bool:
    """Cutting leaves out refused requests, and now and then one of them mattered (it used up a number). If the dupe gives the
    right answer when the whole recording is played up to this request, the cut test is to blame, not the dupe."""
    last = test.place(step)
    if last is None or test.whole is None or test.whole_fixture is None or not test.left_out(step):
        return False
    app = load_app(test.trace.app)
    try:
        mine = run_sequence(make(), system="replica", app=app.name, app_version=app.version, seed_id=test.trace.seed_id,
                            sequence_id="mine", actions=[s.action for s in test.whole.steps[: last + 1]])
        got = app_fixture(mine)
    except Exception:
        return False
    a, b = test.whole_fixture["steps"][last], got["steps"][last]
    if any(a[k] != b[k] for k in ("status", "error_type", "error_message", "changes")):
        return False
    ids, wrong = IdMap(app.ids, app.time_fields), [0]
    for r, m in zip(test.whole.steps, mine.steps):
        wrong = differences(r.response.body, m.response.body, ids)
    return not wrong


def _plain(v: Any) -> str:
    import re
    return re.sub(r"<[^>]*>", "#", str(v))


def _short(v: Any) -> str:
    s = json.dumps(v) if not isinstance(v, str) or v not in ("<missing>", "<absent>") else v
    return s if len(s) <= 160 else s[:157] + "..."


_shared: dict[str, Any] = {}


def _judge(make: Callable[[], Any], test: Test) -> Mistake | str | None:
    m = judge_one(make, test)
    if m and m.level != "crash" and right_in_the_recording(make, test, m.step):
        return "bad cut"
    return m


def _judge_at(i: int) -> Mistake | str | None:
    m = _judge(_shared["make"], _shared["tests"][i])
    if isinstance(m, Mistake):
        m.test = i  # type: ignore[assignment]  # send the number back, not the whole test
    return m


def judge(make: Callable[[], Any], tests: list[Test], workers: int | None = None) -> Verdict:
    workers = workers or min(8, os.cpu_count() or 1)
    if workers > 1 and len(tests) > 100 and "fork" in mp.get_all_start_methods():
        _shared.update(make=make, tests=tests)  # inherited by the forked workers
        with mp.get_context("fork").Pool(workers) as pool:
            found = pool.map(_judge_at, range(len(tests)), chunksize=8)
        _shared.clear()
        for m in found:
            if isinstance(m, Mistake):
                m.test = tests[m.test]  # type: ignore[call-overload]
    else:
        found = [_judge(make, t) for t in tests]
    if len({t.name for t in tests}) != len(tests):
        raise ValueError("two tests have the same name")
    v = Verdict(total=len(tests))
    for t, m in zip(tests, found):
        if m is None:
            v.passed.add(t.name)
        elif m == "bad cut":
            v.total -= 1
            v.bad_cuts += 1
        else:
            v.mistakes.append(m)
    return v


GENERALISES = 0.25  # hidden tests must gain at least this share of what the known tests gain


def gate(new: Verdict, old: Verdict | None, hidden_new: Verdict, hidden_old: Verdict | None, again: Verdict) -> list[str]:
    """Reasons to refuse a version; an empty list accepts it. `again` is a second run of the same version."""
    out = []
    if new.counts()["crash"] or hidden_new.counts()["crash"]:
        out.append(f"it crashes ({new.counts()['crash']} known tests, {hidden_new.counts()['crash']} hidden tests)")
    if new.passed != again.passed:
        out.append("two runs give different results: it must be deterministic")
    if old is not None:
        lost = old.passed - new.passed
        if len(lost) > 0.01 * max(len(old.passed), 1):
            out.append(f"it breaks {len(lost)} tests that passed before, e.g. {sorted(lost)[:3]}")
        if len(new.passed) <= len(old.passed):
            out.append(f"no improvement: {len(new.passed)} tests pass, {len(old.passed)} before")
    if old is not None and hidden_old is not None:
        # progress on what the writer sees must show on what it does not see
        gained, hidden_gained = new.rate - old.rate, hidden_new.rate - hidden_old.rate
        if hidden_gained < -0.01 or (gained > 0.05 and hidden_gained < GENERALISES * gained):
            out.append("the new rules do not generalise: hidden tests did not improve with the known ones")
    return out
