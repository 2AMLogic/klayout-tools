#!/usr/bin/env python3
"""Cancel Actions runs for merge-queue groups that no longer exist (#11412).

GitHub rebuilds a merge queue's groups whenever the base branch moves or the
queue's composition changes (an entry dequeued, re-pushed or failing), and
the replaced groups' ``merge_group`` runs keep their place in the runner
queue. On 2026-12-27 25 such runs held 64 of about 158 running jobs while
live groups waited more than ten minutes for a runner.

One pass:

1. Read every entry of the queue (GraphQL, paginated). The entries that have
   a built group carry its head commit; that set is the live set.
2. List the repository's ``merge_group`` runs that are ``queued`` or
   ``in_progress`` (REST, paginated, one listing per status).
3. A run is a candidate when its event is ``merge_group``, it was created in
   this repository, its ``head_branch`` is under
   ``gh-readonly-queue/<queue>/`` and its head SHA is not in the live set.
   A run younger than ``--min-age-seconds`` is left alone: a group created
   moments ago cannot be told from an obsolete one by the data available.
4. Re-read the queue immediately before cancelling. Only candidates whose
   head SHA is still absent are cancelled; one that reappeared is preserved.

Fail closed: an API error, a page that cannot be read to the end, a
``totalCount`` that moves between pages, a malformed entry, or a queue object
that is missing (a response that looks empty because of an error) cancels
nothing and exits 3. The next pass tries again. A cancel request that is
refused is reported and leaves exit 1; the run is still a candidate next time.

A cancel stops a run's running jobs at once. ci.yml gates ``Tests (gate)``
and ``CI wall-clock budget`` on ``always()``, so the cancel schedules those
two short jobs and the run concludes ``cancelled`` only once a runner has
taken them (observed 2026-12-27: about three minutes under saturation).
Until then it is still ``queued`` and a later pass requests its cancel again,
which the forge accepts as a no-op; hence the log says ``cancel requested``.

Standard library only. Reads and writes go through ``gh api`` with the
``GH_TOKEN`` the job provides; nothing is retried and no loop polls.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

EXIT_OK = 0
EXIT_CANCEL_REFUSED = 1
EXIT_UNDETERMINED = 3

PAGE_SIZE = 100
MAX_PAGES = 50
ACTIVE_STATUSES = ("in_progress", "queued")
GROUP_REF_PREFIX = "gh-readonly-queue/"
DEFAULT_MIN_AGE_SECONDS = 120

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# An entry that has a built group (AWAITING_CHECKS, MERGEABLE) must carry the
# group's head commit: without it the live set cannot be known. QUEUED,
# UNMERGEABLE and LOCKED entries legitimately have none yet. A state this
# script does not know is treated like one that must have a head.
STATES_WITHOUT_A_BUILT_GROUP = frozenset({"QUEUED", "UNMERGEABLE", "LOCKED"})

QUEUE_QUERY = """
query($owner: String!, $name: String!, $branch: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    mergeQueue(branch: $branch) {
      entries(first: 100, after: $after) {
        totalCount
        pageInfo { hasNextPage endCursor }
        nodes { state headCommit { oid } }
      }
    }
  }
}
"""


class Unreadable(Exception):
    """A snapshot that cannot be trusted; the pass cancels nothing."""


class ApiError(Exception):
    """``gh`` failed: a non-zero exit, a timeout, or no ``gh`` at all."""


class Gh:
    """A counted ``gh api`` caller. Every call is one API request."""

    def __init__(self, timeout: int = 60) -> None:
        self.timeout = timeout
        self.calls = 0

    def _run(self, args: list[str]) -> str:
        self.calls += 1
        try:
            proc = subprocess.run(
                ["gh", *args], capture_output=True, text=True, timeout=self.timeout
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ApiError(f"gh could not run: {exc}") from exc
        if proc.returncode != 0:
            raise ApiError((proc.stderr.strip() or proc.stdout.strip())[:400])
        return proc.stdout

    def get(self, path: str) -> object:
        """One REST GET, parsed. Anything but a JSON document is unreadable."""
        try:
            return json.loads(self._run(["api", path]))
        except ApiError as exc:
            raise Unreadable(f"GET {path}: {exc}") from exc
        except ValueError as exc:
            raise Unreadable(f"GET {path}: not JSON ({exc})") from exc

    def graphql(self, query: str, **variables: str) -> object:
        """One GraphQL query with string variables. The response is parsed
        here; its ``errors`` are judged by the reader that knows the shape."""
        args = ["api", "graphql", "-f", f"query={query}"]
        for name, value in variables.items():
            args += ["-f", f"{name}={value}"]
        try:
            return json.loads(self._run(args))
        except ApiError as exc:
            raise Unreadable(f"graphql: {exc}") from exc
        except ValueError as exc:
            raise Unreadable(f"graphql: not JSON ({exc})") from exc

    def post(self, path: str) -> None:
        """One REST POST. A refusal is the caller's to report, not to retry."""
        self._run(["api", "--method", "POST", path])


def _expect(value: object, ty: type, what: str):
    """``value`` when it is a ``ty``, else the snapshot is unreadable. An
    ``int`` never accepts a bool."""
    if isinstance(value, ty) and not (ty is int and isinstance(value, bool)):
        return value
    raise Unreadable(f"{what} is {value!r}")


def _need(condition: bool, detail: str) -> None:
    """Raise :class:`Unreadable` with ``detail`` unless ``condition`` holds."""
    if not condition:
        raise Unreadable(detail)


def _queue_page(
    payload: object, repo: str
) -> tuple[int, bool, str | None, list[str | None]]:
    """Validate one GraphQL page of the queue for ``repo``.

    Returns ``(totalCount, hasNextPage, endCursor, heads)``; ``heads`` holds
    one item per entry, its head commit OID or ``None`` where the entry has
    no built group. Any other shape, a GraphQL error, a missing queue object,
    a null head where a group must exist, or an unknown state raises
    :class:`Unreadable`. A head commit on an entry of any state is live.
    """
    _need(
        isinstance(payload, dict), f"the GraphQL response is {type(payload).__name__}"
    )
    errors = payload.get("errors")
    _need(not errors, f"GraphQL errors: {json.dumps(errors)[:400]}")
    data = _expect(payload.get("data"), dict, "the GraphQL response's data")
    repository = _expect(data.get("repository"), dict, "the response's repository")
    answered = _expect(repository.get("nameWithOwner"), str, "nameWithOwner").lower()
    _need(
        answered == repo.lower(),
        f"the queue read answered for {answered!r}, not {repo}",
    )
    queue = _expect(
        repository.get("mergeQueue"), dict, f"{repo}'s merge queue for this branch"
    )
    entries = _expect(queue.get("entries"), dict, "the merge queue's entries")
    total = _expect(entries.get("totalCount"), int, "entries.totalCount")
    _need(total >= 0, f"entries.totalCount is {total!r}")
    info = _expect(entries.get("pageInfo"), dict, "entries.pageInfo")
    has_next = _expect(info.get("hasNextPage"), bool, "pageInfo.hasNextPage")
    cursor = info.get("endCursor")
    _need(
        cursor is None or isinstance(cursor, str), f"pageInfo.endCursor is {cursor!r}"
    )
    nodes = _expect(entries.get("nodes"), list, "entries.nodes")
    return total, has_next, cursor, [_entry_head(node) for node in nodes]


def _entry_head(node: object) -> str | None:
    """An entry's head commit OID, ``None`` where its state has no built
    group. An entry in any other state without one cannot be placed, so the
    snapshot is unreadable."""
    record = _expect(node, dict, "an entry")
    state = _expect(record.get("state"), str, "an entry's state")
    commit = record.get("headCommit")
    if commit is None:
        _need(
            state in STATES_WITHOUT_A_BUILT_GROUP,
            f"entry in state {state} has no head commit",
        )
        return None
    head = _expect(commit, dict, f"the {state} entry's headCommit")
    oid = _expect(head.get("oid"), str, f"the {state} entry's head commit")
    _need(bool(SHA_RE.match(oid)), f"the {state} entry's head commit is {oid!r}")
    return oid


def read_queue(gh: Gh, repo: str, branch: str) -> list[str | None]:
    """Every entry's head commit of ``repo``'s merge queue for ``branch``,
    in position order, ``None`` where the entry has no built group. Every
    page must report the same ``totalCount`` and the entries read must add
    up to it, or the snapshot is inconsistent and nothing is read."""
    owner, _, name = repo.partition("/")
    heads: list[str | None] = []
    total: int | None = None
    after: str | None = None
    seen_cursors: set[str] = set()
    for _ in range(MAX_PAGES):
        variables = {"owner": owner, "name": name, "branch": branch}
        if after is not None:
            variables["after"] = after
        page_total, has_next, cursor, page_heads = _queue_page(
            gh.graphql(QUEUE_QUERY, **variables), repo
        )
        if total is None:
            total = page_total
        else:
            _need(
                page_total == total,
                f"totalCount moved from {total} to {page_total} between pages",
            )
        heads.extend(page_heads)
        if not has_next:
            break
        _need(
            bool(cursor) and cursor not in seen_cursors,
            "hasNextPage is true but the cursor did not advance",
        )
        seen_cursors.add(cursor)
        after = cursor
    else:
        raise Unreadable(f"more than {MAX_PAGES} pages of entries")
    _need(len(heads) == total, f"read {len(heads)} entries but totalCount says {total}")
    return heads


def _check_run(run: object, path: str) -> None:
    """A listing entry has the fields the pass decides on. ``head_branch``,
    ``created_at`` and ``head_repository`` may be null: a run whose target
    or age cannot be read is simply never a candidate."""
    record = _expect(run, dict, f"{path}: a run")
    _expect(record.get("id"), int, f"{path}: a run's id")
    for key in ("event", "status", "head_sha"):
        _expect(record.get(key), str, f"{path}: a run's {key}")
    for key in ("head_branch", "created_at"):
        _need(key in record, f"{path}: a run has no {key}")


def _runs_page(payload: object, path: str) -> list[dict]:
    """Validate one page of the runs listing. ``total_count`` is deliberately
    not compared with the page: the forge reports a count that includes runs
    it does not return (11 against 9 on 2026-12-27), so a short page is
    normal and a run it did not list is simply not a candidate this pass."""
    _need(isinstance(payload, dict), f"{path}: the listing is {type(payload).__name__}")
    runs = _expect(payload.get("workflow_runs"), list, f"{path}: workflow_runs")
    for run in runs:
        _check_run(run, path)
    return runs


def read_active_runs(gh: Gh, repo: str) -> list[dict]:
    """Every ``merge_group`` run of ``repo`` that is queued or running, in
    every workflow. Each status listing is read to its first short page."""
    runs: dict[int, dict] = {}
    for status in ACTIVE_STATUSES:
        for page in range(1, MAX_PAGES + 1):
            path = (
                f"repos/{repo}/actions/runs?event=merge_group&status={status}"
                f"&per_page={PAGE_SIZE}&page={page}"
            )
            listed = _runs_page(gh.get(path), path)
            for run in listed:
                runs.setdefault(run["id"], run)
            if len(listed) < PAGE_SIZE:
                break
        else:
            raise Unreadable(f"more than {MAX_PAGES} pages of {status} runs")
    return list(runs.values())


def _created_at(run: dict) -> datetime | None:
    value = run["created_at"]
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # The forge dates runs in UTC; one without an offset is not its format.
    return parsed if parsed.tzinfo is not None else None


def _targets_queue(run: dict, repo: str, branch: str) -> bool:
    """The run was created in ``repo`` by ``merge_group`` for ``branch``'s
    queue. The server-side filters narrow the listing; this is the guard a
    ``pull_request`` or ``push`` run with a matching SHA has to pass."""
    if run["event"] != "merge_group":
        return False
    head_repository = run.get("head_repository")
    if not isinstance(head_repository, dict):
        return False
    if str(head_repository.get("full_name", "")).lower() != repo.lower():
        return False
    head_branch = run["head_branch"]
    return isinstance(head_branch, str) and head_branch.startswith(
        f"{GROUP_REF_PREFIX}{branch}/"
    )


def split_candidates(
    runs: list[dict],
    live: set[str],
    repo: str,
    branch: str,
    min_age: int,
    now: datetime,
) -> tuple[list[dict], int]:
    """``(candidates, deferred)``: the runs whose group is not in ``live``
    and that are old enough to judge, and how many were left as too young."""
    candidates = []
    deferred = 0
    for run in runs:
        if not _targets_queue(run, repo, branch) or run["head_sha"] in live:
            continue
        created = _created_at(run)
        if created is None or now < created:
            deferred += 1  # cannot tell a new group from an obsolete one
            continue
        if (now - created).total_seconds() < min_age:
            deferred += 1
            continue
        candidates.append(run)
    return candidates, deferred


def _describe(run: dict) -> str:
    created = run["created_at"] if isinstance(run["created_at"], str) else "?"
    return (
        f"run {run['id']} ({run.get('name', '?')}, group {run['head_sha'][:12]}, "
        f"{run['status']}, created {created})"
    )


def cancel(gh: Gh, repo: str, branch: str, run: dict) -> bool:
    """Request the cancel. True when accepted, False when the forge refused;
    a refused run is still a candidate on the next pass. Accepted means the
    running jobs stop now, not that the run has concluded."""
    try:
        gh.post(f"repos/{repo}/actions/runs/{run['id']}/cancel")
    except ApiError as exc:
        print(f"::warning::Could not cancel {_describe(run)}: {exc}")
        return False
    url = run.get("html_url") if isinstance(run.get("html_url"), str) else ""
    print(
        f"::notice::Cancel requested for {_describe(run)}: "
        f"its group left the {branch} merge queue. {url}"
    )
    return True


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--repo", default=None, help="owner/name (default: $GITHUB_REPOSITORY)"
    )
    parser.add_argument(
        "--queue",
        default="main",
        help="the base branch whose merge queue is read (default: %(default)s)",
    )
    parser.add_argument(
        "--min-age-seconds",
        type=int,
        default=DEFAULT_MIN_AGE_SECONDS,
        help=(
            "a run younger than this is never cancelled this pass, whatever the "
            "queue says (default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report the candidates and the recheck, cancel nothing",
    )
    return parser.parse_args(argv)


def _summary(
    gh: Gh,
    started: float,
    *,
    cancelled: int,
    preserved: int,
    refused: int,
    undetermined: bool = False,
) -> None:
    verdict = "undetermined" if undetermined else "healthy"
    print(
        f"summary pass={verdict} cancel_requested={cancelled} preserved={preserved} "
        f"refused={refused} api_calls={gh.calls} "
        f"elapsed_s={time.monotonic() - started:.1f}"
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    repo = args.repo or os.environ.get("GITHUB_REPOSITORY")
    if not repo or repo.count("/") != 1 or not all(repo.split("/")):
        print("::warning::--repo or GITHUB_REPOSITORY must name owner/name.")
        return EXIT_UNDETERMINED
    if args.min_age_seconds < 0:
        print("::warning::--min-age-seconds must not be negative.")
        return EXIT_UNDETERMINED

    gh = Gh()
    started = time.monotonic()
    try:
        heads = read_queue(gh, repo, args.queue)
        live = {head for head in heads if head is not None}
        runs = read_active_runs(gh, repo)
    except Unreadable as exc:
        print(
            f"::warning::Could not read the {args.queue} merge queue or its runs "
            f"({exc}); cancelled nothing."
        )
        _summary(gh, started, cancelled=0, preserved=0, refused=0, undetermined=True)
        return EXIT_UNDETERMINED
    candidates, deferred = split_candidates(
        runs, live, repo, args.queue, args.min_age_seconds, datetime.now(timezone.utc)
    )
    print(
        f"queue={args.queue} entries={len(heads)} built_groups={len(live)} "
        f"active_runs={len(runs)} candidates={len(candidates)} deferred={deferred}"
    )
    if not candidates:
        _summary(gh, started, cancelled=0, preserved=0, refused=0)
        return EXIT_OK

    try:
        recheck = read_queue(gh, repo, args.queue)
    except Unreadable as exc:
        print(
            f"::warning::The recheck of the {args.queue} merge queue failed ({exc}); "
            "cancelled nothing."
        )
        _summary(gh, started, cancelled=0, preserved=0, refused=0, undetermined=True)
        return EXIT_UNDETERMINED
    rechecked = {head for head in recheck if head is not None}
    preserved = [run for run in candidates if run["head_sha"] in rechecked]
    for run in preserved:
        print(f"preserved {_describe(run)}: its group is in the queue on the recheck.")
    obsolete = [run for run in candidates if run["head_sha"] not in rechecked]

    if args.dry_run:
        for run in obsolete:
            print(f"would request cancel of {_describe(run)} (--dry-run).")
        cancelled, refused = 0, 0
    else:
        accepted = [cancel(gh, repo, args.queue, run) for run in obsolete]
        cancelled, refused = sum(accepted), len(accepted) - sum(accepted)
    _summary(
        gh, started, cancelled=cancelled, preserved=len(preserved), refused=refused
    )
    return EXIT_CANCEL_REFUSED if refused else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
