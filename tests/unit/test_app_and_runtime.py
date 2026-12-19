"""The shared layer: app files, the general driver, and the base class of every dupe. Uses a made-up second app ("desk":
numeric IDs, its own error shape, times as numbers, 201 answers) so nothing here can quietly depend on Medusa."""
import json
from pathlib import Path

import httpx
import pytest

from dupe.adapters.http_app import HttpAppDriver
from dupe.adapters.medusa_golden import GOLDEN
from dupe.app import AppFileError, load_app, parse_app
from dupe.conform.bodies import score
from dupe.conform.evaluate import app_fixture, evaluate, load_replica_class
from dupe.contracts import Action
from dupe.envs.taskgen import generated_tasks
from dupe.envs.tasks_medusa import TASKS
from dupe.replica.runtime import Rejected, Replica, Reply, compile_route
from dupe.symbols import SYMBOL
from dupe.traces.record import run_sequence

SRC = Path(__file__).resolve().parents[2] / "src" / "dupe"

DESK = """
name = "desk"
version = "1"
[http]
base_url = "http://desk.test"
ready = { path = "/up" }
[database]
admin_dsn = "postgresql://x/postgres"
name = "desk"
[auth.admin]
token = "secret"
header = "api_access_token"
value = "{token}"
[auth.agent]
request = { method = "POST", path = "/login", body = { user = "a" } }
token = "data.key"
header = "Authorization"
value = "Token {token}"
[ids]
style = "serial"
[errors]
type = ""
message = "error.text"
[responses]
time_fields = ["created_at"]
[tables]
tickets = { columns = ["id", "status"] }
notes = { columns = ["id", "ticket_id", "text"] }
[entities]
ticket = ["t1"]
note = []
[values]
text = ["hi", ""]
count = [1, 2]
[[operations]]
name = "add_note"
path = "/tickets/{ticket}/notes"
body = { text = "{text}", n = "{count}" }
creates = { entity = "note", symbol = "n", path = "id" }
[[operations]]
name = "close"
path = "/tickets/{ticket}/close"
"""


class Desk(Replica):
    app_name = "desk"

    def routes(self):
        return [("POST", "/tickets/{id}/notes", self.add_note), ("POST", "/tickets/{id}/close", self.close)]

    def on_reset(self, templates):
        pass

    def error_body(self, e):
        return {"error": {"text": e.message}}

    def add_note(self, ticket_id, body):
        note = {"id": self._new_id("notes"), "ticket_id": int(ticket_id), "text": body["text"]}
        self._insert("notes", note)
        self.hidden["notes_added"] = self.hidden.get("notes_added", 0) + 1
        if not body["text"]:
            raise Rejected(422, "blank", "Text can't be blank")  # after changing state: must be undone
        return Reply(201, {**note, "created_at": 1_766_000_000})

    def close(self, ticket_id, body):
        self._get("tickets", id=int(ticket_id))["status"] = "closed"
        raise Rejected(500, "mail", "Mail failed", keep=True)  # fails, but the change stays


NOTE = Action(method="POST", path="/tickets/{t1}/notes", body={"text": "hi"}, bind={"n1": "id"}, label="add_note")
BLANK = Action(method="POST", path="/tickets/{t1}/notes", body={"text": ""}, label="add_note")
CLOSE = Action(method="POST", path="/tickets/{t1}/close", label="close")


@pytest.fixture
def desk(tmp_path, monkeypatch):
    seeds = tmp_path / "desk" / "seeds"
    seeds.mkdir(parents=True)
    (tmp_path / "desk" / "app.toml").write_text(DESK)
    (seeds / "s1.json").write_text(json.dumps({"template": "t", "bindings": {"t1": "7"}}))
    (seeds / "s1.state.json").write_text(json.dumps({"tickets": [{"id": 7, "status": "open"}],
                                                    "notes": [{"id": i, "ticket_id": 7, "text": "x"} for i in (9, 10)]}))
    monkeypatch.setenv("DUPE_APPS_DIR", str(tmp_path))
    return load_app("desk")


# -- app files -------------------------------------------------------------------

def test_every_known_medusa_action_can_be_made_from_the_app_file():
    """Golden sequences, reference solutions and traps: the operations in app.toml must be able to express them all."""
    app = load_app("medusa")
    tasks = [*TASKS.values(), *generated_tasks().values()]
    actions = [a for seq in GOLDEN.values() for a in seq] + [a for t in tasks for s in (t.solution, *t.traps) for a in s]
    for a in actions:
        op = app.operations[a.label]
        assert (a.method, SYMBOL.sub("{}", a.path)) == (op.method, SYMBOL.sub("{}", op.path))
        assert _shape(a.body) == _shape(op.body), a


def _shape(v):
    if isinstance(v, dict):
        return {k: _shape(x) for k, x in v.items()}
    return [_shape(x) for x in v] if isinstance(v, list) else None


def test_an_operation_fills_symbols_and_keeps_numbers(desk):
    a = desk.operations["add_note"].action({"ticket": "t1", "text": "t1", "count": 2}, "n1")
    assert (a.path, a.body, a.bind) == ("/tickets/{t1}/notes", {"text": "t1", "n": 2}, {"n1": "id"})  # a text is not a symbol


@pytest.mark.parametrize("old, new, message", [
    ('version = "1"', "", "missing 'version'"),
    ("{ticket}/close", "{nobody}/close", "neither in"),
    ('columns = ["id", "status"]', 'columns = ["status"]', "key column 'id'"),
    ('name = "close"', 'name = "add_note"', "listed twice"),
    ('entity = "note"', 'entity = "nope"', "unknown entity"),
])
def test_a_wrong_app_file_says_what_is_wrong(old, new, message):
    with pytest.raises(AppFileError, match=message):
        parse_app(DESK.replace(old, new), Path("x"))


# -- the general driver ------------------------------------------------------------

def test_the_driver_logs_in_calls_and_reads_errors_as_the_app_file_says(desk, monkeypatch):
    monkeypatch.setenv("DUPE_DESK_URL", "http://other.test")
    seen = []

    def server(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, str(req.url), req.headers.get("api_access_token") or req.headers.get("authorization")))
        if req.url.path == "/login":
            return httpx.Response(200, json={"data": {"key": "k1"}})
        if req.url.path.endswith("/close"):
            return httpx.Response(422, json={"error": {"text": "no"}})
        return httpx.Response(201, json={"id": 11})

    d = HttpAppDriver(desk)
    d.http = httpx.Client(base_url=d.http.base_url, transport=httpx.MockTransport(server))
    d.bindings = {"t1": "7"}
    assert d.call(NOTE).status == 201 and d.bindings["n1"] == "11"
    r = d.call(CLOSE.model_copy(update={"actor": "agent"}))
    assert (r.status, r.error_type, desk.error_of(r.body)) == (422, None, (None, "no"))
    assert seen == [("POST", "http://other.test/tickets/7/notes", "secret"), ("POST", "http://other.test/login", None),
                    ("POST", "http://other.test/tickets/7/close", "Token k1")]


# -- the base class of every dupe ----------------------------------------------------

def test_a_failed_request_is_undone_unless_the_app_keeps_it(desk):
    r = Desk()
    r.reset("s1")
    before = r.observe()
    assert r.call(BLANK).status == 422
    assert r.observe() == before and r.hidden == {}
    assert r.call(CLOSE).status == 500
    assert r.state["tickets"][0]["status"] == "closed"


def test_numeric_ids_continue_after_the_seed_and_rows_stay_in_numeric_order(desk):
    r = Desk()
    r.reset("s1")
    r.call(NOTE)
    r.call(NOTE)
    assert [n["id"] for n in r.state["notes"]] == [9, 10, 11, 12]
    r.reset("s1")
    assert [n["id"] for n in r.state["notes"]] == [9, 10] and r.bindings == {"t1": "7"}


def _record(actions, change=None):
    """The dupe itself, dressed up as a recording of the real app; `change` edits it to plant a difference."""
    t = run_sequence(Desk(), system="real", app="desk", app_version="1", seed_id="s1", sequence_id="q", actions=actions)
    if change:
        change(t)
    return t


def test_comparison_works_for_another_app(desk):
    def later(t):
        t.steps[0].response.body["created_at"] += 5  # another time is fine

    same = _record([NOTE, BLANK, CLOSE], later)
    assert evaluate(Desk, [("q", app_fixture(same), [s.action for s in same.steps])]).agreeing == 1
    assert score(Desk(), [same]).examples == {}

    def other_text(t):
        t.steps[1].response.body["error"]["text"] = "Blank!"

    changed = _record([NOTE, BLANK, CLOSE], other_text)
    ev = evaluate(Desk, [("q", app_fixture(changed), [s.action for s in changed.steps])])
    assert list(ev.signatures) == ["add_note|error_message|None"]


def test_a_dupe_file_needs_exactly_one_replica_class(tmp_path):
    f = tmp_path / "shop.py"
    f.write_text("from dupe.replica.runtime import Replica\nclass Shop(Replica):\n    app_name = 'medusa'\n    def routes(self): return []\n")
    assert load_replica_class(f).__name__ == "Shop"
    f.write_text("x = 1\n")
    with pytest.raises(ImportError, match="found 0"):
        load_replica_class(f)


def test_routes_match_whole_segments_only():
    p = compile_route("/a/{id}/b.c")
    assert p.match("/a/1/b.c").groups() == ("1",)
    assert not any(p.match(x) for x in ("/a/1/bxc", "/a/1/2/b.c", "/a/1/b.c/d", "/a/1?x=2/b.c"))


# -- keeping the layers apart ----------------------------------------------------------

SHARED = ["app.py", "symbols.py", "plain.py", "contracts.py", "adapters/http_app.py", "replica/runtime.py", "replica/ids.py", "replica/ulid.py",
          "probe/driver.py", "conform/bodies.py", "conform/compare.py", "conform/diff.py", "conform/shrink.py",
          "traces/fixture.py", "traces/record.py"]


@pytest.mark.parametrize("name", SHARED)
def test_shared_code_does_not_import_or_name_the_app(name):
    code = "\n".join(line.split("#")[0] for line in (SRC / name).read_text().splitlines()).lower()
    for word in ("from dupe.adapters.medusa", "medusareplica", '"medusa"', "order_item", "payment"):
        assert word not in code, f"{name} contains {word}"


def test_plain_copies_share_nothing_that_can_change():
    from dupe.plain import copy_plain

    a = {"x": [1, {"y": [None, True, "s"]}], "t": ([1], 2)}
    b = copy_plain(a)
    assert b == a
    b["x"][1]["y"].append(1)
    b["t"][0].append(3)
    assert a == {"x": [1, {"y": [None, True, "s"]}], "t": ([1], 2)}


def test_a_request_can_name_two_entities_of_one_kind(desk):
    from dupe.explore.smart import Space

    app = parse_app(DESK.replace('ticket = ["t1"]', 'ticket = ["t1", "t2"]') + '[[operations]]\nname = "merge"\npath = "/tickets/{ticket}/merge"\nbody = { into = "{ticket_2}" }\n', Path("x"))
    a = app.operations["merge"].action({"ticket": "t1", "ticket_2": "t2"})
    assert (a.path, a.body) == ("/tickets/{t1}/merge", {"into": "{t2}"})
    tries = [t for t in Space(app, {}).tries([], {"t1": "7", "t2": "8"}) if t.op == "merge" and not t.odd]
    assert {tuple(v for _, v in t.choice) for t in tries} >= {("t1", "t1"), ("t1", "t2")}


def test_numeric_ids_are_sent_as_numbers_when_the_app_wants_that():
    from dupe.app import made_up
    from dupe.symbols import substitute

    assert substitute({"ids": ["{a}"], "text": "no {a}"}, {"a": "7"}, numbers=True) == {"ids": [7], "text": "no 7"}
    assert substitute("{a}", {"a": "7"}) == "7"
    app = parse_app(DESK.replace('style = "serial"', 'style = "serial"\nnumbers_in_body = true') + '[[operations]]\nname = "merge"\npath = "/tickets/{ticket}"\nbody = { into = "{ticket}" }\n', Path("x"))
    a = app.operations["merge"].action({"ticket": made_up("7")})
    assert (a.path, a.body) == ("/tickets/900007", {"into": 900007})


def test_only_times_the_app_makes_itself_are_ignored():
    from dupe.conform.bodies import IdMap, differences

    now, later, chosen, never = "2026-12-19T10:00:00Z", "2026-12-19T10:05:00.123Z", "2031-05-01T10:00:00Z", "0001-01-01T00:00:00Z"
    assert differences(now, later, IdMap()) == []
    assert differences(f"row (3, {now})", f"row (3, {later})", IdMap()) == []
    assert differences(chosen, "2032-05-01T10:00:00Z", IdMap()) and differences(never, now, IdMap())


def test_the_clock_ignores_planned_dates_and_numbers_go_on_after_deleted_rows(desk):
    from dupe.replica.ids import make_ids

    ids = make_ids("serial", '{"at": "2026-12-19T10:00:00Z", "send_at": "2032-03-01T09:00:00Z", "never": "0001-01-01T00:00:00Z"}', 0)
    assert ids.now().startswith("2026-12-19T1")
    (desk.seeds_dir / "s1.facts.json").write_text(json.dumps({"last_numbers": {"notes": 14}}))
    r = Desk()
    r.reset("s1")
    assert r._new_id("notes") == 15  # 11 to 14 were given out once and are gone
    r.state["tickets"].clear()
    assert r._new_id("tickets") == 8


def test_a_wrong_time_is_shown_as_it_is():
    from dupe.conform.bodies import IdMap, differences

    assert differences("2026-12-19T10:00:00Z", "2032-03-01T09:00:00Z", IdMap()) == [("", "2026-12-19T10:00:00Z", "2032-03-01T09:00:00Z")]


def test_a_fact_can_be_asked_for_every_row():
    from types import SimpleNamespace

    from dupe.adapters.http_app import ask_fact

    answers = {"/p/1/users": (200, [{"id": 5}]), "/p/2/users": (403, {"message": "no"}), "/me": (200, {"user": {"id": 9}})}
    driver = SimpleNamespace(call=lambda a: SimpleNamespace(status=answers[a.path][0], body=answers[a.path][1]))
    assert ask_fact(driver, {"path": "/p/{id}/users", "each": "projects"}, {"projects": [{"id": 1}, {"id": 2}]}) == {"1": [{"id": 5}]}
    assert ask_fact(driver, {"path": "/me", "value": "user.id"}, {}) == 9
