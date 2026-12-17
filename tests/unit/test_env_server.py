import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from dupe.adapters import medusa_golden as g
from dupe.envs.server import EpisodeStore, make_handler


@pytest.fixture()
def base_url(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(EpisodeStore(tmp_path)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", tmp_path
    server.shutdown()


def post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def action(a):
    return {"method": a.method, "path": a.path, "body": a.body, "bind": a.bind}


@pytest.mark.parametrize("backend,expected", [("dupe", 1.0), ("handwritten", 1.0)])
def test_full_episode_over_http(base_url, backend, expected):
    url, logdir = base_url
    code, ep = post(f"{url}/episodes", {"task": "cancel_unpaid_order", "backend": backend})
    assert code == 200 and "cancel" in ep["observation"]["task"].lower()
    eid = ep["episode"]
    code, out = post(f"{url}/episodes/{eid}/step", {"action": action(g.cancel_order("o2"))})
    assert code == 200 and out["observation"]["last_response"]["status"] == 200
    code, out = post(f"{url}/episodes/{eid}/step", {"action": {"done": True}})
    assert out["terminated"] and out["reward"] == expected
    logged = [json.loads(l) for l in (logdir / "trajectories.jsonl").read_text().splitlines()]
    assert logged[-1]["backend"] == backend and len(logged[-1]["actions"]) == 2


def test_errors_are_clear(base_url):
    url, _ = base_url
    assert post(f"{url}/episodes", {"task": "nope"})[0] == 400
    assert post(f"{url}/episodes", {"task": "cancel_unpaid_order", "backend": "staging"})[0] == 400
    assert post(f"{url}/episodes/missing/step", {"action": {"done": True}})[0] == 400
    with urllib.request.urlopen(f"{url}/tasks") as r:
        assert "refund_damaged_item" in json.loads(r.read())
