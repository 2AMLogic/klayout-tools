"""A scripted fake `gh` for running `scripts/ci_merge_queue_cleanup.py`.

The cleanup's tests never touch the Actions API: they put this `gh` on
`PATH` with a JSON *script* of responses (`FAKE_GH_SCRIPT`) and run the real
script. Every invocation appends its argv to `CALL_LOG` and consumes the
next scripted response; a call the script did not foresee fails (exit 9), so
an extra or out-of-order request fails the test as surely as a missing one.
That is what lets a test pin the exact sequence of a pass -- queue read, two
run listings, the recheck, then one cancel per confirmed obsolete run.

The builders speak the forge's shapes: `queue()` is one GraphQL page of the
merge queue, `run()` one Actions run, `listing()` one REST page of runs.

Shared by `tests/test_ci_merge_queue_cleanup.py` and
`tests/test_ci_merge_queue_cleanup_unreadable.py` (issue #11412).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "ci_merge_queue_cleanup.py"

REPO = "owner/name"
A = "a" * 40
B = "b" * 40
OBSOLETE = "c" * 40
LIVE = (A, B)
HOUR_AGO = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime(
    "%Y-%m-%dT%H:%M:%SZ"
)
UNSET = object()
PAGE_INFO = {"hasNextPage": False, "endCursor": None}

FAKE_GH = """\
#!/usr/bin/env python3
import json, os, sys
with open(os.environ["CALL_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
script = json.load(open(os.environ["FAKE_GH_SCRIPT"]))
if not script:
    sys.stderr.write("fake gh: unexpected call, the script is exhausted\\n")
    sys.exit(9)
step = script.pop(0)
json.dump(script, open(os.environ["FAKE_GH_SCRIPT"], "w"))
sys.stdout.write(step.get("stdout", ""))
sys.stderr.write(step.get("stderr", ""))
sys.exit(step.get("exit", 0))
"""


def listing_path(status: str, page: int = 1) -> str:
    return (
        f"repos/{REPO}/actions/runs?event=merge_group&status={status}"
        f"&per_page=100&page={page}"
    )


GRAPHQL = ["api", "graphql"]
IN_PROGRESS = ["api", listing_path("in_progress")]
QUEUED = ["api", listing_path("queued")]


def ok(text: str) -> dict:
    """A scripted response: `gh` exits 0 and prints `text`."""
    return {"exit": 0, "stdout": text}


def fails(stderr: str = "gh: Server Error (HTTP 502)") -> dict:
    """A scripted response: `gh` exits 1 with `stderr`."""
    return {"exit": 1, "stderr": stderr}


def queue_page(entries, name: str = REPO) -> str:
    """The GraphQL envelope around whatever the entries object says."""
    return json.dumps(
        {
            "data": {
                "repository": {
                    "nameWithOwner": name,
                    "mergeQueue": {"entries": entries},
                }
            }
        }
    )


def no_queue_object(name: str = REPO) -> str:
    """The queue is ``null``: the branch has no queue, or the read failed in
    a way that looks like one -- the response that must never read as empty."""
    return json.dumps(
        {"data": {"repository": {"nameWithOwner": name, "mergeQueue": None}}}
    )


def queue(
    *heads, total=UNSET, has_next=False, cursor=None, state_of=None, name=REPO
) -> str:
    """One GraphQL page of the queue: an entry per head, ``None`` for an
    entry with no built group (``QUEUED``), anything else ``AWAITING_CHECKS``
    unless ``state_of`` maps a head to another state."""
    nodes = []
    for head in heads:
        state = (state_of or {}).get(head, "AWAITING_CHECKS" if head else "QUEUED")
        nodes.append({"state": state, "headCommit": {"oid": head} if head else None})
    return queue_page(
        {
            "totalCount": len(heads) if total is UNSET else total,
            "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
            "nodes": nodes,
        },
        name=name,
    )


def bare(**entries) -> str:
    """A queue page whose entries object is exactly the given fields."""
    return queue_page({**PAGE_INFO, **entries})


def run(
    run_id: int,
    sha: str,
    *,
    event="merge_group",
    status="in_progress",
    branch="gh-readonly-queue/main/pr-1-abc",
    repo=REPO,
    created=HOUR_AGO,
    name="CI",
    **extra,
) -> dict:
    """One Actions run as the listing returns it."""
    return {
        "id": run_id,
        "event": event,
        "status": status,
        "conclusion": None,
        "head_sha": sha,
        "head_branch": branch,
        "head_repository": {"full_name": repo} if repo else None,
        "name": name,
        "created_at": created,
        "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
        **extra,
    }


def listing(*runs) -> str:
    """One REST page of runs."""
    return json.dumps({"total_count": len(runs), "workflow_runs": list(runs)})


def bare_listing(*runs) -> str:
    """A listing whose run objects are exactly the given fields."""
    return json.dumps({"workflow_runs": list(runs)})


def ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def cancel_of(run_id: int) -> list[str]:
    return ["api", "--method", "POST", f"repos/{REPO}/actions/runs/{run_id}/cancel"]


def kind(call: list[str]) -> list[str]:
    """A call without its GraphQL text, so the queue reads compare equal."""
    return GRAPHQL if call[:2] == GRAPHQL else call


def cancels(made: list[list[str]]) -> list[int]:
    """The run ids the pass asked to cancel, in order."""
    return [
        int(call[-1].split("/")[-2])
        for call in made
        if call[:3] == ["api", "--method", "POST"]
    ]


def run_cleanup(
    tmp_path: Path,
    *responses,
    args=(),
    repo=REPO,
    env=None,
) -> tuple[subprocess.CompletedProcess, list[list[str]]]:
    """Runs the real cleanup script under the fake `gh`; hands back what it
    did and every `gh` call it made."""
    gh = tmp_path / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    calls = tmp_path / "calls"
    script = tmp_path / "script"
    script.write_text(json.dumps(list(responses)))
    # GITHUB_REPOSITORY is a default variable on every runner; only the test
    # that asks for it may see one.
    base = {k: v for k, v in os.environ.items() if k != "GITHUB_REPOSITORY"}
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *(["--repo", repo] if repo else []), *args],
        env={
            **base,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "CALL_LOG": str(calls),
            "FAKE_GH_SCRIPT": str(script),
            "GH_TOKEN": "stub-token",
            **(env or {}),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    made = (
        [json.loads(line) for line in calls.read_text().splitlines()]
        if calls.exists()
        else []
    )
    return result, made
