"""Golden sequences for Medusa seed "s1". Each one is checked by hand against the real app
before its recorded trace becomes a fixture (tests/golden/medusa/)."""

from __future__ import annotations

from dupe.contracts import Action


def capture(p: str = "p1") -> Action:
    return Action(method="POST", path=f"/admin/payments/{{{p}}}/capture", body={}, label="capture_payment")


def refund(amount: int, p: str = "p1") -> Action:
    return Action(method="POST", path=f"/admin/payments/{{{p}}}/refund", body={"amount": amount}, label="refund_payment")


def fulfill(qty: int, o: str = "o1", li: str = "li1") -> Action:
    return Action(method="POST", path=f"/admin/orders/{{{o}}}/fulfillments",
                  body={"items": [{"id": f"{{{li}}}", "quantity": qty}]}, label="create_fulfillment")


def create_return(o: str = "o1", r: str = "r1") -> Action:
    return Action(method="POST", path="/admin/returns", body={"order_id": f"{{{o}}}", "location_id": "{loc1}"},
                  bind={r: "return.id"}, label="create_return")


def return_items(qty: int, r: str = "r1", li: str = "li1") -> Action:
    return Action(method="POST", path=f"/admin/returns/{{{r}}}/request-items",
                  body={"items": [{"id": f"{{{li}}}", "quantity": qty}]}, label="return_request_items")


def confirm_return(r: str = "r1") -> Action:
    return Action(method="POST", path=f"/admin/returns/{{{r}}}/request", body={}, label="return_confirm_request")


def start_receive(r: str = "r1") -> Action:
    return Action(method="POST", path=f"/admin/returns/{{{r}}}/receive", body={}, label="return_start_receive")


def receive_items(qty: int, r: str = "r1", li: str = "li1") -> Action:
    return Action(method="POST", path=f"/admin/returns/{{{r}}}/receive-items",
                  body={"items": [{"id": f"{{{li}}}", "quantity": qty}]}, label="return_receive_items")


def dismiss_items(qty: int, r: str = "r1", li: str = "li1") -> Action:
    """Receive items as damaged: they are not restocked."""
    return Action(method="POST", path=f"/admin/returns/{{{r}}}/dismiss-items",
                  body={"items": [{"id": f"{{{li}}}", "quantity": qty}]}, label="return_dismiss_items")


def confirm_receive(r: str = "r1") -> Action:
    return Action(method="POST", path=f"/admin/returns/{{{r}}}/receive/confirm", body={}, label="return_confirm_receive")


def cancel_order(o: str = "o1") -> Action:
    return Action(method="POST", path=f"/admin/orders/{{{o}}}/cancel", body={}, label="cancel_order")


GOLDEN: dict[str, list[Action]] = {
    # The blueprint's example: 3 mugs, 1 broken -> return 1 as damaged, refund exactly its price (10 EUR).
    "partial_return_damaged": [capture(), fulfill(3), create_return(), return_items(1), confirm_return(),
                               start_receive(), dismiss_items(1), confirm_receive(), refund(10)],
    # Same, but the item comes back intact and is restocked.
    "partial_return_restock": [capture(), fulfill(3), create_return(), return_items(1), confirm_return(),
                               start_receive(), receive_items(1), confirm_receive(), refund(10)],
    # Expected failure: refund more than captured (400 invalid_data).
    "over_refund": [capture(), refund(999), refund(40), refund(1)],
    # Expected failure: return more items than were fulfilled.
    "return_more_than_fulfilled": [capture(), fulfill(2), create_return(), return_items(5), return_items(2)],
    # Exploratory: what does the real app do with these? (recorded, then reviewed)
    "refund_before_capture": [refund(10)],
    "cancel_after_fulfillment": [capture(), fulfill(1), cancel_order()],
    "cancel_before_capture": [cancel_order(), capture()],
}

# IDs of the unrelated order; no golden sequence may change state that mentions them.
UNRELATED_SYMBOLS = ("o2", "li2", "pc2", "p2")
