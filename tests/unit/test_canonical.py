from dupe.traces.canonical import canonicalize

ORDER_A = "order_01J9ZQ3K4M5N6P7Q8R9S0T1V2W"
ORDER_B = "order_01J9ZQ3K4M5N6P7Q8R9S0T1V2X"
PAY_A = "pay_01J9ZQ3K4M5N6P7Q8R9S0T1V2Y"


def test_same_behaviour_different_ids_is_equal():
    real = {"id": ORDER_A, "payment": {"id": PAY_A, "order_id": ORDER_A}, "status": "pending"}
    replica = {"id": ORDER_B, "payment": {"id": "pay_01J9ZQ3K4M5N6P7Q8R9S0T1V2Z", "order_id": ORDER_B}, "status": "pending"}
    assert canonicalize(real) == canonicalize(replica)


def test_identity_relationship_is_preserved():
    # payment points at a *different* order than the top-level one: must not match the case above
    broken = {"id": ORDER_A, "payment": {"id": PAY_A, "order_id": ORDER_B}, "status": "pending"}
    correct = {"id": ORDER_A, "payment": {"id": PAY_A, "order_id": ORDER_A}, "status": "pending"}
    assert canonicalize(broken) != canonicalize(correct)


def test_timestamps_and_key_order_ignored():
    a = {"created_at": "2026-12-16T10:00:00.123Z", "status": "paid"}
    b = {"status": "paid", "created_at": "2026-12-16T11:30:00Z"}
    assert canonicalize(a) == canonicalize(b)


def test_real_values_still_compared():
    assert canonicalize({"refunded": 1200}) != canonicalize({"refunded": 3600})


def _ulid(n: int) -> str:
    return f"01M9{n:022d}"


def _seed(ids: dict[str, str], shuffle: bool):
    """Two orders, their line items and stock records; `ids` maps roles to concrete IDs."""
    orders = [{"id": ids["o1"], "email": "buyer1@example.com", "status": "pending"},
              {"id": ids["o2"], "email": "buyer2@example.com", "status": "pending"}]
    items = [{"order_id": ids["o1"], "item_id": ids["li1"], "quantity": 3},
             {"order_id": ids["o2"], "item_id": ids["li2"], "quantity": 2}]
    res = [{"id": ids["res1"], "line_item_id": ids["li1"], "inventory_item_id": ids["inv1"], "quantity": 3},
           {"id": ids["res2"], "line_item_id": ids["li2"], "inventory_item_id": ids["inv2"], "quantity": 2}]
    levels = [{"inventory_item_id": ids[k], "stocked_quantity": 1000000} for k in ("inv1", "inv2", "inv3", "inv4")]
    if shuffle:
        orders, items, res, levels = orders[::-1], items[::-1], res[::-1], levels[::-1]
    return {"order": orders, "order_item": items, "reservation_item": res, "inventory_level": levels}


ROLES = ["o1", "o2", "li1", "li2", "res1", "res2", "inv1", "inv2", "inv3", "inv4"]


def test_role_labels_survive_new_ids_and_new_creation_order():
    from dupe.traces.canonical import role_labels

    boot_a = {r: f"x_{_ulid(i)}" for i, r in enumerate(ROLES)}
    boot_b = {r: f"x_{_ulid(100 - i)}" for i, r in enumerate(ROLES)}  # different IDs, reversed sort order
    la, lb = role_labels(_seed(boot_a, False)), role_labels(_seed(boot_b, True))
    for role in ["o1", "o2", "li1", "li2", "res1", "res2", "inv1", "inv2"]:
        assert la[boot_a[role]] == lb[boot_b[role]], role
    assert len({la[boot_a[r]] for r in ROLES}) == len(ROLES)  # every ID gets a distinct name
    # interchangeable untouched stock rows may tie; they still get distinct names
    assert {la[boot_a["inv3"]], la[boot_a["inv4"]]} == {lb[boot_b["inv3"]], lb[boot_b["inv4"]]}
