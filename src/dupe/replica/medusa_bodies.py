"""Full Medusa response bodies for a replica, built from its state.

Everything that never changes during an episode (product, addresses, prices, customer) comes from templates recorded
once on the seeded real app (`dupe medusa-seed-bodies`). Everything that does change is computed here from the replica's
state plus a little history the state tables do not hold: transactions, credit lines, order changes and timestamps.

Medusa returns the same order in three shapes, all reproduced here:
  admin    GET order, fulfil, cancel          (variants, addresses, payment collections)
  core     start a return, start receiving    (IDs of addresses, all totals, the new order change)
  preview  return steps and GET .../preview    (pending return quantities already applied)
"""

from __future__ import annotations

import copy
from typing import Any

Row = dict[str, Any]
QUANTITIES = ("quantity", "fulfilled_quantity", "delivered_quantity", "shipped_quantity", "return_requested_quantity",
              "return_received_quantity", "return_dismissed_quantity", "written_off_quantity")
LIST_ORDER_KEYS = ("id", "display_id", "custom_display_id", "status", "version", "summary", "total", "metadata", "locale",
                   "created_at", "updated_at")


def raw(v: Any) -> dict[str, Any]:
    return {"value": str(v), "precision": 20}


def _put(obj: Row, **values: Any) -> None:
    """Set amounts together with the raw_ twin Medusa sends for each of them."""
    for k, v in values.items():
        obj[k] = v
        obj[f"raw_{k}"] = None if v is None else raw(v)


class MedusaBodies:
    def __init__(self, replica: Any, templates: dict[str, Any]) -> None:
        self.r, self.t = replica, templates
        self.orders: dict[str, Row] = {}
        self.captures: dict[str, Row] = {}
        self.refunds: dict[str, Row] = {}
        self.returns: dict[str, Row] = {}
        self.return_items: dict[str, str] = {}  # return item id -> updated_at
        self.collections: dict[str, Row] = {}  # payment collection id -> completed_at / updated_at
        self.payments: dict[str, str] = {}  # payment id -> updated_at
        self.fulfillments: dict[str, Row] = {}
        self._ordering = 0
        self.return_numbers = 0  # display_id sequence; a rejected return uses up a number too
        for oid, t in templates["orders"].items():
            item, ship = t["admin"]["items"][0]["detail"], t["admin"]["shipping_methods"][0]["detail"]
            self.orders[oid] = {"updated_at": t["admin"]["updated_at"], "item": (item["id"], item["created_at"]),
                                "ship": ship["id"], "summary_id": t["summary_id"], "transactions": [], "credit_lines": [],
                                "change": None, "actions": [],
                                "original_total": t["admin"]["summary"]["original_order_total"]}
        self.mark()

    # -- history, called by the replica's rules ------------------------------
    def mark(self) -> None:
        """Remember each order's value before a request: a new version reports it as its original total."""
        for oid, m in self.orders.items():
            m["total_before"] = self._value(oid)

    def _value(self, order_id: str) -> float:
        items = sum(i["unit_price"] * (i["quantity"] - i["return_received_quantity"] - i["return_dismissed_quantity"])
                    for i in self._priced(order_id))
        return items + self.t["orders"][order_id]["admin"]["shipping_total"] \
            - sum(c["amount"] for c in self.orders[order_id]["credit_lines"])

    def new_version(self, order: Row) -> None:
        m, at = self.orders[order["id"]], self.r._now()
        m["item"], m["ship"] = (self.r._new_id("orditem"), at), self.r._new_id("ordspmv")
        m["summary_id"], m["updated_at"] = self.r._new_id("ordsum"), at
        m["original_total"] = m["total_before"]
        for c in m["credit_lines"]:  # copied into the new version
            c.update(id=self.r._new_id("ordcl"), version=order["version"], created_at=at, updated_at=at)

    def transaction(self, order: Row, kind: str, ref_id: str, amount: float) -> None:
        at = self.r._now()
        row = {"id": self.r._new_id("ordtrx"), "version": order["version"], "currency_code": "eur", "reference": kind,
               "reference_id": ref_id, "order_id": order["id"], "return_id": None, "return": None, "exchange_id": None,
               "exchange": None, "claim_id": None, "claim": None, "raw_amount": raw(amount), "created_at": at,
               "updated_at": at, "deleted_at": None, "amount": amount}
        self.orders[order["id"]]["transactions"].append(row)

    def credit_line(self, order: Row, collection_id: str, amount: float) -> None:
        at = self.r._now()
        self.count_actions()
        self.orders[order["id"]]["credit_lines"].append(
            {"id": self.r._new_id("ordcl"), "version": order["version"], "reference": "payment_collection",
             "reference_id": collection_id, "raw_amount": raw(amount), "metadata": {"created_in_version": order["version"]}, "order_id": order["id"], "created_at": at, "updated_at": at,
             "deleted_at": None, "amount": amount})

    def begin_change(self, order: Row, return_id: str, change_type: str) -> None:
        self.orders[order["id"]].update(actions=[], change={
            "id": self.r._new_id("ordch"), "return_id": return_id, "claim_id": None, "exchange_id": None,
            "version": order["version"] + 1, "change_type": change_type, "description": None, "status": "pending",
            "internal_note": None, "requested_by": None, "requested_at": None, "carry_over_promotions": None,
            "no_notification": None, "order_id": order["id"]})

    def change_owner(self, order_id: str) -> str | None:
        change = self.orders[order_id]["change"]
        return change["return_id"] if change else None

    def end_change(self, order_id: str) -> None:
        self.orders[order_id].update(change=None, actions=[])

    def count_actions(self, n: int = 1) -> int:
        """Change actions are numbered by one database-wide sequence."""
        self._ordering += n
        return self._ordering

    def action(self, order_id: str, return_id: str, kind: str, item_id: str, quantity: int) -> None:
        m, at = self.orders[order_id], self.r._now()
        price = self._line(order_id, item_id)["unit_price"]
        m["actions"].append({
            "id": self.r._new_id("ordchact"), "order_id": order_id, "return_id": return_id, "claim_id": None,
            "exchange_id": None, "ordering": self.count_actions(), "version": m["change"]["version"], "reference": "return",
            "reference_id": return_id, "action": kind, "details": {"quantity": quantity, "reference_id": item_id},
            "internal_note": None, "applied": False, "order_change_id": m["change"]["id"],
            "raw_amount": raw(price * quantity), "created_at": at, "updated_at": at, "deleted_at": None,
            "amount": price * quantity})

    # -- amounts --------------------------------------------------------------
    def _line(self, order_id: str, item_id: str) -> Row:
        return next(i for i in self.t["orders"][order_id]["admin"]["items"] if i["id"] == item_id)

    def item_title(self, order_id: str, item_id: str) -> str:
        line = self._line(order_id, item_id)
        return f"{line['product_title']} ({line['variant_title']})"

    def _quantities(self, order_id: str, pending: bool) -> dict[str, Row]:
        out = {}
        for it in self.r._all("order_item", order_id=order_id):
            q = {k: it[k] for k in QUANTITIES}
            for a in self.orders[order_id]["actions"] if pending else ():
                if a["details"]["reference_id"] != it["item_id"]:
                    continue
                n = a["details"]["quantity"]
                if a["action"] == "RETURN_ITEM":
                    q["return_requested_quantity"] += n
                else:
                    q["return_requested_quantity"] -= n
                    if a["action"] == "RECEIVE_RETURN_ITEM":
                        q["return_received_quantity"] += n
                    else:
                        q["return_dismissed_quantity"] += n
                        q["written_off_quantity"] += n
            out[it["item_id"]] = q
        return out

    def _amounts(self, order_id: str, pending: bool) -> Row:
        t, m = self.t["orders"][order_id]["admin"], self.orders[order_id]
        items = {}
        for item_id, q in self._quantities(order_id, pending).items():
            p = self._line(order_id, item_id)["unit_price"]
            back = q["return_received_quantity"] + q["return_dismissed_quantity"]
            total, left = p * (q["quantity"] - back), q["quantity"] - back - q["return_requested_quantity"]
            items[item_id] = {
                "subtotal": total, "total": total, "original_subtotal": total, "original_total": total,
                "refundable_total": p * left, "refundable_total_per_unit": p if left else 0,
                "fulfilled_total": p * q["fulfilled_quantity"], "shipped_total": p * q["shipped_quantity"],
                "return_requested_total": p * q["return_requested_quantity"],
                "return_received_total": p * q["return_received_quantity"],
                "return_dismissed_total": p * q["return_dismissed_quantity"],
                "write_off_total": p * q["written_off_quantity"]}
        item_total = sum(i["total"] for i in items.values())
        credit = sum(c["amount"] for c in m["credit_lines"])
        gross = item_total + t["shipping_total"]
        order = {"total": gross - credit, "subtotal": gross, "original_total": gross, "original_subtotal": gross,
                 "item_total": item_total, "item_subtotal": item_total, "original_item_total": item_total,
                 "original_item_subtotal": item_total, "credit_line_total": credit, "credit_line_subtotal": credit}
        for k in ("fulfilled_total", "shipped_total", "return_requested_total", "return_received_total",
                  "return_dismissed_total", "write_off_total"):
            order[k] = sum(i[k] for i in items.values())
        paid = sum(x["amount"] for x in m["transactions"] if x["amount"] > 0)
        refunded = -sum(x["amount"] for x in m["transactions"] if x["amount"] < 0)
        version = self.r._order(order_id)["version"]
        new_credit = sum(c["amount"] for c in m["credit_lines"] if c["metadata"]["created_in_version"] == version)
        difference = order["total"] - (paid - refunded)
        original = m["original_total"]
        if pending and m["change"]:  # a live preview starts from the order as it is now, with no new credits
            original, new_credit = self._value(order_id), 0
        else:  # the stored summary already deducts confirmed return requests
            difference -= sum(r["unit_price"] * r["return_requested_quantity"] for r in self._priced(order_id))
        summary: Row = {}
        _put(summary, paid_total=paid, refunded_total=refunded, accounting_total=order["total"], credit_line_total=new_credit,
             transaction_total=paid - refunded, pending_difference=difference,
             current_order_total=order["total"], original_order_total=original)
        return {"items": items, "order": order, "summary": summary}

    def _priced(self, order_id: str) -> list[Row]:
        return [{**i, "unit_price": self._line(order_id, i["item_id"])["unit_price"]} for i in self.r._all("order_item", order_id=order_id)]

    def owed_to_customer(self, order_id: str) -> float:
        return max(0, -self.pending_difference(order_id))

    def pending_difference(self, order_id: str) -> float:
        return self._amounts(order_id, pending=False)["summary"]["pending_difference"]

    # -- order shapes -----------------------------------------------------------
    def _detail(self, order_id: str, item_id: str, quantities: Row | None = None) -> Row:
        row = self.r._get("order_item", order_id=order_id, item_id=item_id)
        d = copy.deepcopy(self._line(order_id, item_id)["detail"])
        d["id"], at = self.orders[order_id]["item"]
        d.update(version=self.r._order(order_id)["version"], created_at=at, updated_at=at)
        _put(d, unit_price=row["unit_price"], **(quantities or {k: row[k] for k in QUANTITIES}))
        return d

    def _overlay(self, o: Row, order_id: str, pending: bool) -> Row:
        row, m, amounts = self.r._order(order_id), self.orders[order_id], self._amounts(order_id, pending)
        quantities = self._quantities(order_id, pending)
        o["version"] = row["version"]
        for k in ("status", "canceled_at"):
            if k in o:
                o[k] = row[k]
        if "updated_at" in o:
            o["updated_at"] = m["updated_at"]
        for k, v in amounts["order"].items():
            if k in o:
                o[k] = v
                if f"raw_{k}" in o:
                    o[f"raw_{k}"] = raw(v)
        if "summary" in o:
            o["summary"] = amounts["summary"]
        for item in o["items"]:
            _put(item, **amounts["items"][item["id"]])
            item["detail"] = self._detail(order_id, item["id"], quantities[item["id"]])
        for sm in o["shipping_methods"]:
            sm["detail"].update(id=m["ship"], version=row["version"])
        o["credit_lines"] = [{**copy.deepcopy(c), "subtotal": c["amount"], "total": c["amount"],
                              "raw_subtotal": raw(c["amount"]), "raw_total": raw(c["amount"])} for c in m["credit_lines"]]
        return o

    def admin_order(self, order_id: str, full: bool = False) -> Row:
        """`full` is the GET response, which also has fulfillments and the two derived statuses."""
        o = self._overlay(copy.deepcopy(self.t["orders"][order_id]["admin"]), order_id, pending=False)
        o["payment_collections"] = [self._collection(order_id, pc) for pc in self.collections_of(order_id)]
        for k in ("fulfillments", "payment_status", "fulfillment_status"):
            o.pop(k, None)
        if full:
            o["fulfillments"] = [self._fulfillment(f) for f in self._fulfillments_of(order_id)]
            o["payment_status"] = self._payment_status(order_id)
            o["fulfillment_status"] = self._fulfillment_status(order_id)
        return o

    def listed_order(self, order_id: str) -> Row:
        o = self.admin_order(order_id, full=True)
        return {k: o[k] for k in (*LIST_ORDER_KEYS, "payment_status", "fulfillment_status")}

    def core_order(self, order_id: str) -> Row:
        o = self._overlay(copy.deepcopy(self.t["orders"][order_id]["core"]), order_id, pending=False)
        o["order_change"] = {**self.orders[order_id]["change"], "order": {"id": order_id}}
        return o

    def preview(self, order_id: str) -> Row:
        m = self.orders[order_id]
        o = self._overlay(copy.deepcopy(self.t["orders"][order_id]["preview"]), order_id, pending=True)
        o["transactions"] = copy.deepcopy(m["transactions"])
        if m["change"]:
            for item in o["items"]:
                acts = [copy.deepcopy(a) for a in m["actions"] if a["details"]["reference_id"] == item["id"]]
                if acts:
                    item["actions"] = acts
            o["order_change"] = {**m["change"], "order": self._changed_order(order_id)}
        return o

    def _changed_order(self, order_id: str) -> Row:
        """The unmodified order nested in an order change."""
        t, m, row = self.t["orders"][order_id], self.orders[order_id], self.r._order(order_id)
        totals = self._amounts(order_id, pending=False)["summary"]
        items = []
        for i in t["admin"]["items"]:
            keep = [k for k in i if k not in ("detail", "variant", "quantity", "raw_quantity", "line_item_metadata")
                    and not k.endswith("total") and not k.endswith("total_per_unit")]
            items.append({**self._detail(order_id, i["id"]), "item": {k: copy.deepcopy(i[k]) for k in keep}})
        ships = []
        for s in t["admin"]["shipping_methods"]:
            keep = [k for k in s if k not in ("detail", "order_id") and not k.endswith("total")]
            d = {**s["detail"], "id": m["ship"], "version": row["version"], "return": None, "exchange": None, "claim": None}
            ships.append({**d, "shipping_method": {k: copy.deepcopy(s[k]) for k in keep}})
        return {"id": order_id, "version": row["version"], "email": row["email"],
                "summary": [{"id": m["summary_id"], "totals": totals}], "items": items, "shipping_methods": ships,
                "transactions": copy.deepcopy(m["transactions"]), "credit_lines": copy.deepcopy(m["credit_lines"])}

    # -- payments -----------------------------------------------------------------
    def collections_of(self, order_id: str) -> list[Row]:
        first = self.t["orders"][order_id]["admin"]["payment_collections"][0]["id"]
        extra = [pc for pc, h in self.collections.items() if h.get("order_id") == order_id]
        return [self.r._get("payment_collection", id=i) for i in (first, *extra)]

    def _collection(self, order_id: str, row: Row) -> Row:
        pc = copy.deepcopy(self.t["orders"][order_id]["admin"]["payment_collections"][0])
        h = self.collections.get(row["id"], {})
        pc.update(id=row["id"], status=row["status"])
        pc.update({k: h[k] for k in ("completed_at", "created_at", "updated_at") if k in h})
        _put(pc, **{k: row[k] for k in ("amount", "authorized_amount", "captured_amount", "refunded_amount")})
        pays = self.r._all("payment", payment_collection_id=row["id"])
        pc["payments"] = [self._nested_payment(p, pc["payments"][0]) for p in pays]
        return pc

    def _nested_payment(self, row: Row, t: Row) -> Row:
        t.update(captured_at=row["captured_at"], canceled_at=row["canceled_at"],
                 updated_at=self.payments.get(row["id"], t["updated_at"]))
        user = self.t["user_id"]
        t["captures"] = [{"id": c["id"], "payment_id": row["id"], "metadata": None, "created_by": user,
                          "raw_amount": raw(c["amount"]), **self._stamps(self.captures[c["id"]]), "amount": c["amount"]}
                         for c in self.r._all("capture", payment_id=row["id"])]
        t["refunds"] = [{"id": f["id"], "status": f["status"], "idempotency_key": None, "payment_id": row["id"],
                         "refund_reason_id": None, "refund_reason": None, "note": self.refunds[f["id"]].get("note"),
                         "created_by": user, "metadata": None, "raw_amount": raw(f["amount"]),
                         **self._stamps(self.refunds[f["id"]]), "amount": f["amount"]}
                        for f in self.r._all("refund", payment_id=row["id"])]
        return t

    @staticmethod
    def _stamps(h: Row) -> Row:
        return {"created_at": h["at"], "updated_at": h["at"], "deleted_at": None}

    def payment(self, payment_id: str) -> Row:
        row = self.r._get("payment", id=payment_id)
        t = next(o["payment"] for o in self.t["orders"].values() if o["payment"]["id"] == payment_id)
        return {**t, "captured_at": row["captured_at"],
                "captures": [{"id": c["id"], "amount": c["amount"]} for c in self.r._all("capture", payment_id=payment_id)],
                "refunds": [{"id": f["id"], "amount": f["amount"], "note": self.refunds[f["id"]].get("note"),
                             "payment_id": payment_id, "refund_reason_id": None, "refund_reason": None}
                            for f in self.r._all("refund", payment_id=payment_id)]}

    def _payment_status(self, order_id: str) -> str:
        pc = self.collections_of(order_id)[-1]
        captured, refunded = pc["captured_amount"] or 0, pc["refunded_amount"] or 0
        if refunded:
            return "refunded" if refunded >= captured else "partially_refunded"
        return "captured" if captured else pc["status"]

    # -- fulfillments and returns ---------------------------------------------------
    def _fulfillments_of(self, order_id: str) -> list[Row]:
        return [f for f in self.r.state["fulfillment"] if self.fulfillments.get(f["id"], {}).get("order_id") == order_id]

    def _fulfillment(self, f: Row) -> Row:
        return {"id": f["id"], "packed_at": self.fulfillments[f["id"]]["at"], "shipped_at": f["shipped_at"],
                "delivered_at": f["delivered_at"], "canceled_at": f["canceled_at"]}

    def _fulfillment_status(self, order_id: str) -> str:
        live = [f for f in self._fulfillments_of(order_id) if not f["canceled_at"]]
        if not live:
            return "not_fulfilled"
        items = self.r._all("order_item", order_id=order_id)
        return "fulfilled" if all(i["fulfilled_quantity"] >= i["quantity"] for i in items) else "partially_fulfilled"

    def return_(self, return_id: str, with_items: bool = True) -> Row:
        row, h = self.r._get("return", id=return_id), self.returns[return_id]
        out = {"id": return_id, "order_id": row["order_id"], "display_id": h["display_id"], "location_id": row["location_id"],
               "order_version": h["order_version"], "status": row["status"], "metadata": None, "no_notification": None,
               "refund_amount": row["refund_amount"], "created_by": self.t["user_id"], "created_at": h["created_at"],
               "updated_at": h["updated_at"], "canceled_at": None, "requested_at": h["requested_at"],
               "received_at": h["received_at"]}
        if with_items:
            out["items"] = [self._return_item(row["order_id"], ri) for ri in self.r._all("return_item", return_id=return_id)]
        return out

    def _return_item(self, order_id: str, ri: Row) -> Row:
        created, updated = self.returns[ri["return_id"]]["requested_at"], self.return_items[ri["id"]]
        out = {"id": ri["id"], "note": None, "metadata": {}, "reason_id": None, "return_id": ri["return_id"],
               "item_id": ri["item_id"], "created_at": created, "updated_at": updated, "deleted_at": None, "reason": None,
               "item": {"id": ri["item_id"]}}
        _put(out, quantity=ri["quantity"], received_quantity=ri["received_quantity"], damaged_quantity=ri["damaged_quantity"])
        out["detail"] = self._detail(order_id, ri["item_id"])
        return out
