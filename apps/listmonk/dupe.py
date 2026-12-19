import re
from datetime import datetime, timedelta, timezone

from dupe.plain import copy_plain
from dupe.replica.runtime import Rejected, Replica

SERIAL_TABLES = ("lists", "subscribers", "campaigns", "campaign_lists")
CAMPAIGN_COLUMNS = ("started_at", "to_send", "sent", "uuid", "type", "name", "subject", "from_email", "body", "body_source",
                    "altbody", "send_at", "status", "content_type", "tags", "headers", "attribs", "template_id", "messenger",
                    "archive", "archive_slug", "archive_template_id", "archive_meta")
LIST_COLUMNS = ("uuid", "name", "type", "optin", "status", "tags", "description")


def bad(message, status=400):
    return Rejected(status, "", message)


def moment(text):
    """An ISO time, with or without zone, as an aware datetime in UTC; None if it is not one."""
    try:
        at = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def zulu(text):
    """The API writes times with Z, the database and JSON made in SQL with +00:00."""
    return None if text is None else str(text).replace("+00:00", "Z")


def number(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0  # GUESS: an ID that is no number finds nothing


def numbers(values):
    return list(dict.fromkeys(number(v) for v in values or []))


class Dupe(Replica):
    app_name = "listmonk"
    uses_facts = True

    def routes(self):
        return [
            ("POST", "/api/campaigns", self.create_campaign),
            ("PUT", "/api/campaigns/{id}/status", self.set_campaign_status),
            ("PUT", "/api/campaigns/{id}", self.update_campaign),
            ("DELETE", "/api/campaigns/{id}", self.delete_campaign),
            ("GET", "/api/campaigns/{id}", self.get_campaign),
            ("POST", "/api/lists", self.create_list),
            ("PUT", "/api/lists/{id}", self.update_list),
            ("DELETE", "/api/lists/{id}", self.delete_list),
            ("GET", "/api/lists/{id}", self.get_list),
            ("POST", "/api/subscribers", self.create_subscriber),
            ("PUT", "/api/subscribers/lists", self.change_subscriptions),
            ("PUT", "/api/subscribers/{id}/blocklist", self.blocklist_subscriber),
            ("PUT", "/api/subscribers/{id}", self.update_subscriber),
            ("DELETE", "/api/subscribers/{id}", self.delete_subscriber),
            ("GET", "/api/subscribers/{id}", self.get_subscriber),
        ]

    # -- memory ------------------------------------------------------------
    def on_reset(self, templates):
        """The columns no watched table shows are kept in hidden["more"][table][row key]."""
        more = {}
        for table, rows in self.seed["rows"].items():
            shown = set(self.state[table][0]) if self.state.get(table) else set()
            more[table] = {self.key_of(table, r): {k: copy_plain(v) for k, v in r.items() if k not in shown} for r in rows}
        # Place of every campaign_lists row on disk: answers give the lists in this order.
        places = {str(r["id"]): n for n, r in enumerate(self.state["campaign_lists"])}
        # The given clock starts after the latest time of the store, also a planned one; the real time is that of the last change.
        times = [r[k] for rows in self.seed["rows"].values() for r in rows for k in ("created_at", "updated_at") if r.get(k)]
        self.hidden.update(start=max(times, key=moment) if times else self._now(), zero=self._now(), ticks=0)
        self.hidden.update(more=more, places=places, next_place=len(places))
        # A deleted highest row must not free its number, so the counters start from the untouched store.
        for table in SERIAL_TABLES:
            if self.state.get(table):
                self._ids.start(table, max(r["id"] for r in self.state[table]))

    def clock(self):
        self.hidden["ticks"] += 1
        at = moment(self.hidden["start"]) + (moment(self._now()) - moment(self.hidden["zero"]))
        return (at + timedelta(microseconds=self.hidden["ticks"])).isoformat(timespec="microseconds")

    def key_of(self, table, row):
        if table == "subscriber_lists":
            return f"{row['subscriber_id']}/{row['list_id']}"
        return str(row["id"])

    def more(self, table, row):
        return self.hidden["more"].setdefault(table, {}).setdefault(self.key_of(table, row), {})

    def add(self, table, row, **hidden):
        now = self.clock()
        self._insert(table, row)
        self.hidden["more"].setdefault(table, {})[self.key_of(table, row)] = {"created_at": now, "updated_at": now, **hidden}
        return row

    def touch(self, table, row):
        self.more(table, row)["updated_at"] = self.clock()

    def drop(self, table, keep):
        self.state[table] = [r for r in self.state[table] if keep(r)]

    def move_last(self, link):
        self.hidden["places"][str(link["id"])] = self.hidden["next_place"]
        self.hidden["next_place"] += 1

    # -- shapes of the answers ----------------------------------------------
    def campaign_answer(self, row):
        full = {**self.more("campaigns", row), **row}
        links = sorted(self._all("campaign_lists", campaign_id=row["id"]), key=lambda r: self.hidden["places"][str(r["id"])])
        data = {"id": row["id"], "created_at": zulu(full["created_at"]), "updated_at": zulu(full["updated_at"]),
                "views": 0, "clicks": 0, "bounces": 0,
                "lists": [{"id": r["list_id"], "name": r["list_name"]} for r in links], "media": []}
        data.update((k, copy_plain(full.get(k))) for k in CAMPAIGN_COLUMNS)
        data.update(send_at=zulu(full["send_at"]), started_at=zulu(full["started_at"]), tags=list(full["tags"] or []),
                    headers=full.get("headers") or [], attribs=full.get("attribs") or {}, archive_meta=full.get("archive_meta") or {})
        return {"data": data}

    def list_answer(self, row):
        full = {**self.more("lists", row), **row}
        count, statuses = self.list_counts(row["id"])
        data = {"id": row["id"], "created_at": zulu(full["created_at"]), "updated_at": zulu(full["updated_at"])}
        data.update((k, full[k]) for k in LIST_COLUMNS)
        data.update(tags=list(full["tags"] or []), subscriber_count=count, subscriber_statuses=statuses,
                    subscription_created_at=None, subscription_updated_at=None)
        return {"data": data}

    def list_counts(self, list_id):
        """The counts come from a cached view that is not refreshed by requests: they stay as in the untouched store."""
        first = self.seed["reads"].get(f"/api/lists/{list_id}")
        if first:
            return first["data"]["subscriber_count"], copy_plain(first["data"]["subscriber_statuses"])
        statuses = {}
        for r in self.seed["rows"]["subscriber_lists"]:
            if r["list_id"] == list_id:
                statuses[r["status"]] = statuses.get(r["status"], 0) + 1
        return 2 * sum(statuses.values()), statuses  # GUESS: every list in the untouched store counts each one twice

    def subscriber_answer(self, row):
        full = {**self.more("subscribers", row), **row}
        lists = []
        for sub in self._all("subscriber_lists", subscriber_id=row["id"]):
            target = self._get("lists", id=sub["list_id"])
            times, extra = self.more("subscriber_lists", sub), self.more("lists", target)
            lists.append({"subscription_status": sub["status"], "subscription_created_at": times["created_at"],
                          "subscription_updated_at": times["updated_at"], "subscription_meta": copy_plain(times.get("meta") or {}),
                          "id": target["id"], "uuid": extra["uuid"],
                          **{k: copy_plain(target[k]) for k in LIST_COLUMNS if k != "uuid"},
                          "created_at": extra["created_at"], "updated_at": extra["updated_at"]})
        return {"data": {"id": row["id"], "created_at": zulu(full["created_at"]), "updated_at": zulu(full["updated_at"]),
                         "uuid": full["uuid"], "email": row["email"], "name": row["name"],
                         "attribs": copy_plain(row["attribs"] or {}), "status": row["status"], "lists": lists}}

    # -- campaigns -----------------------------------------------------------
    def campaign(self, campaign_id):
        row = self._get("campaigns", id=number(campaign_id))
        if row is None:
            raise bad("Campaign not found")
        return row

    def check_campaign(self, body):
        """Checks the fields in the order of the real app; gives the date as the database keeps it."""
        if not body.get("name"):
            raise bad("Invalid length for name.")
        if not body.get("subject"):
            raise bad("Invalid length for subject.")  # GUESS: like the name
        send_at = None
        if body.get("send_at"):
            at = moment(body["send_at"])
            if at is None or at < moment(self.clock()):
                raise bad("Scheduled date should be in the future.")
            send_at = at.isoformat()
        if not body.get("lists"):
            raise bad("Invalid list IDs.")
        return send_at

    def link_lists(self, campaign, list_ids):
        """INSERT ... ON CONFLICT: a list that is linked already only gets its name again, but uses up a number."""
        for row in [r for r in self.state["lists"] if r["id"] in list_ids]:
            link_id = self._new_id("campaign_lists")
            link = self._get("campaign_lists", campaign_id=campaign["id"], list_id=row["id"])
            if link:
                link["list_name"] = row["name"]
                continue
            link = {"id": link_id, "campaign_id": campaign["id"], "list_id": row["id"], "list_name": row["name"]}
            self._insert("campaign_lists", link)
            self.move_last(link)

    def default_sender(self):
        """The from address of the settings: the one of a campaign that was made through the API."""
        reads = [r["data"] for path, r in self.seed["reads"].items() if path.startswith("/api/campaigns/")]
        rows = reads or self.seed["rows"]["campaigns"][-1:]
        return rows[0]["from_email"] if rows else ""

    def default_template(self):
        reads = [r["data"] for path, r in self.seed["reads"].items() if path.startswith("/api/campaigns/")]
        rows = reads or self.seed["rows"]["campaigns"][:1]
        return rows[0]["template_id"] if rows else None

    def create_campaign(self, body):
        send_at = self.check_campaign(body)
        row = {"id": self._new_id("campaigns"), "name": body["name"], "subject": body["subject"], "status": "draft",
               "type": body.get("type") or "regular", "content_type": body.get("content_type") or "richtext",
               "body": body.get("body") or "", "send_at": send_at, "started_at": None, "to_send": 0, "sent": 0,
               "template_id": body.get("template_id") or self.default_template(), "tags": body.get("tags") or None,
               "archive": False}
        self.add("campaigns", row, uuid=self._new_uuid(), from_email=body.get("from_email") or self.default_sender(),
                 body_source=None, altbody=None, headers=[], attribs={}, messenger=body.get("messenger") or "email",
                 archive_slug=None, archive_template_id=None, archive_meta={})
        self.link_lists(row, numbers(body["lists"]))
        return self.campaign_answer(row)

    def update_campaign(self, campaign_id, body):
        row = self.campaign(campaign_id)
        if row["status"] in ("running", "finished", "cancelled"):  # GUESS: cancelled was never seen
            raise bad("Cannot update a running or a finished campaign.")
        send_at = self.check_campaign(body)
        row.update(name=body["name"], subject=body["subject"], send_at=send_at)
        row.update((k, body[k]) for k in ("type", "content_type", "body") if body.get(k))
        self.touch("campaigns", row)
        list_ids = numbers(body["lists"])
        # SQL: list_id != ALL(...) is not true for NULL, so the links of deleted lists stay.
        self.drop("campaign_lists", lambda r: r["campaign_id"] != row["id"] or r["list_id"] is None or r["list_id"] in list_ids)
        self.link_lists(row, list_ids)
        return self.campaign_answer(row)

    def set_campaign_status(self, campaign_id, body):
        row, status = self.campaign(campaign_id), body.get("status")
        now = row["status"]
        if status == "draft" and now != "scheduled":
            raise bad("Only scheduled campaigns can be saved as drafts.")
        if status == "scheduled":
            if not row["send_at"]:
                raise bad("Campaign needs a date to be scheduled.")
            if now not in ("draft", "paused"):
                raise bad("Only draft or paused campaigns can be scheduled.")
        if status == "paused" and now != "running":
            raise bad("Only active campaigns can be paused.")
        if status == "cancelled" and now not in ("running", "paused"):
            raise bad("Only active campaigns can be cancelled.")
        row["status"] = status
        self.touch("campaigns", row)
        return self.campaign_answer(row)

    def delete_campaign(self, campaign_id, body):
        row = self.campaign(campaign_id)
        self.drop("campaigns", lambda r: r["id"] != row["id"])
        self.drop("campaign_lists", lambda r: r["campaign_id"] != row["id"])
        return {"data": True}

    def get_campaign(self, campaign_id, body):
        return self.campaign_answer(self.campaign(campaign_id))

    # -- lists ---------------------------------------------------------------
    def list_row(self, list_id):
        row = self._get("lists", id=number(list_id))
        if row is None:
            raise bad("List not found")
        return row

    def create_list(self, body):
        if not body.get("name"):
            raise bad("Invalid name")
        row = {"id": self._new_id("lists"), "name": body["name"], "type": body.get("type") or "private",
               "optin": body.get("optin") or "single", "status": "active", "tags": body.get("tags") or None,
               "description": body.get("description") or ""}
        self.add("lists", row, uuid=self._new_uuid())
        return self.list_answer(row)

    def update_list(self, list_id, body):
        if not body.get("name"):
            raise bad("Invalid name")
        row = self.list_row(list_id)
        row.update(name=body["name"], tags=body.get("tags") or None)  # tags that are not sent are lost
        row.update((k, body[k]) for k in ("type", "optin", "description") if body.get(k))
        self.touch("lists", row)
        for link in self._all("campaign_lists", list_id=row["id"]):
            link["list_name"] = row["name"]
        return self.list_answer(row)

    def delete_list(self, list_id, body):
        gone = number(list_id)
        self.drop("lists", lambda r: r["id"] != gone)
        self.drop("subscriber_lists", lambda r: r["list_id"] != gone)
        for link in self._all("campaign_lists", list_id=gone):
            link["list_id"] = None
            self.move_last(link)  # the database writes the changed row again at the end
        return {"data": True}

    def get_list(self, list_id, body):
        return self.list_answer(self.list_row(list_id))

    # -- subscribers -----------------------------------------------------------
    def check_email(self, body):
        email = str(body.get("email") or "")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+", email):
            raise bad("Invalid email.")
        return email

    def subscribe(self, subscriber_id, list_id, status):
        self.add("subscriber_lists", {"subscriber_id": subscriber_id, "list_id": list_id, "status": status}, meta={})

    def set_subscription(self, sub, status):
        sub["status"] = status
        self.touch("subscriber_lists", sub)

    def create_subscriber(self, body):
        email = self.check_email(body)
        new_id = self._new_id("subscribers")
        if self._get("subscribers", email=email):
            raise bad("E-mail already exists.", 409)
        row = {"id": new_id, "email": email, "name": body.get("name") or "", "status": body.get("status") or "enabled",
               "attribs": body.get("attribs") or None}
        self.add("subscribers", row, uuid=self._new_uuid())
        wanted = numbers(body.get("lists"))
        for target in [r for r in self.state["lists"] if r["id"] in wanted]:
            self.subscribe(new_id, target["id"], "unsubscribed" if row["status"] == "blocklisted" else "unconfirmed")
        return self.subscriber_answer(row)

    def update_subscriber(self, subscriber_id, body):
        email, row = self.check_email(body), self._get("subscribers", id=number(subscriber_id))
        other = self._get("subscribers", email=email)
        wanted = numbers(body.get("lists"))
        found = [r["id"] for r in self.state["lists"] if r["id"] in wanted]
        blocked = body.get("status") == "blocklisted"
        status = "unsubscribed" if blocked else "unconfirmed"
        if row is None:
            # One SQL statement: the UPDATE finds nobody, then the INSERT of the subscriptions has no subscriber.
            if found:
                at = moment(self.clock()).strftime("%Y-%m-%d %H:%M:%S.%f").rstrip("0").rstrip(".") + "+00"
                raise bad('Error updating Subscriber: pq: null value in column "subscriber_id" of relation "subscriber_lists" '
                          f"violates not-null constraint. Failing row contains (null, {found[0]}, {{}}, {status}, {at}, {at}).", 500)
            # Nothing was changed, and the answer is looked up by email: it can be another subscriber.
            if other is None:
                raise bad(f"Subscriber (0: {email}) not found")
            return self.subscriber_answer(other)
        if other and other is not row:
            raise bad('Error updating Subscriber: pq: duplicate key value violates unique constraint "subscribers_email_key". '
                      f"Key (email)=({email}) already exists.", 500)
        row.update(email=email, attribs=body.get("attribs") or {})
        row.update((k, body[k]) for k in ("name", "status") if body.get(k))
        self.touch("subscribers", row)
        self.drop("subscriber_lists", lambda r: r["subscriber_id"] != row["id"] or r["list_id"] in found)
        for list_id in found:
            sub = self._get("subscriber_lists", subscriber_id=row["id"], list_id=list_id)
            if sub is None:
                self.subscribe(row["id"], list_id, status)
            elif blocked:
                self.set_subscription(sub, status)
        return self.subscriber_answer(row)

    def change_subscriptions(self, body):
        ids, list_ids, action = numbers(body.get("ids")), numbers(body.get("target_list_ids")), body.get("action")
        if not ids:
            raise bad("No IDs given.")
        if not list_ids:
            raise bad("No lists given.")
        if action not in ("add", "remove", "unsubscribe"):
            raise bad("Invalid action.")  # GUESS
        if action == "add":
            for subscriber_id in ids:
                for list_id in list_ids:
                    self.add_subscription(subscriber_id, list_id, body.get("status") or "unconfirmed")
        elif action == "remove":
            self.drop("subscriber_lists", lambda r: r["subscriber_id"] not in ids or r["list_id"] not in list_ids)
        else:
            for sub in self.state["subscriber_lists"]:
                if sub["subscriber_id"] in ids and sub["list_id"] in list_ids:
                    self.set_subscription(sub, "unsubscribed")
        return {"data": True}

    def add_subscription(self, subscriber_id, list_id, status):
        sub = self._get("subscriber_lists", subscriber_id=subscriber_id, list_id=list_id)
        if sub:
            self.set_subscription(sub, status)
            return
        for table, column, value in (("subscribers", "subscriber_id", subscriber_id), ("lists", "list_id", list_id)):
            if self._get(table, id=value) is None:  # GUESS: the subscriber is checked first when both are unknown
                raise bad('Error updating Subscribers: pq: insert or update on table "subscriber_lists" violates foreign key '
                          f'constraint "subscriber_lists_{column}_fkey"', 500)
        self.subscribe(subscriber_id, list_id, status)

    def blocklist_subscriber(self, subscriber_id, body):
        row = self._get("subscribers", id=number(subscriber_id))
        if row:
            row["status"] = "blocklisted"
            self.touch("subscribers", row)
            for sub in self._all("subscriber_lists", subscriber_id=row["id"]):
                self.set_subscription(sub, "unsubscribed")
        return {"data": True}

    def delete_subscriber(self, subscriber_id, body):
        gone = number(subscriber_id)
        self.drop("subscribers", lambda r: r["id"] != gone)
        self.drop("subscriber_lists", lambda r: r["subscriber_id"] != gone)
        return {"data": True}

    def get_subscriber(self, subscriber_id, body):
        row = self._get("subscribers", id=number(subscriber_id))
        if row is None:
            raise bad(f"Subscriber ({number(subscriber_id)}: ) not found")
        return self.subscriber_answer(row)
