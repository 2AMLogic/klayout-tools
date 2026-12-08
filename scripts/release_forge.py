"""`gh api` transport for ``release_ci.py`` (issue #6911).

``release_ci.py`` holds the release policy; this file only talks to GitHub.
Every call raises :class:`ForgeError` instead of returning a sentinel, so a
caller can tell "the answer is no" (an empty issue list) from "I could not find
out" (a 403, a timeout).

Tests substitute a stub with the same methods for :class:`GhForge`.
"""

from __future__ import annotations

import json
import re
import subprocess

_HTTP_STATUS_RE = re.compile(r"\(HTTP (\d{3})\)")


class ForgeError(RuntimeError):
    """A GitHub call failed; ``status`` is the HTTP status when `gh` reported one."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class GhForge:
    """The subset of the GitHub REST API the release workflow uses, via `gh api`."""

    def __init__(self, repo: str, *, gh: str = "gh", timeout: int = 90) -> None:
        self.repo = repo
        self.gh = gh
        self.timeout = timeout

    def _gh(self, *args: str) -> str:
        try:
            proc = subprocess.run(
                [self.gh, *args],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ForgeError(f"gh could not run: {exc}") from exc
        if proc.returncode != 0:
            text = (
                proc.stderr or proc.stdout
            ).strip() or f"gh exited {proc.returncode}"
            match = _HTTP_STATUS_RE.search(text)
            raise ForgeError(text, int(match.group(1)) if match else None)
        return proc.stdout

    def _api(self, path: str, *fields: str, method: str = "GET") -> object:
        args = ["api", "--method", method, f"repos/{self.repo}/{path}"]
        for field in fields:
            args += ["-f", field]  # -f is a literal string; -F would expand @file
        try:
            return json.loads(self._gh(*args) or "null")
        except json.JSONDecodeError as exc:
            raise ForgeError(f"unparseable response for {path}: {exc}") from exc

    def open_issues(self) -> list[dict]:
        """Open issues (not PRs) as ``{number, title}`` dicts, every page."""
        out = self._gh(
            "api",
            "--paginate",
            f"repos/{self.repo}/issues?state=open&per_page=100",
            "--jq",
            ".[] | select(.pull_request == null) | {number, title}",
        )
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    def create_issue(self, title: str, body: str) -> dict:
        data = self._api("issues", f"title={title}", f"body={body}", method="POST")
        return data if isinstance(data, dict) else {}

    def update_issue(self, number: int, title: str, body: str) -> dict:
        data = self._api(
            f"issues/{number}", f"title={title}", f"body={body}", method="PATCH"
        )
        return data if isinstance(data, dict) else {}

    def run_jobs(self, run_id: str) -> list[dict]:
        data = self._api(f"actions/runs/{run_id}/jobs?per_page=100")
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            raise ForgeError("run jobs lookup returned no jobs list")
        return jobs

    def job_log(self, job_id: int) -> str:
        # Raw logs carry terminal escapes, which `gh api` refuses to print
        # unless told to; the caller strips them before the text is reused.
        return self._gh(
            "api",
            "--allow-escape-sequences",
            f"repos/{self.repo}/actions/jobs/{job_id}/logs",
        )
