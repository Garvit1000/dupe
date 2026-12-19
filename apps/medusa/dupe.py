from decimal import Decimal

from dupe.plain import copy_plain
from dupe.replica.runtime import Rejected, Replica

QUANTITIES = ("quantity", "fulfilled_quantity", "delivered_quantity", "shipped_quantity", "return_requested_quantity",
              "return_received_quantity", "return_dismissed_quantity", "written_off_quantity")
COMPUTED = {"subtotal", "total", "original_subtotal", "original_total", "discount_total", "discount_subtotal",
            "discount_tax_total", "tax_total", "original_tax_total"}
SEED_REVERSED, LOST_REVERSED = True, False
SUMMARY = ("paid_total", "refunded_total", "accounting_total", "credit_line_total", "transaction_total",
           "pending_difference", "current_order_total", "original_order_total")


# Money: the app calculates exactly and writes whole amounts without a fraction. So every sum is made of exact() values,
# and everything stored or answered goes through plain().
def exact(value):
    return value if isinstance(value, Decimal) else Decimal(str(value or 0))


def total(values):
    return sum((exact(v) for v in values), Decimal(0))


def plain(value):
    if not isinstance(value, (Decimal, float)):
        return value
    value = exact(value)
    return int(value) if value == value.to_integral_value() else float(value)


def raw(value):
    if value is None:
        return None
    whole = exact(value)
    text = str(int(whole)) if whole == whole.to_integral_value() else format(whole.normalize(), "f")
    return {"value": text, "precision": 20}


def put(target, values):
    """Set known fields and the raw_ twin of each, where the shape has one."""
    for key, value in values.items():
        if key in target:
            target[key] = plain(value)
        if "raw_" + key in target:
            target["raw_" + key] = raw(value)


def with_raw(**values):
    out = {}
    for key, value in values.items():
        out[key] = plain(value)
        out["raw_" + key] = raw(value)
    return out


def base_name(key):
    return key[4:] if key.startswith("raw_") else key


def newest_first(a, b):
    """Order of the watched item rows: by order and item, then the newest version first."""
    for key, sign in (("order_id", 1), ("item_id", 1), ("version", -1)):
        if a[key] != b[key]:
            return sign if a[key] > b[key] else -sign
    return 0


def database_sort(rows, cmp):
    """PostgreSQL's quicksort (sort_template.h), step by step: it is not stable, and which of two equal rows comes first
    decides what the watched table shows."""
    a = list(rows)

    def swap(i, j, n=1):
        for k in range(n):
            a[i + k], a[j + k] = a[j + k], a[i + k]

    def middle(x, y, z):
        if cmp(a[x], a[y]) < 0:
            return y if cmp(a[y], a[z]) < 0 else (z if cmp(a[x], a[z]) < 0 else x)
        return y if cmp(a[y], a[z]) > 0 else (x if cmp(a[x], a[z]) < 0 else z)

    def sort(lo, n):
        if all(cmp(a[i - 1], a[i]) <= 0 for i in range(lo + 1, lo + n)):
            return
        if n < 7:
            for i in range(lo + 1, lo + n):
                while i > lo and cmp(a[i - 1], a[i]) > 0:
                    swap(i, i - 1)
                    i -= 1
            return
        end, mid = lo + n, lo + n // 2
        if n > 7:
            left, right = lo, end - 1
            if n > 40:
                d = n // 8
                left = middle(left, left + d, left + 2 * d)
                mid = middle(mid - d, mid, mid + d)
                right = middle(right - 2 * d, right - d, right)
            mid = middle(left, mid, right)
        swap(lo, mid)
        pa = pb = lo + 1
        pc = pd = end - 1
        while True:
            while pb <= pc and cmp(a[pb], a[lo]) <= 0:
                if cmp(a[pb], a[lo]) == 0:
                    swap(pa, pb)
                    pa += 1
                pb += 1
            while pb <= pc and cmp(a[pc], a[lo]) >= 0:
                if cmp(a[pc], a[lo]) == 0:
                    swap(pc, pd)
                    pd -= 1
                pc -= 1
            if pb > pc:
                break
            swap(pb, pc)
            pb += 1
            pc -= 1
        d = min(pa - lo, pb - pa)
        swap(lo, pb - d, d)
        d = min(pd - pc, end - pd - 1)
        swap(pb, end - d, d)
        if pb - pa > 1:
            sort(lo, pb - pa)
        if pd - pc > 1:
            sort(end - (pd - pc), pd - pc)

    sort(0, len(a))
    return a


def invalid(message, keep=False):
    return Rejected(400, "invalid_data", message, keep=keep)


class Dupe(Replica):
    app_name = "medusa"
    uses_facts = True

    def routes(self):
        ret = "/admin/returns/{id}"
        return [
            ("POST", "/admin/payments/{id}/capture", self.capture_payment),
            ("POST", "/admin/payments/{id}/refund", self.refund_payment),
            ("POST", "/admin/orders/{id}/fulfillments", self.create_fulfillment),
            ("POST", "/admin/orders/{id}/cancel", self.cancel_order),
            ("POST", "/admin/returns", self.create_return),
            ("POST", ret + "/request-items", self.request_items),
            ("POST", ret + "/request", self.confirm_request),
            ("POST", ret + "/receive", self.start_receive),
            ("POST", ret + "/receive-items", self.receive_items),
            ("POST", ret + "/dismiss-items", self.dismiss_items),
            ("POST", ret + "/receive/confirm", self.confirm_receive),
            ("GET", "/admin/orders/{id}", self.get_order),
            ("GET", "/admin/orders/{id}/preview", self.get_preview),
            ("GET", "/admin/orders", self.list_orders),
            ("GET", "/admin/payments/{id}", self.get_payment),
            ("GET", "/admin/returns", self.list_returns),
            ("GET", ret, self.get_return),
            ("GET", "/admin/stock-locations", self.list_stock_locations),
        ]

    # -- memory ------------------------------------------------------------
    def on_reset(self, templates):
        orders = {}
        for row in self.state["order"]:
            seen = self._template(row["id"])
            orders[row["id"]] = {
                "summary": {k: seen["summary"][k] for k in SUMMARY},
                "summary_id": self._new_id("ordsum"),
                "details": {i["id"]: {"id": i["detail"]["id"], "at": i["detail"]["created_at"]} for i in seen["items"]},
                "shipping": [m["detail"]["id"] for m in seen["shipping_methods"]],
                "credit_lines": [], "transactions": [], "fulfillments": [], "change": None,
                "collections": [c["id"] for c in seen["payment_collections"]],
                "updated_at": seen["updated_at"],
            }
        self.hidden = {"orders": orders, "ordering": 0, "returns": {}, "return_items": {}, "collections": {},
                       "captures": {}, "refunds": {}, "released": [], "last_return": 0,
                       "items": {o: {} for o in orders}, "item_rows": []}
        for row in self.state["order_item"]:
            self.hidden["items"][row["order_id"]][row["item_id"]] = dict(row)
        for order in orders:
            self._store_items(order, SEED_REVERSED, self._order(order)["version"])

    def _store_items(self, order_id, reverse, version, rows=None):
        """Adds the items of a version to the table of all versions and shows the newest row of each item."""
        rows = rows or self.hidden["items"][order_id]
        names = [i["id"] for i in self._template(order_id)["items"]]
        for item_id in reversed(names) if reverse else names:
            self.hidden["item_rows"].append({**rows[item_id], "version": version})
        shown = {}
        for row in database_sort(self.hidden["item_rows"], newest_first):
            shown.setdefault((row["order_id"], row["item_id"]), row)
        for row in self.state["order_item"]:
            newest = shown.get((row["order_id"], row["item_id"]), row)
            row.update({k: newest[k] for k in row})

    def _template(self, order_id, tail=""):
        return self.seed["reads"]["/admin/orders/" + order_id + tail]["order"]

    def _order(self, order_id):
        row = self._get("order", id=order_id)
        if row is None:
            raise Rejected(404, "not_found", f"Order id not found: {order_id}")
        return row

    def _open_order(self, order_id):
        row = self._order(order_id)
        if row["canceled_at"] is not None:
            raise invalid(f"Order with id {order_id} has been canceled.")
        return row

    def _return(self, return_id):
        row = self._get("return", id=return_id)
        if row is None:
            raise Rejected(404, "not_found", f"Return id not found: {return_id}")
        return row

    def _payment(self, payment_id, message="Payment with id: {} was not found"):
        row = self._get("payment", id=payment_id)
        if row is None:
            raise Rejected(404, "not_found", message.format(payment_id))
        return row

    def _require_no_change(self, order_id, keep=False):
        if self.hidden["orders"][order_id]["change"]:
            raise invalid(f"Order ({order_id}) already has an existing active order change", keep)

    def _order_of_collection(self, collection_id):
        return next(o for o, h in self.hidden["orders"].items() if collection_id in h["collections"])

    def _unit(self, item_id):
        return exact(self._get("order_line_item", id=item_id)["unit_price"])

    # -- sums --------------------------------------------------------------
    def _rows(self, order_id, actions=()):
        """The order's items as they are, or as they would be with the pending actions applied."""
        rows = {k: dict(r) for k, r in self.hidden["items"][order_id].items()}
        for a in actions:
            row, n = rows[a["item_id"]], a["quantity"]
            if a["action"] == "RETURN_ITEM":
                row["return_requested_quantity"] += n
                continue
            row["return_requested_quantity"] -= n
            if a["action"] == "RECEIVE_RETURN_ITEM":
                row["return_received_quantity"] += n
            else:
                row["return_dismissed_quantity"] += n
                row["written_off_quantity"] += n
        return rows

    def _item_totals(self, row):
        unit = self._unit(row["item_id"])
        kept = row["quantity"] - row["return_received_quantity"] - row["written_off_quantity"]
        refundable = kept - row["return_requested_quantity"]
        worth = unit * kept
        return {
            "subtotal": worth, "total": worth, "original_subtotal": worth, "original_total": worth,
            "refundable_total_per_unit": unit if refundable > 0 else 0, "refundable_total": unit * refundable,
            "fulfilled_total": unit * row["fulfilled_quantity"], "shipped_total": unit * row["shipped_quantity"],
            "return_requested_total": unit * row["return_requested_quantity"],
            "return_received_total": unit * row["return_received_quantity"],
            "return_dismissed_total": unit * row["return_dismissed_quantity"],
            "write_off_total": unit * row["written_off_quantity"],
        }

    def _totals(self, order_id, rows):
        per_item = [self._item_totals(r) for r in rows.values()]
        items = total(t["total"] for t in per_item)
        whole = items + exact(self._template(order_id)["shipping_total"])
        credit = total(c["amount"] for c in self.hidden["orders"][order_id]["credit_lines"])
        out = {"total": whole - credit, "subtotal": whole, "original_total": whole, "original_subtotal": whole,
               "item_total": items, "item_subtotal": items, "original_item_total": items, "original_item_subtotal": items,
               "credit_line_total": credit, "credit_line_subtotal": credit}
        for key in ("fulfilled_total", "shipped_total", "return_requested_total", "return_received_total",
                    "return_dismissed_total", "write_off_total"):
            out[key] = total(t[key] for t in per_item)
        return out

    def _money(self, order_id):
        moves = [t["amount"] for t in self.hidden["orders"][order_id]["transactions"]]
        return {"paid_total": plain(total(a for a in moves if a > 0)),
                "refunded_total": plain(-total(a for a in moves if a < 0)), "transaction_total": plain(total(moves))}

    def _add_transaction(self, order_id, kind, reference_id, amount):
        memory, now = self.hidden["orders"][order_id], self._now()
        memory["transactions"].append({
            "id": self._new_id("ordtrx"), "version": self._order(order_id)["version"],
            "currency_code": self._template(order_id)["payment_collections"][0]["currency_code"],
            "reference": kind, "reference_id": reference_id,
            "order_id": order_id, "return_id": None, "return": None, "exchange_id": None, "exchange": None,
            "claim_id": None, "claim": None, "created_at": now, "updated_at": now, "deleted_at": None,
            **with_raw(amount=amount)})
        memory["summary"].update(self._money(order_id))
        pending = exact(memory["summary"]["pending_difference"]) - exact(amount)
        memory["summary"]["pending_difference"] = plain(pending)

    def _summary(self, order_id, before, totals, credit, requested):
        money = self._money(order_id)
        out = {**money, "original_order_total": before, "current_order_total": totals["total"],
               "accounting_total": totals["total"], "credit_line_total": credit,
               "pending_difference": totals["total"] - exact(money["transaction_total"]) - requested}
        return {k: plain(v) for k, v in out.items()}

    def _new_version(self, order_id, actions=(), credits=()):
        """Every confirmed change copies all rows of the order to the next version and sums it up again."""
        order, memory, now = self._order(order_id), self.hidden["orders"][order_id], self._now()
        before = self._totals(order_id, self._rows(order_id))["total"]
        rows = self._rows(order_id, actions)
        order["version"] += 1
        memory["updated_at"] = now
        for row in self.hidden["items"][order_id].values():
            row.update(rows[row["item_id"]])
            row["unit_price"] = plain(self._unit(row["item_id"]))
            memory["details"][row["item_id"]] = {"id": self._new_id("orditem"), "at": now}
        self._store_items(order_id, False, order["version"])
        memory["shipping"] = [self._new_id("ordspmv") for _ in memory["shipping"]]
        memory["summary_id"] = self._new_id("ordsum")
        for line in memory["credit_lines"]:
            line.update(id=self._new_id("ordcl"), version=order["version"], created_at=now, updated_at=now)
        for amount, collection_id in credits:
            memory["credit_lines"].append({
                "id": self._new_id("ordcl"), "version": order["version"], "reference": "payment_collection",
                "reference_id": collection_id, "metadata": {"created_in_version": order["version"]}, "order_id": order_id,
                "created_at": now, "updated_at": now, "deleted_at": None,
                **with_raw(amount=amount, subtotal=amount, total=amount)})
            self.hidden["ordering"] += 1
        totals = self._totals(order_id, self._rows(order_id))
        memory["summary"] = self._summary(order_id, before, totals, total(c[0] for c in credits),
                                          totals["return_requested_total"])

    # -- shapes ------------------------------------------------------------
    def _fill_detail(self, target, order_id, row):
        memory = self.hidden["orders"][order_id]["details"][row["item_id"]]
        target.update(id=memory["id"], created_at=memory["at"], updated_at=memory["at"],
                      version=self._order(order_id)["version"])
        put(target, {k: row[k] for k in (*QUANTITIES, "unit_price")})

    def _fill_body(self, body, order_id, actions=()):
        """Everything the order shapes have in common."""
        order, memory = self._order(order_id), self.hidden["orders"][order_id]
        rows = self._rows(order_id, actions)
        put(body, self._totals(order_id, rows))
        body["version"] = order["version"]
        for item in body["items"]:
            self._fill_detail(item["detail"], order_id, rows[item["id"]])
            put(item, self._item_totals(rows[item["id"]]))
        for method, detail_id in zip(body["shipping_methods"], memory["shipping"]):
            method["detail"].update(id=detail_id, version=order["version"])
        body["credit_lines"] = copy_plain(memory["credit_lines"])
        if "status" in body:
            body["status"] = order["status"]
        if "updated_at" in body:
            body["updated_at"] = memory["updated_at"]
        return body

    def _full_order(self, order_id):
        memory = self.hidden["orders"][order_id]
        body = self._fill_body(copy_plain(self._template(order_id)), order_id)
        put(body["summary"], memory["summary"])
        body["payment_collections"] = [self._collection_body(order_id, c) for c in memory["collections"]]
        body["fulfillments"] = copy_plain(memory["fulfillments"])
        body["payment_status"] = self._payment_status(order_id)
        body["fulfillment_status"] = self._fulfillment_status(order_id)
        return body

    def _changed_order(self, order_id):
        body = self._full_order(order_id)
        for key in ("fulfillments", "payment_status", "fulfillment_status"):
            del body[key]
        return body

    def _collection_body(self, order_id, collection_id):
        first = self._template(order_id)["payment_collections"]
        body = copy_plain(next((c for c in first if c["id"] == collection_id), first[0]))
        row = self._get("payment_collection", id=collection_id)
        if body["id"] != collection_id:
            body.update(id=collection_id, completed_at=None, metadata=None, payments=[])
        body["status"] = row["status"]
        body.update(self.hidden["collections"].get(collection_id, {}))
        put(body, {k: row[k] for k in ("amount", "authorized_amount", "captured_amount", "refunded_amount")})
        user = self.seed["facts"]["admin_user_id"]
        for payment in body["payments"]:
            paid = self._get("payment", id=payment["id"])
            payment.update(captured_at=paid["captured_at"], canceled_at=paid["canceled_at"])
            payment["captures"] = [{
                "id": c["id"], "payment_id": payment["id"], "metadata": None, "created_by": user,
                "created_at": self.hidden["captures"][c["id"]], "updated_at": self.hidden["captures"][c["id"]],
                "deleted_at": None, **with_raw(amount=c["amount"])} for c in self._all("capture", payment_id=payment["id"])]
            payment["refunds"] = [{
                "id": r["id"], "status": r["status"], "idempotency_key": None, "payment_id": payment["id"],
                "refund_reason_id": None, "refund_reason": None, "note": None, "created_by": user, "metadata": None,
                "created_at": self.hidden["refunds"][r["id"]], "updated_at": self.hidden["refunds"][r["id"]],
                "deleted_at": None, **with_raw(amount=r["amount"])} for r in self._all("refund", payment_id=payment["id"])]
        return body

    def _payment_status(self, order_id):
        # GUESS: only the status of an untouched order is in the observations
        count = {}
        rows = [self._get("payment_collection", id=c) for c in self.hidden["orders"][order_id]["collections"]]
        for row in rows:
            count[row["status"]] = count.get(row["status"], 0) + 1
            for name in ("captured", "refunded"):
                amount = row[name + "_amount"] or 0
                if amount > 0:
                    count[name] = count.get(name, 0) + (1 if amount >= row["amount"] else 0.5)
        live = len(rows) - count.get("canceled", 0)
        for name in ("refunded", "captured", "authorized"):
            if count.get(name, 0) > 0:
                return name if count[name] >= live else "partially_" + name
        return "canceled" if live == 0 else "not_paid"

    def _fulfillment_status(self, order_id):
        rows = self._rows(order_id).values()
        if not any(r["fulfilled_quantity"] > 0 for r in rows):
            return "not_fulfilled"
        return "fulfilled" if all(r["fulfilled_quantity"] >= r["quantity"] for r in rows) else "partially_fulfilled"

    def _change_body(self, change, order):
        return {"id": change["id"], "return_id": change["return_id"], "claim_id": None, "exchange_id": None,
                "version": change["version"], "change_type": change["type"], "description": None, "status": "pending",
                "internal_note": None, "requested_by": None, "requested_at": None, "carry_over_promotions": None,
                "no_notification": None, "order_id": change["order_id"], "order": order}

    def _action_body(self, change, action):
        return {"id": action["id"], "order_id": change["order_id"], "return_id": change["return_id"], "claim_id": None,
                "exchange_id": None, "ordering": action["ordering"], "version": change["version"], "reference": "return",
                "reference_id": change["return_id"], "action": action["action"],
                "details": {"quantity": action["quantity"], "reference_id": action["item_id"]}, "internal_note": None,
                "applied": False, "order_change_id": change["id"], "created_at": action["at"], "updated_at": action["at"],
                "deleted_at": None, **with_raw(amount=action["quantity"] * self._unit(action["item_id"]))}

    def _preview(self, order_id):
        memory = self.hidden["orders"][order_id]
        change = memory["change"]
        actions = change["actions"] if change else []
        body = copy_plain(self._template(order_id, "/preview"))
        summary = memory["summary"]
        if change:
            before = self._totals(order_id, self._rows(order_id))["total"]
            summary = self._summary(order_id, before, self._totals(order_id, self._rows(order_id, actions)), 0, 0)
        put(body["summary"], summary)
        self._fill_body(body, order_id, actions)
        body["transactions"] = copy_plain(memory["transactions"])
        for item in body["items"]:
            mine = [self._action_body(change, a) for a in actions if a["item_id"] == item["id"]]
            if mine:
                item["actions"] = mine
        if change:
            body["order_change"] = self._change_body(change, self._plain_order(order_id))
        return body

    def _plain_order(self, order_id):
        """The stored order inside order_change: rows as they are, without the pending actions."""
        order, memory = self._order(order_id), self.hidden["orders"][order_id]
        shape = self._fill_body(copy_plain(self._template(order_id)), order_id)
        put(shape["summary"], memory["summary"])
        columns = {"tax_lines", "adjustments", *self.seed["rows"]["order_line_item"][0]}
        items = [{**i["detail"], "item": {k: v for k, v in i.items() if k in columns}} for i in shape["items"]]
        methods = [{**m["detail"], "return": None, "exchange": None, "claim": None,
                    "shipping_method": {k: v for k, v in m.items()
                                        if k not in ("detail", "order_id") and base_name(k) not in COMPUTED}}
                   for m in shape["shipping_methods"]]
        lines = [{k: v for k, v in c.items() if base_name(k) not in COMPUTED}  # GUESS: no sums here
                 for c in shape["credit_lines"]]
        return {"id": order_id, "version": order["version"], "email": order["email"],
                "summary": [{"id": memory["summary_id"], "totals": shape["summary"]}], "items": items,
                "shipping_methods": methods, "transactions": copy_plain(memory["transactions"]), "credit_lines": lines}

    def _order_with_change(self, order_id):
        """The answer of starting a return or its receipt: the bare order, its sums and the new change."""
        body = copy_plain(self._template(order_id, "/preview"))
        del body["summary"], body["transactions"]
        row = next(r for r in self.seed["rows"]["order"] if r["id"] == order_id)
        body.update(copy_plain(row))
        self._fill_body(body, order_id)
        body["shipping_address"] = {"id": row["shipping_address_id"]}
        body["billing_address"] = {"id": row["billing_address_id"]}
        body["order_change"] = self._change_body(self.hidden["orders"][order_id]["change"], {"id": order_id})
        return body

    def _return_body(self, row):
        memory = self.hidden["returns"][row["id"]]
        return {"id": row["id"], "order_id": row["order_id"], "display_id": memory["display_id"],
                "location_id": row["location_id"], "order_version": memory["order_version"], "status": row["status"],
                "metadata": None, "no_notification": None, "refund_amount": row["refund_amount"],
                "created_by": self.seed["facts"]["admin_user_id"], "created_at": memory["created_at"],
                "updated_at": memory["updated_at"], "canceled_at": None, "requested_at": memory["requested_at"],
                "received_at": memory["received_at"],
                "items": [self._return_item_body(row, i) for i in self._all("return_item", return_id=row["id"])]}

    def _return_item_body(self, row, item):
        at, order_id = self.hidden["return_items"][item["id"]], row["order_id"]
        detail = copy_plain(next(i["detail"] for i in self._template(order_id)["items"] if i["id"] == item["item_id"]))
        self._fill_detail(detail, order_id, self._rows(order_id)[item["item_id"]])
        return {"id": item["id"], "note": None, "metadata": {}, "reason_id": None, "return_id": row["id"],
                "item_id": item["item_id"], "created_at": at, "updated_at": at, "deleted_at": None, "reason": None,
                "item": {"id": item["item_id"]}, "detail": detail,
                **with_raw(quantity=item["quantity"], received_quantity=item["received_quantity"],
                           damaged_quantity=item["damaged_quantity"])}

    def _payment_body(self, row):
        body = copy_plain(self.seed["reads"]["/admin/payments/" + row["id"]]["payment"])
        body["captured_at"] = row["captured_at"]
        body["captures"] = [{"id": c["id"], "amount": c["amount"]} for c in self._all("capture", payment_id=row["id"])]
        body["refunds"] = [{"id": r["id"], "amount": r["amount"], "note": None, "payment_id": row["id"],
                            "refund_reason_id": None, "refund_reason": None}
                           for r in self._all("refund", payment_id=row["id"])]
        return {"payment": body}

    # -- reads -------------------------------------------------------------
    def get_order(self, order_id, body):
        self._order(order_id)
        return {"order": self._full_order(order_id)}

    def get_preview(self, order_id, body):
        if self._get("order", id=order_id) is None:
            raise Rejected(404, "not_found", f"Order with id: {order_id} was not found")
        return {"order": self._preview(order_id)}

    def list_orders(self, body):
        answer = copy_plain(self.seed["reads"]["/admin/orders"])
        for entry in answer["orders"]:
            full = self._full_order(entry["id"])
            entry.update({k: full[k] for k in entry if k in full})
        return answer

    def get_payment(self, payment_id, body):
        row = self._get("payment", id=payment_id)
        return self._payment_body(row) if row else {}  # an unknown ID is no error here

    def list_returns(self, body):
        answer = copy_plain(self.seed["reads"]["/admin/returns"])
        answer["returns"] = [{k: v for k, v in self._return_body(r).items() if k != "items"}
                             for r in self.state["return"]][:answer["limit"]]
        answer["count"] = len(self.state["return"])
        return answer

    def get_return(self, return_id, body):
        return {"return": self._return_body(self._return(return_id))}

    def list_stock_locations(self, body):
        return copy_plain(self.seed["reads"]["/admin/stock-locations"])

    # -- payments ----------------------------------------------------------
    def capture_payment(self, payment_id, body):
        payment = self._payment(payment_id)
        if payment["canceled_at"] is not None:
            raise invalid(f"The payment: {payment_id} has been canceled.")
        collection = self._get("payment_collection", id=payment["payment_collection_id"])
        now = self._now()
        if payment["captured_at"] is None:
            capture_id = self._new_id("capt")
            self._insert("capture", {"id": capture_id, "payment_id": payment_id, "amount": payment["amount"]})
            self.hidden["captures"][capture_id] = now
            payment["captured_at"] = now
            collection["captured_amount"] = plain(total((collection["captured_amount"], payment["amount"])))
            self._add_transaction(self._order_of_collection(collection["id"]), "capture", capture_id, payment["amount"])
            self.hidden["collections"][collection["id"]] = {"completed_at": now, "updated_at": now}
        collection["status"] = "completed"  # also when the order was canceled
        return self._payment_body(payment)

    def _refund(self, payment, amount):
        refund_id = self._new_id("ref")
        self._insert("refund", {"id": refund_id, "payment_id": payment["id"], "amount": plain(amount), "status": "succeeded"})
        self.hidden["refunds"][refund_id] = self._now()
        collection = self._get("payment_collection", id=payment["payment_collection_id"])
        collection["refunded_amount"] = plain(total((collection["refunded_amount"], amount)))
        return refund_id

    def _left_to_refund(self, payment_id):
        return (total(c["amount"] for c in self._all("capture", payment_id=payment_id))
                - total(r["amount"] for r in self._all("refund", payment_id=payment_id)))

    def refund_payment(self, payment_id, body):
        payment = self._payment(payment_id, "Payment id not found: {}")
        amount = exact(body.get("amount", payment["amount"]))
        if amount > self._left_to_refund(payment_id):
            raise invalid("You are not allowed to refund more than the captured amount")
        order_id = self._order_of_collection(payment["payment_collection_id"])
        owed = max(Decimal(0), -exact(self.hidden["orders"][order_id]["summary"]["pending_difference"]))
        if amount > owed:  # money the order does not owe becomes a credit line, which is an order change
            self._require_no_change(order_id)
            # GUESS: only the part that is not owed is credited
            self._new_version(order_id, credits=[(amount - owed, payment["payment_collection_id"])])
        refund_id = self._refund(payment, amount)
        self._add_transaction(order_id, "refund", refund_id, -amount)
        return self._payment_body(payment)

    def _settle_collections(self, order_id):
        """After a confirmed return the order asks for what is still to be paid."""
        memory = self.hidden["orders"][order_id]
        pending = memory["summary"]["pending_difference"]
        if pending <= 0:
            return
        rows, now = [self._get("payment_collection", id=c) for c in memory["collections"]], self._now()
        unpaid = next((r for r in rows if r["status"] == "not_paid"), None)
        if unpaid:
            unpaid["amount"] = pending
            self.hidden["collections"][unpaid["id"]]["updated_at"] = now
            return
        for row in rows:
            if row["status"] == "authorized":
                row["status"] = "canceled"
                for payment in self._all("payment", payment_collection_id=row["id"]):
                    payment["canceled_at"] = now
        new = self._new_id("pay_col")
        self._insert("payment_collection", {"id": new, "status": "not_paid", "amount": pending, "authorized_amount": None,
                                            "captured_amount": None, "refunded_amount": None})
        memory["collections"].append(new)
        self.hidden["collections"][new] = {"created_at": now, "updated_at": now}

    # -- orders ------------------------------------------------------------
    def _check_items(self, order_id, items):
        known = {r["item_id"] for r in self._all("order_item", order_id=order_id)}
        missing = [i["id"] for i in items if i["id"] not in known]
        if missing:
            raise invalid(f"Items with ids {', '.join(missing)} does not exist in order with id {order_id}.")

    def _reservation(self, item_id):
        return next((r for r in self._all("reservation_item", line_item_id=item_id)
                     if r["id"] not in self.hidden["released"]), None)

    def _level(self, reservation):
        return self._get("inventory_level", inventory_item_id=reservation["inventory_item_id"],
                         location_id=reservation["location_id"])

    def create_fulfillment(self, order_id, body):
        items = body.get("items") or []
        if not items:  # the body is checked before anything is looked up
            raise invalid("Invalid request: Value for field 'items' too small, expected at least: '1'")
        self._open_order(order_id)
        self._check_items(order_id, items)
        fulfillment = {"id": self._new_id("ful"), "location_id": self.seed["rows"]["reservation_item"][0]["location_id"],
                       "shipped_at": None, "delivered_at": None,
                       "canceled_at": self._now()}  # a refused request leaves a canceled fulfillment behind
        self._insert("fulfillment", fulfillment)
        plan = []
        for item in items:
            reservation = self._reservation(item["id"])
            if reservation is None:
                line = next(r for r in self.seed["rows"]["order_line_item"] if r["id"] == item["id"])
                raise invalid(f"No stock reservation found for item {item['id']} - {line['title']} ({line['variant_title']})", True)
            if item["quantity"] > reservation["quantity"]:
                raise invalid(f"Quantity to fulfill exceeds the reserved quantity for the item: {item['id']}", True)
            plan.append((item["id"], item["quantity"], reservation))
        # GUESS: both checks run side by side in the real app, so either error can win; mostly it is the open change
        self._require_no_change(order_id, keep=True)
        held, stock = {}, {}
        for _, quantity, reservation in plan:
            level, key = self._level(reservation), reservation["inventory_item_id"]
            stock[key] = level["stocked_quantity"]
            # a reservation that is used up goes first; one that only shrinks still counts in full
            held[key] = held.get(key, level["reserved_quantity"]) - (quantity if quantity == reservation["quantity"] else 0)
        for _, quantity, reservation in plan:
            key = reservation["inventory_item_id"]
            stock[key] -= quantity
            if stock[key] < held[key]:
                self._leave_rows(order_id, plan)
                raise Rejected(400, "not_allowed", f"Not enough stock available for item {reservation['inventory_item_id']}"
                                                   f" at location {reservation['location_id']}", keep=True)
        for item_id, quantity, reservation in plan:
            level = self._level(reservation)
            level["reserved_quantity"] -= quantity
            level["stocked_quantity"] -= quantity
            if quantity == reservation["quantity"]:
                self.hidden["released"].append(reservation["id"])  # its row stays visible as it was
            else:
                reservation["quantity"] -= quantity
            self.hidden["items"][order_id][item_id]["fulfilled_quantity"] += quantity
            self.hidden["ordering"] += 1
        fulfillment["canceled_at"] = None
        self.hidden["orders"][order_id]["fulfillments"].append({
            "id": fulfillment["id"], "packed_at": self._now(), "shipped_at": None, "delivered_at": None, "canceled_at": None})
        self._new_version(order_id)
        return {"order": self._changed_order(order_id)}

    def _leave_rows(self, order_id, plan):
        """Stock runs out while the order is already being changed: the order goes back to its old version, but the item
        rows of the version that never came stay in the table and can be shown instead of the real ones."""
        rows = self._rows(order_id)
        for row in rows.values():
            row["unit_price"] = plain(self._unit(row["item_id"]))
            row["fulfilled_quantity"] += sum(q for item_id, q, _ in plan if item_id == row["item_id"])
        self._store_items(order_id, LOST_REVERSED, self._order(order_id)["version"] + 1, rows)
        self.hidden["ordering"] += len(plan)

    def cancel_order(self, order_id, body):
        order = self._open_order(order_id)
        memory = self.hidden["orders"][order_id]
        if memory["fulfillments"]:
            raise Rejected(400, "not_allowed", "All fulfillments must be canceled before canceling an order")
        now, refunds = self._now(), []
        for collection_id in memory["collections"]:
            for payment in self._all("payment", payment_collection_id=collection_id):
                left = self._left_to_refund(payment["id"])
                if payment["captured_at"] is None:
                    payment["canceled_at"] = now
                elif left > 0:
                    self._refund(payment, left)
                    refunds.append((payment["id"], left))
        self._require_no_change(order_id, keep=True)  # the payments stay canceled or refunded
        for row in self._all("order_item", order_id=order_id):
            reservation = self._reservation(row["item_id"])
            if reservation:
                self._level(reservation)["reserved_quantity"] -= reservation["quantity"]
                self.hidden["released"].append(reservation["id"])
        for collection_id in memory["collections"]:
            self._get("payment_collection", id=collection_id)["status"] = "canceled"
        for payment_id, left in refunds:
            self._add_transaction(order_id, "refund", payment_id, -left)  # unlike a plain refund, this names the payment
        self._new_version(order_id, credits=[(total(r[1] for r in refunds), memory["collections"][0])])
        order["status"], order["canceled_at"] = "canceled", now
        return {"order": self._changed_order(order_id)}

    # -- returns -----------------------------------------------------------
    def _open_change(self, order_id, return_id, kind):
        self._require_no_change(order_id)
        self.hidden["orders"][order_id]["change"] = {
            "id": self._new_id("ordch"), "order_id": order_id, "return_id": return_id, "type": kind,
            "version": self._order(order_id)["version"] + 1, "actions": []}

    def _active(self, row):
        self._open_order(row["order_id"])
        change = self.hidden["orders"][row["order_id"]]["change"]
        if not change or change["return_id"] != row["id"]:
            raise invalid("An active Order Change is required to proceed")
        return change

    def _touch(self, row, **times):
        self.hidden["returns"][row["id"]].update(updated_at=self._now(), **times)

    def create_return(self, body):
        order = self._open_order(body.get("order_id"))
        self.hidden["last_return"] += 1
        self._require_no_change(order["id"], keep=True)  # the refused return has used up a number
        row = {"id": self._new_id("return"), "order_id": order["id"], "status": "open", "refund_amount": None,
               "location_id": body.get("location_id")}
        now = self._now()
        self._insert("return", row)
        self.hidden["returns"][row["id"]] = {"display_id": self.hidden["last_return"], "order_version": order["version"],
                                             "created_at": now, "updated_at": now, "requested_at": None, "received_at": None}
        self._open_change(order["id"], row["id"], "return_request")
        return {"order": self._order_with_change(order["id"]), "return": self._return_body(row)}

    def start_receive(self, return_id, body):
        row = self._return(return_id)
        self._open_order(row["order_id"])
        self._open_change(row["order_id"], return_id, "return_receive")
        return {"order": self._order_with_change(row["order_id"]), "return": self._return_body(row)}

    def _add_actions(self, row, change, name, items):
        for item in items:
            self.hidden["ordering"] += 1
            change["actions"].append({"id": self._new_id("ordchact"), "action": name, "item_id": item["id"],
                                      "quantity": item["quantity"], "ordering": self.hidden["ordering"], "at": self._now()})
        return {"order_preview": self._preview(row["order_id"]), "return": self._return_body(row)}

    def request_items(self, return_id, body):
        row = self._return(return_id)
        change, items = self._active(row), body.get("items") or []
        self._check_items(row["order_id"], items)
        rows = self._rows(row["order_id"], change["actions"])
        for item in items:
            have = rows[item["id"]]
            gone = have["return_requested_quantity"] + have["return_received_quantity"] + have["return_dismissed_quantity"]
            if item["quantity"] > have["fulfilled_quantity"] - gone:
                self.hidden["ordering"] += len(items)  # the actions were added before they were checked
                raise invalid(f"Cannot request to return more items than what was fulfilled for item {item['id']}.", True)
        return self._add_actions(row, change, "RETURN_ITEM", items)

    def _take_in(self, return_id, body, name):
        row = self._return(return_id)
        change, items = self._active(row), body.get("items") or []
        known = {i["item_id"] for i in self._all("return_item", return_id=return_id)}
        missing = [i["id"] for i in items if i["id"] not in known]
        if missing:
            raise invalid(f"Items with ids {', '.join(missing)} does not exist in Return with id {return_id}.")
        rows = self._rows(row["order_id"], change["actions"])
        for item in items:
            if item["quantity"] > rows[item["id"]]["return_requested_quantity"]:
                self.hidden["ordering"] += len(items)
                raise invalid(f"Cannot receive more items than what was requested to be returned for item {item['id']}.", True)
        return self._add_actions(row, change, name, items)

    def receive_items(self, return_id, body):
        return self._take_in(return_id, body, "RECEIVE_RETURN_ITEM")

    def dismiss_items(self, return_id, body):
        return self._take_in(return_id, body, "RECEIVE_DAMAGED_RETURN_ITEM")

    def _confirm(self, row, change):
        if change["actions"]:
            self._new_version(row["order_id"], change["actions"])
        self.hidden["orders"][row["order_id"]]["change"] = None
        self._settle_collections(row["order_id"])

    def confirm_request(self, return_id, body):
        row = self._return(return_id)
        change = self._active(row)
        wanted = [a for a in change["actions"] if a["action"] == "RETURN_ITEM"]
        if not wanted:
            raise invalid("Order return request should have at least 1 item")
        preview, now = self._preview(row["order_id"]), self._now()  # as it was just before
        for action in wanted:
            item_id = self._new_id("retitem")
            self._insert("return_item", {"id": item_id, "return_id": return_id, "item_id": action["item_id"],
                                         "quantity": action["quantity"], "received_quantity": 0, "damaged_quantity": 0})
            self.hidden["return_items"][item_id] = now
        row["status"] = "requested"
        self._touch(row, requested_at=now)
        self._confirm(row, change)
        return {"order_preview": preview, "return": self._return_body(row)}

    def confirm_receive(self, return_id, body):
        """Confirms whatever change is open, even the request itself: then the return is received without any items."""
        row = self._return(return_id)
        change = self._active(row)
        for action in change["actions"]:
            if action["action"] == "RETURN_ITEM":
                continue
            item, quantity = self._get("return_item", return_id=return_id, item_id=action["item_id"]), action["quantity"]
            item["received_quantity"] += quantity
            if action["action"] == "RECEIVE_DAMAGED_RETURN_ITEM":
                item["damaged_quantity"] += quantity
                continue
            reservation = self._get("reservation_item", line_item_id=action["item_id"])
            level = self._get("inventory_level", inventory_item_id=reservation["inventory_item_id"],
                              location_id=row["location_id"])
            if level:
                level["stocked_quantity"] += quantity
        done = all(i["received_quantity"] >= i["quantity"] for i in self._all("return_item", return_id=return_id))
        row["status"] = "received" if done else "partially_received"
        self._touch(row, **({"received_at": self._now()} if done else {}))
        self._confirm(row, change)
        return {"order_preview": self._preview(row["order_id"]), "return": self._return_body(row)}
