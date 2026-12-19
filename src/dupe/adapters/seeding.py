"""Build the starting states ("stores") of any app from a plan file, through the app's own API.

    apps/<app>/seeds/<seed>.plan.toml
        description = "..."
        [[steps]]                      requests sent in order to a fresh copy of the base state
        method = "POST"
        path = "/api/lists"
        body = { name = "News" }
        bind = { l1 = "data.id" }      names for what was created, used by later steps and by recordings
        [[groups]]                     entities that belong together
        list = "l1"
        [values]                       optional: other values than in app.toml for this seed

The base state is the app right after installation (`dupe app-base`).
"""

from __future__ import annotations

import json
import tomllib
from typing import Any

from dupe.adapters.http_app import HttpAppDriver
from dupe.contracts import Action


def base_name(app: str) -> str:
    return f"dupe_base_{app}"


def save_base(d: HttpAppDriver, force: bool = False) -> str:
    name = base_name(d.app.name)
    if d.db.has_snapshot(name) and not force:
        raise FileExistsError(f"{name} exists already")
    d.db.snapshot(name)
    d.wait_ready()
    return name


def build_seed(d: HttpAppDriver, seed_id: str) -> dict[str, Any]:
    app = d.app
    plan = tomllib.loads((app.seeds_dir / f"{seed_id}.plan.toml").read_text(encoding="utf-8"))
    base = base_name(app.name)
    if not d.db.has_snapshot(base):
        raise LookupError(f"run `dupe app-base {app.name}` on a freshly installed app first")
    d.db.restore(base)
    d.wait_ready()
    d.bindings = {k: str(v) for k, v in plan.get("bindings", {}).items()}
    for i, s in enumerate(plan["steps"], 1):
        a = Action(method=s["method"], path=s["path"], body=s.get("body"), bind=s.get("bind", {}), actor=s.get("actor", "admin"),
                   label="seed")
        r = d.call(a)
        missing = [k for k in a.bind if k not in d.bindings]
        if not 200 <= r.status < 300 or missing:
            raise RuntimeError(f"step {i} ({a.method} {a.path}) failed: {r.status} {str(r.body)[:300]}" + (f", no {missing}" if missing else ""))
    d.settle(5.0)
    template = f"dupe_seed_{app.name}_{seed_id}"
    d.db.snapshot(template)
    d.wait_ready()
    seed = {"seed_id": seed_id, "template": template, "app": app.name, "app_version": app.version,
            "description": plan.get("description", ""), "bindings": d.bindings, "groups": plan["groups"],
            **({"values": plan["values"]} if "values" in plan else {})}
    (app.seeds_dir / f"{seed_id}.json").write_text(json.dumps(seed, indent=2) + "\n")
    return seed
