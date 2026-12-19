"""The smart recorder: spend real-app requests where something can still be learned. Works for any app with an app file.

How it decides. A *situation* is a compact summary of the rows that belong to one group of entities (an order with its
items and payment), so "paid, half shipped" is one situation whatever the IDs are. For every situation the recorder keeps
the shortest known way to reach it and which requests were not tried there. It then picks the (situation, request) pair
with the best value for its cost:
  value: kinds of request never tried in that situation first, then requests tried least often anywhere, and operations
         whose outcome we cannot predict yet
  cost:  one request if we are already there, otherwise a reset plus the way back
A refused request usually leaves the situation as it was, so many refusals are collected in a single visit. A quarter of the
sequences are plain random walks, in case these rules have a blind spot.

Measured offline (a faithful dupe in the role of the real app, 1,200 requests, 5 seeds): mistakes found in dupe v2 / v3 are
16 / 17 on average, against 14 / 12 for a random explorer. Steering by where two dupes disagree was tried too and did not help.
"""

from __future__ import annotations

import random
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from itertools import product
from typing import Any, Callable

from dupe.app import AppSpec, Operation, kind_of, made_up
from dupe.contracts import Action, Observation, Step, Trace
from dupe.traces.canonical import ISO_TS_PATTERN
from dupe.traces.cases import did_something

Group = dict[str, list[str]]  # entity kind -> symbols


# -- what can be tried -----------------------------------------------------------

@dataclass(frozen=True)
class Try:
    op: str
    group: int
    choice: tuple[tuple[str, Any], ...]  # placeholder -> symbol or value
    key: tuple  # the same request described without symbols: comparable across groups and sequences
    odd: bool = False  # a malformed request: an ID that does not exist, or an empty list
    empty: str = ""  # the list of the body that is sent empty
    second: tuple[tuple[str, Any], ...] = ()  # the second entry of every list in the body

    def action(self, app: AppSpec, new_symbol: str | None) -> Action:
        return app.operations[self.op].action(dict(self.choice), new_symbol, self.empty,
                                              dict(self.second) if self.second else None)


def seed_groups(app: AppSpec, seed: dict[str, Any]) -> tuple[list[Group], Group]:
    """(groups of entities that belong together, entities shared by all). A seed file may list its groups; otherwise the
    n-th entries of each kind in the app file form group n."""
    many = {k for k, v in app.entities.items() if len(v) > 1}
    if "groups" in seed:
        groups = [{k: [v] if isinstance(v, str) else list(v) for k, v in g.items()} for g in seed["groups"]]
        many = {k for g in groups for k in g}
    else:
        groups = [{k: [app.entities[k][i]] for k in sorted(many)} for i in range(max((len(app.entities[k]) for k in many), default=1))]
    return groups, {k: list(v) for k, v in app.entities.items() if k not in many and v}


class Space:
    def __init__(self, app: AppSpec, seed: dict[str, Any]) -> None:
        self.app = app
        self.groups, self.shared = seed_groups(app, seed)
        self.values = {**app.values, **seed.get("values", {})}

    def tries(self, created: list[tuple[str, str, int]], bindings: dict[str, str]) -> list[Try]:
        """Every request that can be sent now. `created` = (kind, symbol, group) made during this sequence."""
        out: list[Try] = []
        for g in range(len(self.groups)):
            own = {k: list(v) for k, v in self.groups[g].items()}
            for kind, sym, owner in created:
                if owner == g and sym in bindings:
                    own.setdefault(kind, []).append(sym)
            for op in self.app.operations.values():
                out += self._for(op, g, own) + self._odd(op, g, own, bindings)
        return out

    def _for(self, op: Operation, g: int, own: Group) -> list[Try]:
        names = op.placeholders
        entities = [n for n in names if kind_of(n) in self.app.entities]
        if not any(kind_of(n) in own for n in entities) and g > 0:
            return []  # touches nothing of this group (e.g. a list): offer it once
        options: list[list[tuple[str, Any, str]]] = []  # per placeholder: (name, symbol or value, role)
        for n in names:
            if n in self.values and kind_of(n) not in self.app.entities:
                options.append([(n, v, repr(v)) for v in self.values[n]])
            elif kind_of(n) in self.shared:
                options.append([(n, s, "shared") for s in self.shared[kind_of(n)]])
            else:
                syms = own.get(kind_of(n), [])
                options.append([(n, s, f"{n}{i}") for i, s in enumerate(syms)])
        combos = [c for c in product(*options)]
        if len(entities) > 1:  # also once per entity: something that belongs to another group
            other = self.groups[(g + 1) % len(self.groups)]
            for i, n in enumerate(names):
                if n in entities[1:] and kind_of(n) in other and len(self.groups) > 1:
                    mixed = [o[:1] for o in options]
                    mixed[i] = [(n, other[kind_of(n)][0], "other")]
                    combos += list(product(*mixed))
        return [Try(op.name, g, tuple((n, v) for n, v, _ in c), (op.name, *(r for _, _, r in c))) for c in combos] + self._pairs(op, g, options)

    def _pairs(self, op: Operation, g: int, options: list[list[tuple[str, Any, str]]]) -> list[Try]:
        """The same request with two entries in its lists: two different entities of a kind if the group has them, else the
        group's own and another group's."""
        if not op.lists or not all(options):
            return []
        inside = Operation(op.name, op.method, "", {k: v for k, v in (op.body or {}).items() if isinstance(v, list)}, entities=op.entities).placeholders
        out = []
        for i, n in enumerate(op.placeholders):
            if n not in inside or kind_of(n) not in self.app.entities:
                continue
            first = [o[0] for o in options]
            more = options[i][1] if len(options[i]) > 1 else None
            if more is None and len(self.groups) > 1 and kind_of(n) in self.groups[(g + 1) % len(self.groups)]:
                more = (n, self.groups[(g + 1) % len(self.groups)][kind_of(n)][0], "other")
            if more is None or more[1] == first[i][1]:
                continue
            a, b = {m: v for m, v, _ in first}, {m: v for m, v, _ in first} | {n: more[1]}
            for x, y, order in ((a, b, ""), (b, a, "reversed")):
                out.append(Try(op.name, g, tuple(x.items()), (op.name, "two", n, more[2], order), second=tuple(y.items())))
        return out


    def _odd(self, op: Operation, g: int, own: Group, bindings: dict[str, str]) -> list[Try]:
        """Requests a careless client sends: one with an unknown ID per entity, and one per list sent empty."""
        if g > 0:
            return []  # the answer does not depend on the group
        first: dict[str, Any] = {}
        for n in op.placeholders:
            known = [*own.get(kind_of(n), []), *self.shared.get(kind_of(n), [])] if kind_of(n) in self.app.entities else self.values.get(n, [])
            if not known:
                return []
            first[n] = known[0]
        out = [Try(op.name, g, tuple({**first, n: made_up(bindings[first[n]])}.items()), (op.name, "unknown", n), True)
               for n in op.placeholders if kind_of(n) in self.app.entities and first[n] in bindings]
        return out + [Try(op.name, g, tuple(first.items()), (op.name, "empty", path), True, path) for path in op.lists]


# -- which situation are we in -----------------------------------------------------

def _number_class(v: Any, row_max: float) -> str:
    return "0" if v == 0 else "max" if v == row_max else "some" if v > 0 else "negative"


def situation(app: AppSpec, obs: Observation, ids: set[str]) -> tuple:
    """Rows reachable from `ids`, reduced to words: single-word texts as they are, times to set/unset, numbers to 0 / some / the largest
    in the row. Rows that look the same are counted once, twice or "more"."""
    known, rows, todo = set(ids), {}, True
    while todo:
        todo = False
        for table, rs in obs.entities.items():
            for i, r in enumerate(rs):
                if (table, i) in rows:
                    continue
                if any(str(r.get(c)) in known for c in r if c == "id" or c.endswith("_id")):
                    rows[(table, i)] = r
                    if r.get("id") is not None and str(r["id"]) not in known:
                        known.add(str(r["id"]))
                        todo = True
    seen: Counter = Counter()
    for (table, _), r in rows.items():
        nums = [v for k, v in r.items() if isinstance(v, (int, float)) and not isinstance(v, bool) and not _is_ref(k)]
        top = max(nums, default=0)
        words = []
        for k in sorted(r):
            v = r[k]
            if _is_ref(k) or (isinstance(v, str) and app.ids.full.match(v)):
                continue
            if v is None or isinstance(v, bool):
                words.append((k, v))
            elif isinstance(v, (int, float)):
                words.append((k, _number_class(v, top)))
            elif ISO_TS_PATTERN.match(str(v)):
                words.append((k, "time"))
            elif _WORD.match(str(v)):  # a status or kind; names, emails and free text say who it is, not how it stands
                words.append((k, str(v)))
        seen[(table, tuple(words))] += 1
    return tuple(sorted(((t, w, min(n, 3)) for (t, w), n in seen.items()), key=repr))


_WORD = re.compile(r"^[A-Za-z][A-Za-z_-]{0,39}$")


def _is_ref(column: str) -> bool:
    return column == "id" or column.endswith("_id")


# -- one running sequence -------------------------------------------------------------

class Session:
    """A sequence being played on one system, with what is needed to choose the next request."""

    def __init__(self, driver: Any, space: Space, seed_id: str, settle_s: float = 0.0) -> None:
        self.driver, self.space, self.seed_id, self.settle_s = driver, space, seed_id, settle_s
        driver.reset(seed_id)
        self.obs: Observation = driver.observe()
        self.created: list[tuple[str, str, int]] = []
        self.path: list[Try] = []
        self.changes: list[Try] = []  # only the requests that did something: the shortest way to the same state
        self.steps: list[Step] = []
        self.hidden: list[tuple[str, ...]] = [() for _ in space.groups]  # accepted requests that changed no watched row
        self.where = [self._look(g) for g in range(len(space.groups))]

    def _look(self, g: int) -> tuple:
        syms = [s for v in self.space.groups[g].values() for s in v] + [s for _, s, o in self.created if o == g]
        ids = {self.driver.bindings[s] for s in syms if s in self.driver.bindings}
        return situation(self.space.app, self.obs, ids), self.hidden[g]

    def do(self, t: Try) -> Step:
        op = self.space.app.operations[t.op]
        symbol = f"{op.creates['symbol']}{len(self.created) + 1}" if op.creates else None
        action = t.action(self.space.app, symbol)
        before, t0 = self.obs, time.perf_counter()
        response = self.driver.call(action)
        elapsed = (time.perf_counter() - t0) * 1000
        if op.method != "GET":
            self.driver.settle(self.settle_s)
            self.obs = self.driver.observe()
        step = Step(index=len(self.steps), action=action, response=response, before=before, after=self.obs, elapsed_ms=elapsed)
        self.steps.append(step)
        self.path.append(t)
        if did_something(step):
            self.changes.append(t)
        if symbol and symbol in self.driver.bindings:
            self.created.append((op.creates["entity"], symbol, t.group))
        if op.method != "GET":
            changed = self.obs != before
            if changed:
                self.hidden[t.group] = ()
            elif response.status < 400 and t.op not in self.hidden[t.group]:
                self.hidden[t.group] = tuple(sorted((*self.hidden[t.group], t.op)))
            self.where = [self._look(g) for g in range(len(self.where))]
        return step


# -- the recorder -----------------------------------------------------------------------

@dataclass
class Place:
    """One situation of one group: the shortest known way there and the requests not tried yet."""
    path: list[Try]
    group: int = 0
    open: dict[tuple, Try] = field(default_factory=dict)
    tried: set[tuple] = field(default_factory=set)
    ops: set[str] = field(default_factory=set)  # kinds of request tried here
    visits: int = 0


@dataclass
class Stats:
    requests: int = 0
    sequences: int = 0
    situations: int = 0
    outcomes: int = 0
    seconds: float = 0.0


RESET_COST = 1.5  # a reset takes about as long as this many requests
NEW_KIND = 4.0  # how much more a kind of request is worth where it was never tried
NEVER_ACCEPTED = 1.0  # extra worth of a kind of request the app has refused every time so far
ODD = 6.0  # worth of the first malformed request of a kind; they cost little, as they rarely change anything
ODD_TIMES = 3
RANDOM = 0.25  # share of sequences that are a plain random walk: a safety net against a blind spot in the rules here
MIXED = 0.15  # share of sequences that work on several groups at once
WALK = 10  # length of a random walk
HARVEST = 4  # requests we expect to make in a place once we are there


class Recorder:
    def __init__(self, app: AppSpec, seed: dict[str, Any], seed_id: str, make_driver: Callable[[], Any], *, rng_seed: int = 0,
                 settle_s: float = 0.0, max_length: int = 30) -> None:
        self.app, self.seed_id, self.settle_s, self.max_length = app, seed_id, settle_s, max_length
        self.space, self.driver = Space(app, seed), make_driver()
        self.rng = random.Random(rng_seed)
        self.places: dict[tuple, Place] = {}
        self.key_count: Counter = Counter()  # how often each request was tried, anywhere
        self.op_outcomes: dict[str, Counter] = {}  # operation -> how often each outcome was seen
        self.op_moves: Counter = Counter()  # accepted and led to another situation
        self.outcomes: Counter = Counter()
        self.stats = Stats()

    def _value(self, t: Try, place: Place) -> float:
        """How much we expect to learn: rarely tried requests, and operations whose outcome we cannot predict yet."""
        if t.odd:  # the answer rarely depends on the situation: once early on, a few more times elsewhere, then no more
            return ODD / (1 + self.key_count[t.key]) ** 3 if self.key_count[t.key] < ODD_TIMES else 0.0
        seen = self.op_outcomes.get(t.op)
        if not seen:
            return 2.0 * NEW_KIND
        n = seen.total()
        unsure = 1 - max(seen.values()) / (n + 1)
        moves = self.op_moves[t.op] / n
        first = 1.0 if t.op in place.ops else NEW_KIND  # every kind of request once, then more values of it
        never = NEVER_ACCEPTED if not any(status < 400 for status, _ in seen) else 0.0
        return first * (0.1 + unsure + moves + never) / (1 + self.key_count[t.key]) ** 0.5

    def _place_value(self, p: Place) -> float:
        best = sorted((self._value(t, p) for t in p.open.values()), reverse=True)[:HARVEST]
        return sum(best) / (RESET_COST + len(p.path) + HARVEST) / (1 + p.visits) ** 0.5

    def _note_places(self, s: Session) -> None:
        tries = None
        for g, where in enumerate(s.where):
            p = self.places.get(where)
            if p is not None and len(p.path) <= len(s.changes):
                continue
            if p is None:
                p = self.places[where] = Place(list(s.changes), g)
            else:
                p.path, p.group = list(s.changes), g
            tries = tries if tries is not None else self.space.tries(s.created, s.driver.bindings)
            # symbols differ between ways to the same situation, so the open requests are taken from the shortest way
            p.open = {t.key: t for t in tries if t.group == g and t.key not in p.tried}

    def _best_here(self, s: Session, group: int | None) -> tuple[float, Try] | None:
        fresh = [t for t in self.space.tries(s.created, s.driver.bindings) if group in (None, t.group) and t.key not in self.places[s.where[t.group]].tried]
        if not fresh:
            return None
        def value(t: Try) -> float:
            return self._value(t, self.places[s.where[t.group]])

        t = max(fresh, key=lambda t: value(t) * (1 + 0.1 * self.rng.random()))
        return (value(t), t) if value(t) > 0 else None

    def _best_place(self) -> tuple[float, Place] | None:
        usable = [p for p in self.places.values() if p.open and len(p.path) < self.max_length - 2]
        if not usable:
            return None
        p = max(usable, key=lambda p: self._place_value(p) * (1 + 0.1 * self.rng.random()))
        return self._place_value(p), p

    def run(self, budget: int, sink: Callable[[Trace], None], log: Callable[[str], None] = lambda s: None) -> Stats:
        t0, start = time.perf_counter(), self.stats.requests
        while self.stats.requests - start < budget:
            s = Session(self.driver, self.space, self.seed_id, self.settle_s)
            self._note_places(s)
            if self.rng.random() < RANDOM:
                self._random_walk(s, min(WALK, budget - (self.stats.requests - start)))
                self._finish(s, sink, t0)
                continue
            target = self._best_place()
            if target is None:
                log("nothing left to try")
                break
            target[1].visits += 1
            # mostly one group at a time: with two, a mistake on one hides mistakes on the other
            focus = None if self.rng.random() < MIXED else target[1].group
            for t in target[1].path[:budget - (self.stats.requests - start)]:
                self._step(s, t)
            while len(s.path) < self.max_length and self.stats.requests - start < budget:
                here = self._best_here(s, focus)
                if here is None:
                    break
                other = self._best_place()
                if other and s.path and other[0] > here[0]:
                    break  # more to learn per request somewhere else
                self._step(s, here[1])
            self._finish(s, sink, t0)
            if self.stats.sequences % 10 == 0:
                log(f"{self.stats.requests - start}/{budget} requests, {len(self.places)} situations, "
                    f"{len(self.outcomes)} outcomes, {self.stats.seconds:.0f}s")
        return self.stats

    def _finish(self, s: Session, sink: Callable[[Trace], None], t0: float) -> None:
        self.stats.sequences += 1
        sink(Trace(system="real", app=self.app.name, app_version=self.app.version, seed_id=self.seed_id,
                   sequence_id=f"smart-{self.seed_id}-{self.stats.sequences}", steps=s.steps))
        self.stats.situations, self.stats.outcomes = len(self.places), len(self.outcomes)
        self.stats.seconds = time.perf_counter() - t0

    def _random_walk(self, s: Session, length: int) -> None:
        for _ in range(length):
            tries = [t for t in self.space.tries(s.created, s.driver.bindings) if self.app.operations[t.op].method != "GET" and not t.odd]
            op = self.rng.choice(sorted({t.op for t in tries}))
            self._step(s, self.rng.choice([t for t in tries if t.op == op]))

    def _step(self, s: Session, t: Try) -> None:
        where = s.where[t.group]
        step = s.do(t)
        place = self.places[where]
        place.tried.add(t.key)
        if not t.odd:
            place.ops.add(t.op)
        place.open.pop(t.key, None)
        self.stats.requests += 1
        self.key_count[t.key] += 1
        error = self.app.error_of(step.response.body)[1] if step.response.status >= 400 else None
        outcome = (step.response.status, self.app.ids.embedded.sub("#", str(error)))
        self.op_outcomes.setdefault(t.op, Counter())[outcome] += 1
        self.outcomes[(t.op, *outcome)] += 1
        if step.response.status < 400 and s.where[t.group] != where:
            self.op_moves[t.op] += 1
        self._note_places(s)
