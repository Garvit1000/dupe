import json
from pathlib import Path

from dupe.envs.gym_env import DupeEnv

V4 = Path(__file__).resolve().parents[2] / "src" / "dupe" / "replica" / "medusa_replica_v4.py"
TASK = "gen_early_refund_o1_r2_damaged"  # order o1: 3 units of li1 at 10 each

CAP = {"method": "POST", "path": "/admin/payments/{p1}/capture", "body": {}}
SHIP = {"method": "POST", "path": "/admin/orders/{o1}/fulfillments", "body": {"items": [{"id": "{li1}", "quantity": 3}]}}
RET = {"method": "POST", "path": "/admin/returns", "body": {"order_id": "{o1}", "location_id": "{loc1}"},
       "bind": {"r1": "return.id"}}
REQ = {"method": "POST", "path": "/admin/returns/{r1}/request-items", "body": {"items": [{"id": "{li1}", "quantity": 2}]}}
CONF = {"method": "POST", "path": "/admin/returns/{r1}/request", "body": {}}
RECV = {"method": "POST", "path": "/admin/returns/{r1}/receive", "body": {}}


def refund(amount):
    return {"method": "POST", "path": "/admin/payments/{p1}/refund", "body": {"amount": amount}}


def last_status(actions):
    env = DupeEnv(TASK, backend="replica", replica=V4, max_steps=100)
    env.reset()
    for a in actions:
        obs = json.loads(env.step(json.dumps(a))[0])
    return obs["last_response"]["status"]


# Each case below was probed on real Medusa 2.24.1 (experiments/probe_refund2.py).
def test_refund_during_receive_is_allowed_up_to_the_confirmed_return_value():
    assert last_status([CAP, SHIP, RET, REQ, CONF, RECV, refund(20)]) == 200
    assert last_status([CAP, SHIP, RET, REQ, CONF, refund(10), RECV, refund(10)]) == 200


def test_refund_during_receive_beyond_the_return_value_conflicts():
    assert last_status([CAP, SHIP, RET, REQ, CONF, RECV, refund(21)]) == 400
    assert last_status([CAP, SHIP, RET, REQ, CONF, refund(10), RECV, refund(11)]) == 400


def test_refund_during_an_unconfirmed_return_request_conflicts():
    assert last_status([CAP, SHIP, RET, REQ, refund(1)]) == 400


def test_refund_with_no_active_change_may_exceed_the_return_value():
    assert last_status([CAP, SHIP, RET, REQ, CONF, refund(25)]) == 200
