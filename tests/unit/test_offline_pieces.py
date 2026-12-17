import pytest

from dupe.adapters.medusa import SYMBOL, dig, substitute
from dupe.conform.diff import diff, touching
from dupe.explore.random_walk import generate
from dupe.probe.postgres import TableScope, normalize
from dupe.traces.canonical import canonicalize

ID_A = "ordli_01J9ZQ3K4M5N6P7Q8R9S0T1V2W"
ID_B = "ordli_01J9ZQ3K4M5N6P7Q8R9S0T1V2X"


def test_substitute_and_unbound():
    b = {"o1": "order_X", "li1": "ordli_Y"}
    assert substitute({"items": [{"id": "{li1}"}], "p": "/admin/orders/{o1}/x"}, b) == {
        "items": [{"id": "ordli_Y"}], "p": "/admin/orders/order_X/x"}
    with pytest.raises(KeyError):
        substitute("/admin/returns/{r1}/request", b)


def test_dig():
    assert dig({"return": {"id": "r"}, "items": [{"id": "i0"}]}, "return.id") == "r"
    assert dig({"items": [{"id": "i0"}]}, "items.0.id") == "i0"


def test_normalize_decimals():
    from decimal import Decimal
    assert normalize(Decimal("40")) == 40 and normalize(Decimal("10.50")) == "10.5"


def test_embedded_ids_in_messages_are_canonicalized():
    a = canonicalize(f"Cannot return more than fulfilled for item {ID_A}.")
    b = canonicalize(f"Cannot return more than fulfilled for item {ID_B}.")
    assert a == b == "Cannot return more than fulfilled for item <id:1>."


def test_diff_and_touching():
    scope = {"payment_collection": TableScope(("id", "captured_amount")),
             "order_item": TableScope(("order_id", "item_id", "qty"), key=("order_id", "item_id"))}
    before = {"payment_collection": [{"id": "pc1", "captured_amount": 0}, {"id": "pc2", "captured_amount": 0}],
              "order_item": [{"order_id": "o1", "item_id": "li1", "qty": 3}]}
    after = {"payment_collection": [{"id": "pc1", "captured_amount": 40}, {"id": "pc2", "captured_amount": 0}],
             "order_item": [{"order_id": "o1", "item_id": "li1", "qty": 3}]}
    changes = diff(before, after, scope)
    assert [(c.table, c.key, c.fields) for c in changes] == [("payment_collection", ("pc1",), {"captured_amount": (0, 40)})]
    assert touching(changes, {"pc2"}) == [] and touching(changes, {"pc1"}) == changes


def test_random_walk_is_deterministic_and_well_formed():
    a, b = generate(7, 30), generate(7, 30)
    assert [x.model_dump() for x in a] == [x.model_dump() for x in b]
    assert generate(8, 30) != a
    bound: set[str] = {"o1", "li1", "p1", "pc1", "o2", "li2", "p2", "pc2", "loc1"}
    for act in a:
        used = set(SYMBOL.findall(act.path + str(act.body)))
        assert used <= bound, f"{act.label} uses a symbol never created: {used - bound}"
        bound |= set(act.bind)
