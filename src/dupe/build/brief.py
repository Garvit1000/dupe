"""Say a long answer in few words: what is different from an answer the reader already has.

Answers of real apps repeat themselves: an order looks the same after every request except for a handful of values. Each part
of an answer is compared with the first answers of the untouched store (and with the other parts already shown), and only the
differences are written down. This keeps what a writer has to read, and pay for, small.
"""

from __future__ import annotations

import json
from typing import Any

Base = tuple[str, dict[str, Any]]  # (how to call it, its values by path)


def flat(v: Any, path: str = "") -> dict[str, Any]:
    if isinstance(v, dict) and v:
        return {k: x for key, sub in v.items() for k, x in flat(sub, f"{path}.{key}" if path else key).items()}
    if isinstance(v, list) and v:
        return {k: x for i, sub in enumerate(v) for k, x in flat(sub, f"{path}[{i}]").items()}
    return {path: v}


def without_twins(v: Any, twins: set[str]) -> Any:
    """Leave out fields that only repeat a neighbour in another form, such as raw_total = {"value": "40", ...} beside
    total = 40. Their names are collected in `twins`."""
    if isinstance(v, list):
        return [without_twins(x, twins) for x in v]
    if not isinstance(v, dict):
        return v
    out = {}
    for k, x in v.items():
        other = k.split("_", 1)[1] if "_" in k else ""
        if other in v and isinstance(x, (dict, type(None))):
            same = (x is None and v[other] is None) or (isinstance(x, dict) and str(x.get("value")) == str(v[other]) and len(x) <= 2)
            if same:
                twins.add(k.split("_", 1)[0] + "_")
                continue
        out[k] = without_twins(x, twins)
    return out


def objects(v: Any, name: str) -> list[tuple[str, dict[str, Any]]]:
    """The objects inside an answer that can serve as a base: {"order": {...}} gives ("order of <name>", {...})."""
    return [(f"{k!r} in {name}", x) for k, x in v.items() if isinstance(x, dict)] if isinstance(v, dict) else []


def describe(value: Any, bases: list[Base], twins: set[str]) -> list[str]:
    """Lines for one part of an answer, as the shortest list of differences or in full."""
    mine = flat(without_twins(value, twins))
    best: tuple[int, str, list[str]] | None = None
    for name, base in bases:
        if "id" in mine and base.get("id") != mine["id"]:
            continue
        lines = [f"~ {p}: {json.dumps(base[p])} -> {json.dumps(x)}" if p in base else f"+ {p}: {json.dumps(x)}"
                 for p, x in mine.items() if p not in base or base[p] != x]
        gone = [p for p in base if p not in mine]
        if gone:
            lines.append("- missing here: " + ", ".join(_tops(gone, mine)))
        if best is None or len(lines) < best[0]:
            best = len(lines), name, lines
    if best and best[0] < 0.6 * len(mine):
        return [f"same as {best[1]}, except:" if best[2] else f"same as {best[1]}", *best[2]]
    return ["in full:", *(f"  {p}: {json.dumps(x)}" for p, x in mine.items())]


def _tops(paths: list[str], present: dict[str, Any]) -> list[str]:
    """"variant.id, variant.title, ..." -> "variant.*" when nothing of `variant` is left."""
    out: list[str] = []
    for p in paths:
        short = p
        parts = p.replace("[", ".[").split(".")
        for i in range(1, len(parts)):
            head = ".".join(parts[:i]).replace(".[", "[")
            if not any(q == head or q.startswith((head + ".", head + "[")) for q in present):
                short = head + ".*"
                break
        if short not in out:
            out.append(short)
    return out


class Briefer:
    def __init__(self, reads: dict[str, Any]) -> None:
        self.twins: set[str] = set()
        self.seed: list[Base] = []
        for path, body in reads.items():
            for name, x in objects(body, f"the first GET {path}"):
                self.seed.append((name, flat(without_twins(x, self.twins))))

    def answer(self, body: Any, name: str) -> str:
        """`name` is the file this answer is in; its parts become bases for later answers of the same store."""
        if not isinstance(body, dict):
            return json.dumps(body)
        out = []
        for key, part in body.items():
            lines = describe(part, self.seed, self.twins) if isinstance(part, (dict, list)) else [json.dumps(part)]
            out.append(f"{key}: " + "\n  ".join(lines))
        for label, x in objects(body, f"answers/{name}"):
            if x.get("id") is not None and len(self.seed) < 400:
                self.seed.append((label, flat(without_twins(x, self.twins))))
        return "\n".join(out)
