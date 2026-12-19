"""One build: check (what the writer sees) and submit (what decides)."""

from __future__ import annotations

import json
import pickle
import shutil
import time
from pathlib import Path
from typing import Any

from dupe.app import load_app
from dupe.build.feedback import render
from dupe.build.judge import Test, Verdict, gate, judge, load_tests
from dupe.build.lint import lint
from dupe.conform.evaluate import load_replica_class


class Build:
    def __init__(self, run: Path) -> None:
        self.run, self.private = run, run / "private"
        self.file = run / "workspace" / "dupe.py"
        self.config: dict[str, Any] = json.loads((self.private / "build.json").read_text())
        self.app = load_app(self.config["app"])

    def tests(self, which: str) -> list[Test]:
        files = [Path(p) for p in self.config[which]]
        cache = Path("/tmp") / f"dupe-tests-{self.run.name}-{which}.pickle"
        if cache.is_file() and all(cache.stat().st_mtime > f.stat().st_mtime for f in files):
            return pickle.loads(cache.read_bytes())
        tests = load_tests(files)
        cache.write_bytes(pickle.dumps(tests))
        return tests

    def problems(self, file: Path | None = None) -> list[str]:
        return lint((file or self.file).read_text(encoding="utf-8"), self.app, self.config["stores"])

    def verdict(self, which: str, file: Path | None = None) -> Verdict:
        return judge(load_replica_class(file or self.file), self.tests(which))

    def check(self, limit: int = 8) -> str:
        """For the writer: known tests only."""
        bad = self.problems()
        if bad:
            return "dupe.py is not allowed to run yet:\n" + "\n".join(f"- {b}" for b in bad[:20]) + "\n"
        try:
            return render(self.verdict("train"), limit)
        except Exception as e:  # the file cannot even be loaded
            return f"dupe.py cannot be loaded: {type(e).__name__}: {e}\n"

    @property
    def best(self) -> Path | None:
        n = self.config["accepted"]
        return self.private / f"accepted_{n}.py" if n else None

    def submit(self) -> dict[str, Any]:
        """Decide whether the current file becomes the next accepted version. Writes the history; reveals no hidden test."""
        bad = self.problems()
        if bad:
            return {"accepted": False, "reasons": bad}
        t0 = time.time()
        new, hidden = self.verdict("train"), self.verdict("check")
        old = self.verdict("train", self.best) if self.best else None
        hidden_old = self.verdict("check", self.best) if self.best else None
        reasons = gate(new, old, hidden, hidden_old, self.verdict("train"))
        result = {"accepted": not reasons, "reasons": reasons, "known": new.counts(), "hidden": hidden.counts(),
                  "hidden_rate": round(hidden.rate, 4), "known_rate": round(new.rate, 4), "seconds": round(time.time() - t0)}
        if not reasons:
            self.config["accepted"] += 1
            shutil.copy(self.file, self.private / f"accepted_{self.config['accepted']}.py")
            (self.private / "build.json").write_text(json.dumps(self.config, indent=1) + "\n")
        with (self.private / "history.jsonl").open("a") as f:
            f.write(json.dumps(result) + "\n")
        return result
