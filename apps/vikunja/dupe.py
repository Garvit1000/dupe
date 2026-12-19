from datetime import datetime, timedelta

from dupe.plain import copy_plain
from dupe.replica.runtime import Rejected, Replica, Reply

INVERSE = {"subtask": "parenttask", "parenttask": "subtask", "related": "related", "duplicateof": "duplicates",
           "duplicates": "duplicateof", "blocking": "blocked", "blocked": "blocking", "precedes": "follows",
           "follows": "precedes", "copiedfrom": "copiedto", "copiedto": "copiedfrom"}  # GUESS: kinds never seen in use
MAX_POSITION = 2.0 ** 32


class Refused(Rejected):
    """A refusal whose answer has more fields than code and message."""

    def __init__(self, status, code, message, **extra):
        super().__init__(status, code, message)
        self.extra = extra


def no_project():
    return Refused(404, 3001, "This project does not exist.")


def no_task():
    return Refused(404, 4002, "This task does not exist")


def archived():
    return Refused(412, 3008, "This project is archived. Editing or creating new tasks is not possible.")


def invalid(field):
    return Refused(412, 2002, "Invalid Data", invalid_fields=[field + ": non zero value required"])


def number(value):
    """Go writes a whole float without a fraction."""
    return int(value) if value == int(value) else value


class Dupe(Replica):
    app_name = "vikunja"
    uses_facts = True

    def routes(self):
        t, p = "/api/v1/tasks/{task}", "/api/v1/projects"
        return [
            ("PUT", p + "/{project}/tasks", self.create_task),
            ("POST", t, self.update_task),
            ("DELETE", t, self.delete_task),
            ("GET", t, self.get_task),
            ("PUT", t + "/labels", self.add_label),
            ("DELETE", t + "/labels/{label}", self.remove_label),
            ("PUT", t + "/assignees", self.assign),
            ("DELETE", t + "/assignees/{user}", self.unassign),
            ("PUT", t + "/relations", self.relate),
            ("DELETE", t + "/relations/{kind}/{other}", self.unrelate),
            ("PUT", t + "/comments", self.comment),
            ("PUT", p, self.create_project),
            ("POST", p + "/{project}", self.update_project),
            ("DELETE", p + "/{project}", self.delete_project),
            ("GET", p + "/{project}", self.get_project),
        ]

    def on_reset(self, templates):
        reads = list(self.seed["reads"].values())
        projects = [r for r in reads if "views" in r]
        tasks = [r for r in reads if "views" not in r]
        rows = self.seed["rows"]
        self.zero = tasks[0]["start_date"]  # how the app writes an empty date: no task of a store has a start date
        self.me = copy_plain(tasks[0]["created_by"])
        self.users = sorted({r["owner_id"] for r in rows["projects"]})
        self.owners = {r["id"]: r["owner_id"] for r in rows["projects"]}
        facts = self.seed["facts"]
        self.labels = {d["id"]: d for d in facts["labels"]}
        self.shared, self.people = {}, {self.me["id"]: self.me}
        for project_id, users in facts["shared_with"].items():
            self.shared[int(project_id)] = {u["id"] for u in users}
            for u in users:
                self.people[u["id"]] = {k: v for k, v in u.items() if k != "permission"}
        # An assignee is subscribed to the task like its creator, and that uses up a subscription number too.
        subscribed = {(r["id"], self.me["id"]) for r in rows["tasks"]}
        subscribed |= {(r["task_id"], r["user_id"]) for r in rows["task_assignees"]}
        last_task = max(tasks, key=lambda r: r["id"])
        gaps = last_task["subscription"]["id"] - last_task["id"]
        pending = max(0, len(subscribed) - len(rows["tasks"]) - gaps)
        views = [v for r in projects for v in r["views"]]
        self.hidden.update(
            position={str(r["id"]): r["position"] for r in rows["projects"]},
            views={str(r["id"]): r["views"] for r in projects},
            subscription={str(r["id"]): r["subscription"]["id"] for r in tasks},
            view=max(v["id"] for v in views), bucket=max(max(v["default_bucket_id"], v["done_bucket_id"]) for v in views),
            last_subscription=last_task["subscription"]["id"] + pending, subscribed=[list(x) for x in sorted(subscribed)])
        # Every user got an inbox and then a saved filter "open tasks assigned to me", each with 4 views and 3 buckets.
        # They were made before the projects of the store, so their numbers follow from the first project's.
        first = min(projects, key=lambda r: r["views"][0]["id"])["views"]
        per_views = (first[0]["id"] - 1) // len(self.users) // 2
        per_buckets = (first[-1]["default_bucket_id"] - 1) // len(self.users) // 2
        self.filters = {u: (per_views * 2 * (i + 1), per_buckets * (2 * i + 1) + 1) for i, u in enumerate(self.users)}

    def stamp(self, value):
        return value[:19] + "Z" if value else self.zero

    def error_body(self, e):
        body = super().error_body(e)
        if isinstance(e, Refused):
            body.update(e.extra)
        return body

    # -- access ------------------------------------------------------------
    def in_trash(self, what, row, **extra):
        by = {"deleted_at": self.stamp(row["deleted_at"]), "deleted_by": copy_plain(self.me), "can_restore": True}
        if what == "project":
            parent = self._get("projects", id=row["parent_project_id"])
            by["can_restore"] = not (parent and (parent["is_archived"] or parent["deleted_at"]))  # GUESS: parent in the trash
            return Refused(404, 3018, "This project is in the trash. Restore it first.",
                           details={"id": row["id"], **by, "can_restore_root": False})
        return Refused(404, 4040, "This task is in the trash.",
                       details={"id": row["id"], "project_id": row["project_id"], **by,
                                "can_restore": not self._get("projects", id=row["project_id"])["is_archived"]})

    def live_project(self, project_id, write=True):
        project = self._get("projects", id=project_id)
        if project is None or project["deleted_at"]:
            raise no_project()
        if write and project["is_archived"]:
            raise archived()
        return project

    def task_for(self, task_id, write=True, target=None):
        """Finds the task (not in the trash), then asks for its project. A move asks for the new project in between."""
        task = self._get("tasks", id=int(task_id))
        if task is None:
            raise no_task()
        project = self._get("projects", id=task["project_id"])
        if project["deleted_at"] and (task["deleted_at"] or not write):
            raise self.in_trash("project", project)
        if task["deleted_at"]:
            raise self.in_trash("task", task)
        if target and target != task["project_id"]:
            self.live_project(target)
        self.live_project(task["project_id"], write)
        return task

    def task_to_assign(self, task_id):
        """Assignees ask for the project first, and only then look at the task."""
        task = self._get("tasks", id=int(task_id))
        if task is None or self._get("projects", id=task["project_id"])["deleted_at"]:
            raise no_project()
        return self.task_for(task_id)

    def has_access(self, user, project_id):
        while project_id:
            if self.owners.get(project_id) == user or user in self.shared.get(project_id, ()):
                return True
            project_id = self._get("projects", id=project_id)["parent_project_id"]
        return False

    # -- answers -----------------------------------------------------------
    def task_base(self, task):
        done_at, due = self.stamp(task["done_at"]), self.stamp(task["due_date"])
        return {"id": task["id"], "title": task["title"], "description": "", "project_id": task["project_id"],
                "done": task["done"], "done_at": done_at, "due_date": due, "reminders": None,
                "repeat_after": task["repeat_after"], "repeat_mode": 0, "priority": task["priority"], "start_date": self.zero,
                "end_date": self.zero, "assignees": None, "labels": None, "hex_color": "",
                "percent_done": number(task["percent_done"]), "identifier": "", "index": task["index"],
                "related_tasks": None, "attachments": None, "cover_image_attachment_id": 0, "is_favorite": False,
                "created": self.stamp(self._now()), "updated": self.stamp(self._now()), "bucket_id": 0, "position": 0,
                "reactions": None, "created_by": None}

    def subscribe(self, task_id, user_id):
        if [task_id, user_id] not in self.hidden["subscribed"]:
            self.hidden["subscribed"].append([task_id, user_id])
            self.hidden["last_subscription"] += 1
            if user_id == self.me["id"]:
                self.hidden["subscription"][str(task_id)] = self.hidden["last_subscription"]

    def project_answer(self, project):
        key, now = str(project["id"]), self.stamp(self._now())
        return {"id": project["id"], "title": project["title"], "description": "", "identifier": "", "hex_color": "",
                "parent_project_id": project["parent_project_id"] or 0, "owner": copy_plain(self.me),
                "is_archived": project["is_archived"], "background_information": None, "background_blur_hash": "",
                "is_favorite": False, "position": number(self.hidden["position"][key]),
                "views": copy_plain(self.hidden["views"][key]), "max_permission": None, "is_shared": False,
                "created": now, "updated": now}

    # -- tasks -------------------------------------------------------------
    def kanban(self, project_id):
        return self.hidden["views"][str(project_id)][-1]

    def next_index(self, project_id):
        return max([r["index"] for r in self._all("tasks", project_id=project_id)], default=0) + 1

    def put_in_bucket(self, task, view_id, bucket_id):
        row = self._get("task_buckets", task_id=task["id"], project_view_id=view_id)
        if row is None:
            self._insert("task_buckets", {"bucket_id": bucket_id, "task_id": task["id"], "project_view_id": view_id})
        else:
            row["bucket_id"] = bucket_id

    def drop(self, table, **match):
        gone = self._all(table, **match)
        self.state[table] = [r for r in self.state[table] if r not in gone]
        return bool(gone)

    def create_task(self, project_id, body):
        project = self.live_project(int(project_id))
        if not body.get("title"):
            raise Refused(400, 4001, "You must provide at least a task title.")
        task = {"id": self._new_id("tasks"), "title": body["title"], "project_id": project["id"], "done": False,
                "done_at": None, "due_date": None, "repeat_after": 0, "priority": int(body.get("priority") or 0),
                "percent_done": 0.0, "index": self.next_index(project["id"]), "deleted_at": None}
        self._insert("tasks", task)
        view = self.kanban(project["id"])
        self.put_in_bucket(task, view["id"], view["default_bucket_id"])
        self.subscribe(task["id"], self.me["id"])
        return Reply(201, {**self.task_base(task), "assignees": [], "identifier": "#" + str(task["index"]),
                           "created_by": copy_plain(self.me)})

    def update_task(self, task_id, body):
        target = int(body.get("project_id") or 0)
        task = self.task_for(task_id, target=target)
        target = target or task["project_id"]
        # Only the title and the project survive when the request does not name them; every other column is overwritten.
        was_done, done, shown_done_at = task["done"], bool(body.get("done")), None
        repeat, due = task["repeat_after"], task["due_date"]
        task.update(title=body.get("title") or task["title"], priority=int(body.get("priority") or 0),
                    percent_done=float(body.get("percent_done") or 0), done=done, due_date=None, repeat_after=0)
        if done and not was_done:
            shown_done_at = task["done_at"] = self._now()[:19]
            if repeat:  # a repeating task opens again at its next date
                task["done"] = False
                if due:
                    now, at = datetime.fromisoformat(self._now()[:19]), datetime.fromisoformat(due[:19])
                    at += timedelta(seconds=repeat)
                    while at <= now:
                        at += timedelta(seconds=repeat)
                    task["due_date"] = at.isoformat()
        elif was_done and not done:
            task["done_at"] = None
        had_assignees = self.drop("task_assignees", task_id=task["id"])
        view = self.kanban(target)
        bucket = view["done_bucket_id"] if task["done"] else view["default_bucket_id"]
        if target != task["project_id"]:
            task["index"], task["project_id"] = self.next_index(target), target
            self.drop("task_buckets", task_id=task["id"])
            self.put_in_bucket(task, view["id"], bucket)
        elif task["done"] != was_done:
            self.put_in_bucket(task, view["id"], bucket)
        return {**self.task_base(task), "assignees": None if had_assignees else [], "created": self.zero,
                "done_at": self.stamp(shown_done_at)}

    def delete_task(self, task_id, body):
        task = self.task_for(task_id)
        task["deleted_at"] = self._now()[:19]
        self.drop("task_buckets", task_id=task["id"])
        return self.deleted()

    def deleted(self):
        return {"message": "Successfully deleted."}

    def get_task(self, task_id, body):
        task = self.task_for(task_id, write=False)
        related = {}
        for r in self._all("task_relations", task_id=task["id"]):
            other = self._get("tasks", id=r["other_task_id"])
            if not other["deleted_at"]:  # GUESS: tasks in the trash are left out
                related.setdefault(r["relation_kind"], []).append(self.task_base(other))
        # Both lists come in the order of the users and of the labels, not in the order they were added.
        people = [copy_plain(self.people[i]) for i in sorted(r["user_id"] for r in self._all("task_assignees", task_id=task["id"]))]
        labels = [copy_plain(self.labels[i]) for i in sorted(r["label_id"] for r in self._all("label_tasks", task_id=task["id"]))]
        return {**self.task_base(task), "assignees": people or None, "labels": labels or None,
                "identifier": "#" + str(task["index"]), "related_tasks": related, "created_by": copy_plain(self.me),
                "subscription": {"id": self.hidden["subscription"][str(task["id"])], "entity": "task",
                                 "entity_id": task["id"], "created": self.stamp(self._now())}}

    # -- labels, assignees, comments, relations ------------------------------
    def add_label(self, task_id, body):
        label = int(body.get("label_id") or 0)
        if label not in self.labels:
            raise Refused(404, 8002, "This label does not exist.")
        task = self.task_for(task_id)
        if self._get("label_tasks", task_id=task["id"], label_id=label):
            raise Refused(400, 8001, "This label already exists on the task.")
        self._insert("label_tasks", {"id": self._new_id("label_tasks"), "task_id": task["id"], "label_id": label})
        return Reply(201, {"label_id": label, "created": self.stamp(self._now())})

    def remove_label(self, task_id, label_id, body):
        task = self.task_for(task_id)
        if not self.drop("label_tasks", task_id=task["id"], label_id=int(label_id)):
            raise Refused(403, 0, "Forbidden")
        return self.deleted()

    def assign(self, task_id, body):
        task, user = self.task_to_assign(task_id), int(body.get("user_id") or 0)
        if user not in self.users:
            raise Refused(404, 1005, "The user does not exist.")
        if self._get("task_assignees", task_id=task["id"], user_id=user):
            raise Refused(400, 4021, "This user is already assigned to that task.")
        if not self.has_access(user, task["project_id"]):
            raise Refused(403, 7003, "This user does not have access to the project.")
        self._insert("task_assignees", {"id": self._new_id("task_assignees"), "task_id": task["id"], "user_id": user})
        self.subscribe(task["id"], user)
        view, bucket = self.filters[user]
        if not task["done"] and not self._get("task_buckets", task_id=task["id"], project_view_id=view):
            self.put_in_bucket(task, view, bucket)
        return Reply(201, {"user_id": user, "created": self.zero})

    def unassign(self, task_id, user_id, body):
        task = self.task_to_assign(task_id)
        self.drop("task_assignees", task_id=task["id"], user_id=int(user_id))
        return self.deleted()

    def comment(self, task_id, body):
        if not body.get("comment"):
            raise invalid("comment")
        task = self.task_for(task_id)
        row = {"id": self._new_id("task_comments"), "comment": body["comment"], "task_id": task["id"],
               "author_id": self.me["id"]}
        self._insert("task_comments", row)
        now = self.stamp(self._now())
        return Reply(201, {"id": row["id"], "comment": row["comment"], "author": copy_plain(self.me), "reactions": None,
                           "created": now, "updated": now})

    def reaches(self, start, goal, kind):
        seen, todo = set(), [start]
        while todo:
            at = todo.pop()
            if at == goal:
                return True
            if at not in seen:
                seen.add(at)
                todo += [r["other_task_id"] for r in self._all("task_relations", task_id=at, relation_kind=kind)]
        return False

    def relate(self, task_id, body):
        kind = body.get("relation_kind")
        if kind not in INVERSE:
            raise Refused(400, 4007, "The task relation is invalid.")
        task = self.task_for(task_id)
        other = self.task_for(body.get("other_task_id") or 0, write=False)
        if task is other:
            raise Refused(400, 4010, "You cannot relate a task with itself")
        if self._get("task_relations", task_id=task["id"], other_task_id=other["id"], relation_kind=kind):
            raise Refused(409, 4008, "The task relation already exists.")
        if kind in ("subtask", "parenttask") and self.reaches(other["id"], task["id"], kind):
            raise Refused(409, 4023, "This task relation would create a cycle.")
        for a, b, k in ((task, other, kind), (other, task, INVERSE[kind])):
            self._insert("task_relations", {"id": self._new_id("task_relations"), "task_id": a["id"],
                                            "other_task_id": b["id"], "relation_kind": k})
        return Reply(201, {"task_id": task["id"], "other_task_id": other["id"], "relation_kind": kind,
                           "created_by": copy_plain(self.me), "created": self.stamp(self._now())})

    def unrelate(self, task_id, kind, other_id, body):
        task = self.task_for(task_id)
        other = self.task_for(other_id, write=False)
        if not self.drop("task_relations", task_id=task["id"], other_task_id=other["id"], relation_kind=kind):
            raise Refused(404, 4009, "The task relation does not exist.")
        self.drop("task_relations", task_id=other["id"], other_task_id=task["id"], relation_kind=INVERSE.get(kind))
        return self.deleted()

    # -- projects ------------------------------------------------------------
    def below(self, project_id):
        for child in self._all("projects", parent_project_id=project_id, deleted_at=None):
            yield child
            yield from self.below(child["id"])

    def create_project(self, body):
        if not body.get("title"):
            raise invalid("title")
        parent = int(body.get("parent_project_id") or 0) or None
        if parent:
            self.live_project(parent)
        project = {"id": self._new_id("projects"), "title": body["title"], "parent_project_id": parent,
                   "is_archived": False, "deleted_at": None}
        self._insert("projects", project)
        key, h, now = str(project["id"]), self.hidden, self.stamp(self._now())
        views = copy_plain(min(h["views"].items(), key=lambda kv: int(kv[0]))[1])  # the same four views for every project
        for v in views:
            h["view"] += 1
            v.update(id=h["view"], project_id=project["id"], created=now, updated=now)
            if v["default_bucket_id"]:
                v.update(default_bucket_id=h["bucket"] + 1, done_bucket_id=h["bucket"] + 3)
                h["bucket"] += 3
        h["views"][key] = views
        h["position"][key] = project["id"] * 65536
        self.owners[project["id"]] = self.me["id"]
        return Reply(201, {**self.project_answer(project), "owner": {**copy_plain(self.me), "created": self.zero, "updated": self.zero}})

    def update_project(self, project_id, body):
        wanted = bool(body.get("is_archived"))
        project = self.live_project(int(project_id), write=wanted)
        changed, parent = project["is_archived"] != wanted, self._get("projects", id=project["parent_project_id"])
        if changed and not wanted and parent and parent["is_archived"]:
            raise Refused(412, 3016, "The parent project is archived. Un-archive the parent project first.")
        project.update(title=body.get("title") or project["title"], is_archived=wanted)
        if changed:  # GUESS: children archived on their own stay so when only the title changes
            for child in self.below(project["id"]):
                child["is_archived"] = wanted
        # The request names no position, so it becomes 0 and all projects next to it are spread out again.
        position = self.hidden["position"]
        position[str(project["id"])] = 0
        near = [p for p in self._all("projects", parent_project_id=project["parent_project_id"], deleted_at=None)
                if self.owners.get(p["id"]) == self.me["id"]]
        near.sort(key=lambda p: (position[str(p["id"])], p["id"]))
        for i, p in enumerate(near):
            position[str(p["id"])] = MAX_POSITION / len(near) * (i + 1)
        return self.project_answer(project)

    def delete_project(self, project_id, body):
        project = self.live_project(int(project_id), write=False)
        for p in [project, *self.below(project["id"])]:
            p["deleted_at"] = self._now()[:19]
        return self.deleted()

    def get_project(self, project_id, body):
        project = self._get("projects", id=int(project_id))
        if project is not None and project["deleted_at"]:
            raise self.in_trash("project", project)
        return self.project_answer(self.live_project(int(project_id), write=False))
