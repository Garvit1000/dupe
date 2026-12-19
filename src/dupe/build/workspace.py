"""The folder a writer works in. It holds everything the writer may know and nothing else:

    GUIDE.md           what to write and how it is judged
    observations/      per operation: every different outcome seen on the real app, with its shortest example
    answers/           full answers of the real app, one file per example
    stores/            the starting state and known facts of each store
    runtime.py         the base class the dupe builds on
    dupe.py            the file to write
    check.sh           runs the tests and prints the most important mistakes

The run folder around it also has private/ (recordings, hidden tests, history), which the writer is not told about.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from dupe.app import AppSpec, load_app
from dupe.build.brief import Briefer
from dupe.build.judge import Test, load_tests
from dupe.symbols import dig
from dupe.traces.canonical import seed_labels
from dupe.traces.cases import did_something

GUIDE = """# Write a dupe of {app}

A dupe is a small in-memory copy of a real application. Agents practise on it, so it must answer exactly like the real one.
You write the business rules in `dupe.py`. You cannot reach the real application; what is known about it is in this folder.

## The file to write
`dupe.py` holds exactly one subclass of `Replica` (see `runtime.py`, read it first) and any helpers it needs.

```python
from dupe.replica.runtime import Rejected, Replica, Reply

class Dupe(Replica):
    app_name = "{app}"
    uses_facts = True

    def routes(self):
        return [("POST", "/path/{{id}}/action", self.action)]   # handler gets the path parts, then the request body (a dict)
```

- `self.state[table]` is a list of rows: exactly the watched tables and columns listed below. Change these rows as the real app does.
- A handler returns the full answer (a dict) for status 200, `Reply(status, body)` for another success status, or raises
  `Rejected(status, type, message)`. A rejected request is undone completely. `keep=True` keeps what was changed before it.
- `self.hidden` is a dict for what the rules must remember but no watched table shows. It is undone and reset with the state.
- `self.seed` (read only, do not change it) holds facts about the untouched store: `self.seed["reads"]` maps each GET path to its first
  answer, `self.seed["rows"]` has the watched rows with all their columns, `self.seed["facts"]` has named values{facts}.
- {id_help} `self._now()` is the current time; `self._get`, `self._all` and `self._insert` find and add rows.
  Copy with `from dupe.plain import copy_plain`. `on_reset(templates)` runs after every reset.

## How it is judged
Recordings of the real app are replayed as short tests. In each test every request must match in all of these:
status, error type and text, changes to the watched rows, and **every value of the full answer**. {id_rule} Times the
app makes itself (now) only have to be times of today; any other date must be equal. A refused request answers `{error_shape}`; `error_body` already builds that. Whatever the real app does is right, even when it
looks like a bug. Hidden tests, partly from situations you have not seen, decide whether a version is accepted.

## Reading the observations
Answers are long and mostly repeat themselves, so each example lists only what differs from an answer you already have: `~` changed,
`+` added, `-` missing. "The first GET ..." is in `self.seed["reads"]`, so you can build answers from it the same way. {twins}
IDs are shown as symbols or numbered in order of appearance (`ordch_#1`), times the app made itself as <time> (other dates are shown, and must be equal). The complete answers are in answers/; open one only when the short form is not enough.

## Rules
- Find the rule behind the examples; never handle a single example. Prices, quantities and the number of orders or products
  differ between stores, and hidden tests use other combinations.
- No value of a store may be in the code (names, IDs, emails, addresses). Read them from the state or `self.seed`; `self.bindings` is not
  allowed either. The same goes for dates the app uses for "never": take them from an answer.
- Allowed imports: {imports}. No files, no network, no `getattr`, no `print`.
- If you must guess, choose the simplest rule that fits all examples, and mark it with a comment `GUESS`.

## How to work
Run `bash check.sh` (about {seconds} seconds). It checks the file, runs all known tests and prints the most important mistakes
with examples. Fix causes, not single tests, and run it again. Start with statuses and errors, then state, then full answers.
Use only the files in this folder.

## Operations
{operations}

## Watched tables
{tables}

## Stores
{stores}
"""


def names(test: Test) -> dict[str, str]:
    """Labels of the canonical form -> the symbol used in requests, e.g. "<r:95421d38>" -> "{o1}"."""
    app = load_app(test.trace.app)
    start = test.trace.start or test.trace.steps[0].before
    labels = seed_labels(start.entities, app.ids.full)
    bindings = json.loads((app.seeds_dir / f"{test.trace.seed_id}.json").read_text())["bindings"]
    return {labels[v]: "{" + k + "}" for k, v in reversed(bindings.items()) if v in labels}


def readable(text: str, test: Test) -> str:
    table = names(test)
    return re.sub(r"<r:[0-9a-f]+(?:\.\d+)?>", lambda m: table.get(m.group(0), m.group(0)), text)


GENERATED_TIME = re.compile(r'"202[5-9]-\d{2}-\d{2}[T ][0-9:.]+(?:Z|[+-]\d{2}:?\d{2})?"')


def shorten(text: str, test: Test) -> str:
    """IDs as their symbol or as prefix_#1, prefix_#2 in order of appearance, and times as <time>: long, and only their identity matters."""
    app = load_app(test.trace.app)
    bindings = json.loads((app.seeds_dir / f"{test.trace.seed_id}.json").read_text())["bindings"]
    known = {v: "{" + k + "}" for k, v in reversed(bindings.items())}
    for s in test.trace.steps:  # what the sequence created
        for symbol, path in s.action.bind.items():
            try:
                known.setdefault(str(dig(s.response.body, path)), "{" + symbol + "}")
            except (KeyError, IndexError, TypeError, ValueError):
                continue
    counts: dict[str, int] = {}

    def name(m: re.Match[str]) -> str:
        v = m.group(0)
        if v not in known:
            prefix = v.rsplit("_", 1)[0] if "_" in v else "id"
            counts[prefix] = counts.get(prefix, 0) + 1
            known[v] = f"{prefix}_#{counts[prefix]}"
        return known[v]

    # only times the app made itself; a chosen date or the year 0001 is information
    return GENERATED_TIME.sub("<time>", app.ids.embedded.sub(name, text))


def _change_text(c: dict[str, Any]) -> str:
    fields = ", ".join(f"{k}: {json.dumps(a)} -> {json.dumps(b)}" if c["kind"] == "changed" else f"{k}: {json.dumps(b if c['kind'] == 'added' else a)}"
                       for k, (a, b) in c["fields"].items())
    return f"{c['kind']} {c['table']} {json.dumps(c['key'])}: {fields}"


def _outcome(test: Test) -> tuple:
    s, fx = test.trace.steps[-1], test.fixture["steps"][-1]
    if s.response.status >= 400:
        return s.response.status, re.sub(r"<[^>]*>", "#", str(fx["error_message"])), bool(fx["changes"])
    shape = tuple(sorted({(c["table"], c["kind"], tuple(sorted(c["fields"])) if c["kind"] == "changed" else ()) for c in fx["changes"]}))
    return s.response.status, "", shape


ENOUGH = 20_000  # characters per request kind before the remaining outcomes are told without their answers


def write_observations(tests: list[Test], folder: Path, per_outcome: int = 2) -> set[str]:
    """Returns the prefixes of fields that only repeat another field (left out of the short answers)."""
    from dupe.build.feedback import request_line, result_line

    obs, answers = folder / "observations", folder / "answers"
    for d in (obs, answers):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
    by_op: dict[str, dict[tuple, list[Test]]] = {}
    briefers: dict[str, Briefer] = {}
    for t in tests:
        if t.trace.seed_id not in briefers:
            app = load_app(t.trace.app)
            briefers[t.trace.seed_id] = Briefer(json.loads((app.seeds_dir / f"{t.trace.seed_id}.facts.json").read_text())["reads"])
    for t in tests:
        if t.trace.steps[-1].response.status == 0:
            continue
        by_op.setdefault(t.trace.steps[-1].action.label, {}).setdefault(_outcome(t), []).append(t)
    for op, outcomes in sorted(by_op.items()):
        lines = [f"# {op}: {len(outcomes)} different outcomes", ""]
        size = 0
        for n, (key, ts) in enumerate(sorted(outcomes.items(), key=lambda kv: (kv[0][0], -len(kv[1]))), 1):
            lines += [f"## {n}. status {key[0]} {key[1]}".rstrip() + f" (seen {len(ts)} times)"]
            ts = sorted(ts, key=lambda t: len(t.trace.steps))
            picked = [ts[0], *[t for t in ts if t.trace.seed_id != ts[0].trace.seed_id][: per_outcome - 1]]
            if size > ENOUGH:  # many outcomes of one request: the rarer ones in short form
                picked = picked[:1]
            for k, t in enumerate(picked, 1):
                steps = t.trace.steps
                text = [f"Example, store {t.trace.seed_id}:"]
                text += [f"{i + 1}. {request_line(s)} -> {result_line(s, t, i)}" for i, s in enumerate(steps)]
                changes = t.fixture["steps"][-1]["changes"]
                text += ["Row changes of the last request:", *(f"  {_change_text(c)}" for c in changes)] if changes else []
                if steps[-1].response.status >= 400:
                    text.append(f"Full answer: {json.dumps(steps[-1].response.body)}")
                else:
                    name = f"{op}_{n}{'ab'[k - 1]}.json"
                    (answers / name).write_text(json.dumps(steps[-1].response.body, indent=1) + "\n", encoding="utf-8")
                    if size > ENOUGH or (k > 1 and n > 2):  # the second store only for the two most common outcomes
                        text.append(f"Complete answer: answers/{name}")
                    else:
                        short = shorten(briefers[t.trace.seed_id].answer(steps[-1].response.body, name), t)
                        text.append(f"Answer (complete in answers/{name}):\n" + "\n".join(f"  {x}" for x in short.splitlines()))
                lines += [readable("\n".join(text), t), ""]
                size += len(lines[-2])
        (obs / f"{op}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return set().union(*(b.twins for b in briefers.values())) if briefers else set()


def create(run: Path, app_name: str, stores: list[str], train: list[Path], check: list[Path], repo_hint: str) -> None:
    from dupe.build.lint import IMPORTS

    app: AppSpec = load_app(app_name)
    private, work = run / "private", run / "workspace"
    private.mkdir(parents=True, exist_ok=True)
    accepted = json.loads((private / "build.json").read_text())["accepted"] if (private / "build.json").is_file() else 0
    work.mkdir(parents=True, exist_ok=True)
    (private / "build.json").write_text(json.dumps({"app": app_name, "stores": stores, "train": [str(p) for p in train],
                                                    "check": [str(p) for p in check], "accepted": accepted}, indent=1) + "\n")
    tests = load_tests(train)
    twins = write_observations(load_tests(train, beginnings=True), work)
    here = Path(__file__).resolve().parents[1]
    shutil.copy(here / "replica" / "runtime.py", work / "runtime.py")
    about = []
    (work / "stores").mkdir(exist_ok=True)
    for s in stores:
        seed = json.loads((app.seeds_dir / f"{s}.json").read_text())
        for part in ("state", "facts"):
            shutil.copy(app.seeds_dir / f"{s}.{part}.json", work / "stores" / f"{s}.{part}.json")
        about.append(f"- **{s}**: {seed.get('description', '')} Files: stores/{s}.state.json, stores/{s}.facts.json.\n  Symbols used in "
                     f"the examples: " + ", ".join(f"{{{k}}} = {v}" for k, v in seed["bindings"].items()))
    ops = "\n".join(f"- `{o.method} {o.path}`" + (f" body `{json.dumps(o.body)}`" if o.body else "") + f" ({o.name})" for o in app.operations.values())
    tables = "\n".join(f"- `{t}`: {', '.join(ts.columns)} (row key: {', '.join(ts.key)})"
                       + (f"; only the newest version per {', '.join(ts.latest_version_of)} is visible" if ts.latest_version_of else "")
                       for t, ts in app.tables.items())
    serial = app.ids.style == "serial"
    shape: dict[str, Any] = {}
    for path, word in ((app.error_type, "type"), (app.error_message, "message")):
        at, keys = shape, path.split(".") if path else []
        for k in keys[:-1]:
            at = at.setdefault(k, {})
        if keys:
            at[keys[-1]] = word
    id_help = ("`self._new_id(table)` gives the next number of that table, going on where the real database stood (a refused request still uses it up); "
               "`self._new_uuid()` makes a UUID."
               if serial else "`self._new_id(prefix)` makes an ID such as `prefix_01J...`.")
    id_rule = ("IDs are plain numbers and must be equal." if serial else
               "IDs count as equal when they stand for the same thing and have the same prefix.")
    named = "; ".join(f"`{n}` = " + (f"for each row of {r['each']} (key: its ID as text) " if "each" in r else "") + f"the answer to GET {r['path']}"
                      + (f" at {r['value']}" if r.get("value") else "") for n, r in app.facts.items())
    (work / "GUIDE.md").write_text(GUIDE.format(app=app_name, facts=f" ({named})" if named else "", twins=("Fields starting with " + ", ".join(f"`{t}`" for t in sorted(twins))
                                                               + " that only repeat their neighbour are left out of the lists (look at one complete answer for their form).") if twins else "", id_help=id_help, id_rule=id_rule, error_shape=json.dumps(shape), imports=", ".join(sorted(IMPORTS - {"__future__"})), operations=ops, tables=tables,
                                                stores="\n".join(about), seconds=max(10, len(tests) // 150)), encoding="utf-8")
    if not (work / "dupe.py").exists():
        (work / "dupe.py").write_text(f'from dupe.replica.runtime import Rejected, Replica, Reply\n\n\nclass Dupe(Replica):\n    app_name = "{app_name}"\n'
                                      "    uses_facts = True\n\n    def routes(self):\n        return []\n")
    (work / "check.sh").write_text(f"#!/bin/bash\n# Checks dupe.py against the known recordings.\n{repo_hint}\n", newline="\n")


__all__ = ["create", "did_something", "readable", "write_observations"]
