"""The builder's loop on a tiny made-up shop: the judge, the safety check, the feedback and the acceptance gate.
`Shop` plays the real app; weaker copies of it play what a writer might hand in."""
import json
from pathlib import Path

import pytest

from dupe.app import load_app
from dupe.build.feedback import render
from dupe.build.judge import gate, judge, load_tests
from dupe.build.lint import lint
from dupe.build.run import Build
from dupe.build.workspace import create
from dupe.explore.smart import Recorder
from dupe.replica.runtime import Rejected, Replica, Reply
from dupe.traces.record import append_jsonl

APP = """
name = "shop"
version = "1"
[http]
base_url = "http://shop.invalid"
ready = { path = "/up" }
[database]
admin_dsn = "postgresql://none/none"
name = "shop"
[ids]
style = "serial"
[auth.admin]
token = "x"
header = "t"
value = "{token}"
[tables]
orders = { columns = ["id", "status", "total", "refunded"] }
refunds = { columns = ["id", "order_id", "amount"] }
[entities]
order = ["o1", "o2"]
[values]
amount = [5, 20, 999]
[[operations]]
name = "pay"
path = "/orders/{order}/pay"
[[operations]]
name = "refund"
path = "/orders/{order}/refund"
body = { amount = "{amount}" }
creates = { entity = "refund", symbol = "r", path = "refund.id" }
[[operations]]
name = "get_order"
method = "GET"
path = "/orders/{order}"
"""

GOOD = '''
from dupe.replica.runtime import Rejected, Replica, Reply


class Dupe(Replica):
    app_name = "shop"

    def routes(self):
        return [("POST", "/orders/{id}/pay", self.pay), ("POST", "/orders/{id}/refund", self.refund), ("GET", "/orders/{id}", self.read)]

    def order(self, i):
        o = self._get("orders", id=int(i))
        if o is None:
            raise Rejected(404, "missing", f"No order {i}")
        return o

    def pay(self, i, body):
        o = self.order(i)
        if o["status"] != "new":
            raise Rejected(400, "invalid", f"Order {o['id']} is {o['status']}")
        o["status"] = "paid"
        return {"order": dict(o)}

    def refund(self, i, body):
        o = self.order(i)
        rid = self._new_id("refund")
        if body["amount"] > o["total"] - o["refunded"] or o["status"] == "new":
            raise Rejected(400, "invalid", "Too much")
        o["refunded"] += body["amount"]
        self._insert("refunds", {"id": rid, "order_id": o["id"], "amount": body["amount"]})
        return Reply(201, {"refund": {"id": rid, "left": o["total"] - o["refunded"]}})

    def read(self, i, body):
        return {"order": dict(self.order(i))}
'''
EMPTY = GOOD.split("    def order")[0].replace('[("POST", "/orders/{id}/pay", self.pay), ("POST", "/orders/{id}/refund", self.refund), ("GET", "/orders/{id}", self.read)]', "[]")
NO_LIMIT = GOOD.replace('body["amount"] > o["total"] - o["refunded"] or ', "")
MEMORISED = GOOD.replace('o["total"] - o["refunded"] or', '{30: 30, 45: 45}.get(o["total"], 0) - o["refunded"] or')  # right on s1 only


@pytest.fixture
def shop(tmp_path, monkeypatch):
    seeds = tmp_path / "apps" / "shop" / "seeds"
    seeds.mkdir(parents=True)
    (tmp_path / "apps" / "shop" / "app.toml").write_text(APP.replace('order = ["o1", "o2"]', 'order = ["o1", "o2"]\nrefund = []'))
    for name, totals in (("s1", (30, 45)), ("s2", (12, 400))):
        orders = [{"id": 7 + i, "status": "new", "total": t, "refunded": 0} for i, t in enumerate(totals)]
        (seeds / f"{name}.state.json").write_text(json.dumps({"orders": orders, "refunds": []}))
        (seeds / f"{name}.facts.json").write_text(json.dumps({"reads": {}, "rows": {"orders": [{**orders[0], "owner": "Ana Cruz"}]}, "facts": {}}))
        (seeds / f"{name}.json").write_text(json.dumps({"template": "", "bindings": {"o1": "7", "o2": "8"}}))
    monkeypatch.setenv("DUPE_APPS_DIR", str(tmp_path / "apps"))
    real = tmp_path / "real.py"
    real.write_text(GOOD)
    from dupe.conform.evaluate import load_replica_class
    files = {}
    for name, store, rng in (("train", "s1", 1), ("check", "s2", 2)):
        files[name] = tmp_path / f"{name}.jsonl"
        Recorder(load_app("shop"), json.loads((seeds / f"{store}.json").read_text()), store, load_replica_class(real), rng_seed=rng
                 ).run(150, lambda t, f=files[name]: append_jsonl(f, t))
    create(tmp_path / "run", "shop", ["s1", "s2"], [files["train"]], [files["check"]], "echo check")
    return tmp_path / "run"


def hand_in(run, source):
    (run / "workspace" / "dupe.py").write_text(source)
    return Build(run)


def test_a_build_goes_from_nothing_to_accepted(shop):
    b = hand_in(shop, EMPTY)
    assert "0 of" in b.check() and "/pay" in b.check()
    b = hand_in(shop, NO_LIMIT)
    assert "Too much" in b.check()
    first = b.submit()
    assert first["accepted"] and 0 < first["known_rate"] < 1
    b = hand_in(shop, GOOD)
    assert "No mistakes left" in b.check()
    done = b.submit()
    assert done["accepted"] and done["known_rate"] == done["hidden_rate"] == 1
    assert (shop / "private" / "accepted_2.py").read_text() == GOOD
    again = b.submit()
    assert not again["accepted"] and "no improvement" in again["reasons"][0]


def test_memorising_one_store_is_caught_by_the_hidden_one(shop):
    assert hand_in(shop, NO_LIMIT).submit()["accepted"]
    b = hand_in(shop, MEMORISED)
    assert "No mistakes left" in b.check()  # perfect on everything the writer can see
    r = b.submit()
    print(r)
    assert not r["accepted"] and "do not generalise" in r["reasons"][0]


def test_a_version_that_crashes_or_changes_between_runs_is_refused(shop):
    r = hand_in(shop, GOOD.replace('o["status"] = "paid"', 'o["status"] = o["nope"]')).submit()
    assert not r["accepted"] and "crashes" in r["reasons"][0]
    b = hand_in(shop, GOOD)
    good, tests = b.verdict("train"), b.tests("train")
    from dupe.conform.evaluate import load_replica_class
    (shop / "other.py").write_text(NO_LIMIT)
    other = judge(load_replica_class(shop / "other.py"), tests)
    assert any("deterministic" in x for x in gate(good, None, good, None, other))


@pytest.mark.parametrize("line, why", [
    ("import os", "import of os"),
    ("from pathlib import Path", "import from pathlib"),
    ("x = open('a')", "open is not allowed"),
    ("x = ().__class__", "__class__"),
    ("def f(self): return self.bindings", "symbols"),
    ("import json\nx = json.codecs", "no access to files"),
    ("x = 'Ana Cruz'", "a value of one store"),
    ("def f(:", "line"),
])
def test_what_a_dupe_may_not_contain(shop, line, why):
    problems = lint(GOOD + "\n" + line + "\n", load_app("shop"), ["s1", "s2"])
    assert len(problems) == 1 and why in problems[0]


def test_the_reference_dupe_is_clean_and_ids_are_caught():
    app = load_app("medusa")
    assert lint("class A:\n    'order_01MA1QVQBW9DD5T82Q18X062T9 in a docstring is fine'\n", app, ["s1"]) == []
    assert "a literal ID" in lint("x = 'order_01MA1QVQBW9DD5T82Q18X062T9'", app, ["s1"])[0]


def test_the_workspace_holds_observations_but_no_hidden_test(shop):
    work = shop / "workspace"
    text = "\n".join(p.read_text() for p in work.rglob("*") if p.is_file())
    assert "Too much" in (work / "observations" / "refund.md").read_text()
    assert "status 201" in (work / "observations" / "refund.md").read_text()  # successes too, not only the last request of a test
    assert "check.jsonl" not in text and "private" not in text
    assert all(t.trace.seed_id == "s1" for t in load_tests([shop.parent / "train.jsonl"]))


def test_feedback_shows_the_shortest_example_and_groups_the_rest(shop):
    b = hand_in(shop, NO_LIMIT)
    text = render(b.verdict("train"), limit=1)
    assert "### 1." in text and "### 2." not in text
    assert "real app: 400 invalid Too much" in text and "your dupe: 201" in text


def test_new_recordings_expose_what_the_first_ones_did_not_show(shop):
    from dupe.build.workspace import create as again

    wrong = GOOD.replace('if o["status"] != "new":', 'if o["status"] != "new" and o["refunded"] == 0:')  # a second payment after a refund
    b = hand_in(shop, wrong)
    before = b.verdict("train")
    more = shop.parent / "more.jsonl"
    from dupe.conform.evaluate import load_replica_class
    app = load_app("shop")
    Recorder(app, json.loads((app.seeds_dir / "s2.json").read_text()), "s2", load_replica_class(shop.parent / "real.py"), rng_seed=7,
             max_length=40).run(300, lambda t: append_jsonl(more, t))
    again(shop, "shop", ["s1", "s2"], [Path(p) for p in b.config["train"]] + [more], [Path(p) for p in b.config["check"]], "echo check")
    after = Build(shop).verdict("train")
    assert after.total > before.total and len(after.mistakes) > 0
    assert (shop / "workspace" / "dupe.py").read_text() == wrong  # the writer's work is kept


def test_numbers_go_on_after_the_seed_without_setup(shop):
    from dupe.conform.evaluate import load_replica_class

    (shop / "r.py").write_text(GOOD)
    r = load_replica_class(shop / "r.py")()
    r.reset("s1")
    assert [r._new_id("orders"), r._new_id("orders"), r._new_id("refunds")] == [9, 10, 1]


def test_a_long_answer_is_told_by_its_differences():
    from dupe.build.brief import Briefer

    first = {"order": {"id": "o1", "total": 40, "raw_total": {"value": "40", "precision": 20}, "buyer": {"name": "x", "city": "y"},
                       "items": [{"id": "i1", "qty": 3, "sku": "a", "title": "b", "note": None}]}}
    now = json.loads(json.dumps(first))
    now["order"]["total"], now["order"]["raw_total"]["value"] = 30, "30"
    del now["order"]["buyer"]
    now["order"]["paid"] = True
    b = Briefer({"/orders/o1": first})
    assert b.answer(now, "x.json").splitlines() == [
        "order: same as 'order' in the first GET /orders/o1, except:", "  ~ total: 40 -> 30", "  + paid: true", "  - missing here: buyer.*"]
    assert b.twins == {"raw_"}
    assert b.answer(now, "y.json") == "order: same as 'order' in answers/x.json"
    odd = {"order": {**first["order"], "raw_total": {"value": "41", "precision": 20}}}
    assert "raw_total" in Briefer({}).answer(odd, "z.json")  # a twin that disagrees is not left out


def test_a_refused_request_that_mattered_is_named_and_not_held_against_a_right_dupe(shop, monkeypatch):
    """In this shop a refused refund still uses up a place in the queue. The cut tests leave that refund out."""
    from dupe.conform.evaluate import load_replica_class

    queue = GOOD.replace("        rid = self._new_id", "        self.n = getattr_n(self) + 1\n        rid = self._new_id").replace(
        '"left": o["total"] - o["refunded"]}}', '"left": o["total"] - o["refunded"], "place": self.n}}').replace(
        "class Dupe(Replica):", "def getattr_n(d):\n    return d.n\n\n\nclass Dupe(Replica):\n    def on_reset(self, templates):\n        self.n = 0\n").replace(
        "        if body[", "        if body['amount'] == 5 and o['status'] == 'new':\n            raise Rejected(400, 'invalid', 'Pay first')\n        if body[")
    real = shop.parent / "queue.py"
    real.write_text(queue)
    app = load_app("shop")
    f = shop.parent / "queue.jsonl"
    Recorder(app, json.loads((app.seeds_dir / "s1.json").read_text()), "s1", load_replica_class(real), rng_seed=3).run(200, lambda t: append_jsonl(f, t))
    monkeypatch.setattr("dupe.traces.cases._touched_existing_rows", lambda s: False)
    import dupe.traces.cases as cases
    monkeypatch.setattr(cases, "did_something", lambda s: s.action.method != "GET" and 0 < s.response.status < 400)  # drop refused creates too
    monkeypatch.setattr("dupe.build.judge.did_something", cases.did_something)
    tests = load_tests([f])
    right = judge(load_replica_class(real), tests, workers=1)
    assert right.bad_cuts > 0 and not right.mistakes
    forgetful = shop.parent / "forgetful.py"  # counts only accepted refunds
    forgetful.write_text(queue.replace("        self.n = getattr_n(self) + 1\n", "").replace('        o["refunded"] +=', '        self.n += 1\n        o["refunded"] +='))
    wrong = judge(load_replica_class(forgetful), tests, workers=1)
    assert wrong.mistakes and "left out here" in render(wrong)


def test_the_writer_sees_dates_that_mean_something(shop):
    from dupe.build.workspace import shorten

    t = load_tests([shop.parent / "train.jsonl"])[0]
    assert shorten('{"at": "2026-12-19T10:00:00.12Z", "b": "2026-12-19T10:00:00+00:00", "never": "0001-01-01T00:00:00Z", "send": "2032-03-01T09:00:00Z"}', t) == (
        '{"at": <time>, "b": <time>, "never": "0001-01-01T00:00:00Z", "send": "2032-03-01T09:00:00Z"}')


@pytest.mark.parametrize("name", ["listmonk", "vikunja", "medusa"])
def test_the_published_dupes_give_every_answer_of_their_exam(name):
    from dupe.conform.bodies import score_files
    from dupe.conform.evaluate import load_replica_class

    b = score_files(load_replica_class(Path(f"apps/{name}/dupe.py"))(), [Path(f"apps/{name}/exam.jsonl.gz")])
    assert b.diverged == 0 and sum(b.matching.values()) == sum(b.responses.values()) >= 400
