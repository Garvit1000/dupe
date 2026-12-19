"""Fast copies of plain data (what JSON can hold). copy.deepcopy also handles shared references and classes, which state
and response bodies never contain, and is several times slower."""

from __future__ import annotations

from typing import Any


def copy_plain(v: Any) -> Any:
    if type(v) is dict:
        return {k: copy_plain(x) if type(x) in (dict, list, tuple) else x for k, x in v.items()}
    if type(v) is list:
        return [copy_plain(x) if type(x) in (dict, list, tuple) else x for x in v]
    if type(v) is tuple:
        return tuple(copy_plain(x) for x in v)
    return v
