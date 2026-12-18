"""The dupe's full responses against bodies recorded on real Medusa 2.24.1 (tests/golden/medusa_bodies)."""
import gzip
import json
from pathlib import Path

import pytest

from dupe.conform.bodies import IdMap, differences, score
from dupe.contracts import Action, Trace
from dupe.envs.gym_env import DupeEnv
from dupe.replica.medusa_replica_v4 import MedusaReplica

FILE = Path(__file__).resolve().parents[1] / "golden" / "medusa_bodies" / "real.jsonl.gz"
TRACES = [Trace.model_validate_json(line) for line in gzip.decompress(FILE.read_bytes()).decode().splitlines()]


@pytest.mark.parametrize("trace", TRACES, ids=lambda t: t.sequence_id)
def test_every_response_matches_the_real_one(trace):
    s = score(MedusaReplica(), [trace])
    assert s.examples == {}
    assert sum(s.matching.values()) == len(trace.steps)


def test_comparison_notices_differences():
    a, b = "order_" + "0" * 25 + "1", "order_" + "0" * 25 + "2"
    assert differences({"x": 1}, {"x": 2}, IdMap()) == [("x", 1, 2)]
    assert differences({"x": 1}, {}, IdMap()) == [("x", 1, "<missing>")]
    assert differences([1], [1, 2], IdMap())
    assert differences({"id": a}, {"id": b}, IdMap()) == []  # different IDs may stand for the same thing
    assert differences([a, a], [a, b], IdMap())  # but not one ID for two things
    assert differences({"at": "2026-12-18T10:00:00.000Z"}, {"at": None}, IdMap())
    assert differences({"x": 0}, {"x": False}, IdMap())


def test_reads_change_nothing_and_unmodelled_queries_say_so():
    r = MedusaReplica()
    r.reset("s1")
    before = r.observe()
    for path in ("/admin/orders", "/admin/orders/{o1}", "/admin/orders/{o1}/preview", "/admin/payments/{p1}", "/admin/returns"):
        assert r.call(Action(method="GET", path=path)).status == 200
    assert r.observe() == before
    assert r.call(Action(method="GET", path="/admin/orders/{o1}", params={"fields": "id"})).status == 501
    assert r.call(Action(method="GET", path="/admin/orders/{o1}?fields=id")).status == 501


def test_changing_a_response_does_not_change_the_dupe():
    r = MedusaReplica()
    r.reset("s1")
    get = Action(method="GET", path="/admin/orders/{o1}")
    first = r.call(get).body
    text = json.dumps(first)
    first["order"]["items"][0]["title"] = "changed"
    first["order"]["payment_collections"][0]["payments"].clear()
    assert json.dumps(r.call(get).body) == text


def test_episodes_are_fully_reproducible():
    def play():
        env = DupeEnv("refund_damaged_item")
        env.reset(seed=5)
        return [env.step(json.dumps(a))[0] for a in (
            {"method": "POST", "path": "/admin/payments/{p1}/capture", "body": {}},
            {"method": "GET", "path": "/admin/orders/{o1}"})]
    assert play() == play()


def test_a_cancel_rejected_for_an_open_return_still_refunds():
    """Real Medusa 2.24.1 behaviour, recorded in rejected_cancel_captured."""
    r = MedusaReplica()
    r.reset("s1")
    r.call(Action(method="POST", path="/admin/payments/{p1}/capture", body={}))
    r.call(Action(method="POST", path="/admin/returns", body={"order_id": "{o1}", "location_id": "{loc1}"}))
    assert r.call(Action(method="POST", path="/admin/orders/{o1}/cancel", body={})).status == 400
    assert [x["amount"] for x in r.observe().entities["refund"]] == [40]
    assert r.observe().entities["order"][0]["status"] == "pending"
