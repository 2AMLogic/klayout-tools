"""Shared fixtures for the release-workflow reporter tests (issue #6911).

``StubForge`` implements the methods ``scripts/release_forge.GhForge`` exposes
to the failure reporter, over in-memory state, so the reporting policy runs
without a network. Failures are injected by setting an attribute to a
``ForgeError``.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"


def load_release_ci():
    """Import scripts/release_ci.py (it adds scripts/ to sys.path itself)."""
    spec = importlib.util.spec_from_file_location(
        "release_ci_under_test", SCRIPTS / "release_ci.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rc = load_release_ci()
ForgeError = rc.ForgeError


class StubForge:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.issues: list[dict] = []
        self.issue_write_error: ForgeError | None = None
        self.jobs: list[dict] | ForgeError = []
        self.logs: dict[int, str] = {}
        self.log_error: ForgeError | None = None
        self._next_issue = 100

    # -- issues
    def open_issues(self) -> list[dict]:
        self.calls.append("open_issues")
        return [
            {"number": i["number"], "title": i["title"]}
            for i in self.issues
            if i["state"] == "open"
        ]

    def create_issue(self, title: str, body: str) -> dict:
        self.calls.append("create_issue")
        if self.issue_write_error:
            raise self.issue_write_error
        issue = {"number": self._next_issue, "title": title, "body": body}
        self._next_issue += 1
        self.issues.append({**issue, "state": "open"})
        return issue

    def update_issue(self, number: int, title: str, body: str) -> dict:
        self.calls.append(f"update_issue:{number}")
        if self.issue_write_error:
            raise self.issue_write_error
        issue = next(i for i in self.issues if i["number"] == number)
        issue.update(title=title, body=body)
        return issue

    # -- workflow run
    def run_jobs(self, run_id: str) -> list[dict]:
        self.calls.append(f"run_jobs:{run_id}")
        if isinstance(self.jobs, ForgeError):
            raise self.jobs
        return self.jobs

    def job_log(self, job_id: int) -> str:
        self.calls.append(f"job_log:{job_id}")
        if self.log_error:
            raise self.log_error
        return self.logs[job_id]

    def open_trackers(self) -> list[dict]:
        return [
            i
            for i in self.issues
            if i["state"] == "open" and i["title"].startswith(rc.BLOCKED)
        ]
