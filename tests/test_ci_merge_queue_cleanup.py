"""Cancel the Actions runs of merge-queue groups that no longer exist (#11412).

`scripts/ci_merge_queue_cleanup.py` runs against a scripted fake `gh`
(`tests/helpers/merge_queue_cleanup_fakes.py`) that records every call, so
each test here pins the exact requests one pass makes: the queue read, the
two run listings, the recheck, then one cancel per confirmed obsolete run --
and nothing else.

The scenarios are the acceptance criteria's: a live group is preserved, a
confirmed obsolete run is cancelled, a candidate that appears on the final
recheck is preserved, and a `pull_request` or `push` run with a matching SHA
is never a candidate. The unreadable and incomplete snapshots live in
`tests/test_ci_merge_queue_cleanup_unreadable.py`. Never a live Actions API.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from helpers.merge_queue_cleanup_fakes import (
    GRAPHQL,
    IN_PROGRESS,
    LIVE,
    OBSOLETE,
    QUEUED,
    REPO,
    A,
    B,
    ago,
    cancel_of,
    cancels,
    kind,
    listing,
    listing_path,
    ok,
    queue,
    run,
    run_cleanup,
)


@pytest.fixture
def cleanup(tmp_path):
    """Runs the real script under the fake `gh`; hands back what it did."""

    def go(*responses, args=(), repo=REPO, env=None):
        return run_cleanup(tmp_path, *responses, args=args, repo=repo, env=env)

    return go


# --------------------------------------------------------------------------
# The pass
# --------------------------------------------------------------------------


def test_a_live_group_is_preserved(cleanup):
    result, made = cleanup(
        ok(queue(*LIVE, None)),
        ok(listing(run(1, A), run(2, B, name="Tiny Tapeout DRC sample"))),
        ok(listing()),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == []
    # No candidate: the queue is not re-read and no cancel is attempted.
    assert [kind(c) for c in made] == [GRAPHQL, IN_PROGRESS, QUEUED]
    assert "queue=main entries=3 built_groups=2 active_runs=2 candidates=0" in (
        result.stdout
    )
    assert "pass=healthy" in result.stdout and "api_calls=3" in result.stdout
    assert "::notice::" not in result.stdout and "::warning::" not in result.stdout


def test_a_confirmed_obsolete_run_is_cancelled(cleanup):
    result, made = cleanup(
        ok(queue(A)),
        ok(listing(run(1, A), run(2, OBSOLETE))),
        ok(
            listing(
                run(3, OBSOLETE, name="Tiny Tapeout DRC sample"),
                run(4, OBSOLETE, status="queued", name="Merge-queue group check"),
            )
        ),
        ok(queue(A)),
        ok(""),
        ok(""),
        ok(""),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    # Read, list both statuses, re-read, then one cancel per obsolete run.
    assert [kind(c) for c in made] == [
        GRAPHQL,
        IN_PROGRESS,
        QUEUED,
        GRAPHQL,
        cancel_of(2),
        cancel_of(3),
        cancel_of(4),
    ]
    assert cancels(made) == [2, 3, 4]
    assert result.stdout.count("::notice::Cancel requested for run") == 3
    assert "its group left the main merge queue" in result.stdout
    assert "https://github.com/owner/name/actions/runs/2" in result.stdout
    assert (
        "summary pass=healthy cancel_requested=3 preserved=0 refused=0 api_calls=7"
        in (result.stdout)
    )
    assert "::warning::" not in result.stdout


def test_an_empty_queue_makes_every_main_queue_run_obsolete(cleanup):
    result, made = cleanup(
        ok(queue()),
        ok(listing(run(1, A))),
        ok(listing()),
        ok(queue()),
        ok(""),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == [1]


def test_dry_run_names_the_candidates_and_cancels_nothing(cleanup):
    result, made = cleanup(
        ok(queue(A)),
        ok(listing(run(1, A), run(2, OBSOLETE))),
        ok(listing()),
        ok(queue(A)),
        args=["--dry-run"],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == []
    assert (
        "would request cancel of run 2 (CI, group cccccccccccc, in_progress"
        in result.stdout
    )
    assert "summary pass=healthy cancel_requested=0" in result.stdout


def test_a_refused_cancel_is_reported_and_reddens_the_pass(cleanup):
    result, made = cleanup(
        ok(queue(A)),
        ok(listing(run(1, OBSOLETE), run(2, OBSOLETE))),
        ok(listing()),
        ok(queue(A)),
        {"exit": 1, "stderr": "gh: Forbidden (HTTP 403)"},
        ok(""),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert cancels(made) == [1, 2]  # a refusal stops nothing else
    assert "::warning::Could not cancel run 1" in result.stdout
    assert "HTTP 403" in result.stdout
    assert "::notice::Cancel requested for run 2" in result.stdout
    assert "cancel_requested=1 preserved=0 refused=1" in result.stdout


@pytest.mark.parametrize(
    ("args", "env"),
    [
        pytest.param(("--repo", ""), None, id="empty-repo-argument"),
        pytest.param(("--repo", "nodash"), None, id="repo-without-an-owner"),
        pytest.param((), {"GITHUB_REPOSITORY": ""}, id="empty-environment"),
    ],
)
def test_without_a_repository_it_stops_before_any_request(cleanup, args, env):
    result, made = cleanup(args=args, repo=None, env=env)
    assert result.returncode == 3
    assert made == []
    assert "owner/name" in result.stdout


def test_the_repository_comes_from_the_environment(cleanup):
    result, made = cleanup(
        ok(queue(A)),
        ok(listing(run(1, OBSOLETE))),
        ok(listing()),
        ok(queue(A)),
        ok(""),
        repo=None,
        env={"GITHUB_REPOSITORY": REPO},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == [1]


def test_a_negative_minimum_age_is_refused(cleanup):
    result, made = cleanup(args=["--min-age-seconds", "-1"])
    assert result.returncode == 3
    assert made == []


def test_the_queue_read_asks_for_the_named_branch_and_its_entry_heads(cleanup):
    result, made = cleanup(ok(queue(A)), ok(listing()), ok(listing()))
    assert result.returncode == 0, result.stdout + result.stderr
    (query,) = [arg[len("query=") :] for arg in made[0] if arg.startswith("query=")]
    query = " ".join(query.split())
    assert "mergeQueue(branch: $branch)" in query
    assert "entries(first: 100, after: $after)" in query
    assert "totalCount pageInfo { hasNextPage endCursor }" in query
    assert "nodes { state headCommit { oid } }" in query
    assert made[0][-6:] == [
        "-f",
        "owner=owner",
        "-f",
        "name=name",
        "-f",
        "branch=main",
    ]


# --------------------------------------------------------------------------
# The recheck
# --------------------------------------------------------------------------


def test_a_candidate_that_appears_on_the_final_recheck_is_preserved(cleanup):
    result, made = cleanup(
        ok(queue(A)),
        ok(listing(run(1, A), run(2, OBSOLETE))),
        ok(listing()),
        ok(queue(A, OBSOLETE)),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == []
    assert "preserved run 2" in result.stdout and "recheck" in result.stdout
    assert "cancel_requested=0 preserved=1" in result.stdout


def test_only_the_candidate_still_absent_on_the_recheck_is_cancelled(cleanup):
    other = "d" * 40
    result, made = cleanup(
        ok(queue(A)),
        ok(listing(run(1, OBSOLETE), run(2, other))),
        ok(listing()),
        ok(queue(A, other)),
        ok(""),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == [1]
    assert "preserved run 2" in result.stdout
    assert "cancel_requested=1 preserved=1" in result.stdout


# --------------------------------------------------------------------------
# The event and queue guard
# --------------------------------------------------------------------------


NOT_A_CANDIDATE = [
    pytest.param(
        run(1, OBSOLETE, event="push", branch="main"),
        id="push-to-main-with-a-matching-sha",
    ),
    pytest.param(
        run(1, OBSOLETE, event="pull_request", branch="feature/x"),
        id="pull-request-with-a-matching-sha",
    ),
    pytest.param(
        run(1, OBSOLETE, event="pull_request"),
        id="pull-request-on-a-branch-named-like-a-group",
    ),
    pytest.param(
        run(1, OBSOLETE, event="workflow_run", branch="main"), id="workflow_run"
    ),
    pytest.param(
        run(1, OBSOLETE, repo="someone-else/fork"), id="another-repositorys-run"
    ),
    pytest.param(run(1, OBSOLETE, repo=None), id="no-head-repository"),
    pytest.param(
        run(1, OBSOLETE, branch="gh-readonly-queue/main-feature/pr-1-abc"),
        id="another-queues-run",
    ),
    pytest.param(
        run(1, OBSOLETE, branch="gh-readonly-queue/main"),
        id="group-prefix-without-a-slash",
    ),
    pytest.param(run(1, OBSOLETE, branch="main"), id="merge_group-on-the-base-branch"),
    pytest.param(run(1, OBSOLETE, branch=None), id="no-head-branch"),
]


@pytest.mark.parametrize("other", NOT_A_CANDIDATE)
def test_only_a_main_queue_merge_group_run_is_a_candidate(cleanup, other):
    result, made = cleanup(ok(queue(A)), ok(listing(run(9, A), other)), ok(listing()))
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == []
    assert len(made) == 3  # not a candidate: no recheck, no cancel
    assert "candidates=0" in result.stdout


def test_another_queue_can_be_named(cleanup):
    result, made = cleanup(
        ok(queue(A)),
        ok(listing(run(1, OBSOLETE, branch="gh-readonly-queue/release-1.x/pr-1-abc"))),
        ok(listing()),
        ok(queue(A)),
        ok(""),
        args=["--queue", "release-1.x"],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == [1]
    assert made[0][-1] == "branch=release-1.x"


# --------------------------------------------------------------------------
# A group created moments ago cannot be told from an obsolete one
# --------------------------------------------------------------------------


def test_a_run_younger_than_the_minimum_age_is_left_for_a_later_pass(cleanup):
    result, made = cleanup(
        ok(queue(A)), ok(listing(run(1, OBSOLETE, created=ago(5)))), ok(listing())
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == []
    assert "candidates=0 deferred=1" in result.stdout


@pytest.mark.parametrize("created", [None, "yesterday", "2026-12-27T08:36:32"])
def test_a_run_whose_age_cannot_be_read_is_left_alone(cleanup, created):
    result, made = cleanup(
        ok(queue(A)), ok(listing(run(1, OBSOLETE, created=created))), ok(listing())
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == []
    assert "candidates=0 deferred=1" in result.stdout


def test_a_run_dated_in_the_future_is_left_alone(cleanup):
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    result, made = cleanup(
        ok(queue(A)), ok(listing(run(1, OBSOLETE, created=tomorrow))), ok(listing())
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "candidates=0 deferred=1" in result.stdout


def test_the_minimum_age_is_configurable(cleanup):
    result, made = cleanup(
        ok(queue(A)),
        ok(listing(run(1, OBSOLETE, created=ago(30)))),
        ok(listing()),
        ok(queue(A)),
        ok(""),
        args=["--min-age-seconds", "10"],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == [1]


# --------------------------------------------------------------------------
# Pagination
# --------------------------------------------------------------------------


def test_every_page_of_the_queue_is_read(cleanup):
    page_one = queue(*([A] * 100), total=102, has_next=True, cursor="p2")
    page_two = queue(B, None, total=102)
    result, made = cleanup(
        ok(page_one),
        ok(page_two),
        ok(listing(run(1, B), run(2, OBSOLETE))),
        ok(listing()),
        ok(page_one),
        ok(page_two),
        ok(""),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    # The head on page two keeps run 1; run 2's group is on no page.
    assert cancels(made) == [2]
    assert made[1][-1] == "after=p2" and made[5][-1] == "after=p2"
    assert "entries=102" in result.stdout


def test_every_page_of_each_listing_is_read(cleanup):
    page_one = [run(n, A) for n in range(1, 101)]
    result, made = cleanup(
        ok(queue(A)),
        ok(listing(*page_one)),
        ok(listing(run(101, OBSOLETE))),
        ok(listing(run(102, OBSOLETE, status="queued"))),
        ok(queue(A)),
        ok(""),
        ok(""),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == [101, 102]
    assert made[2] == ["api", listing_path("in_progress", page=2)]
    assert "active_runs=102" in result.stdout


def test_a_run_listed_in_both_statuses_is_cancelled_once(cleanup):
    result, made = cleanup(
        ok(queue(A)),
        ok(listing(run(1, OBSOLETE, status="in_progress"))),
        ok(listing(run(1, OBSOLETE, status="queued"))),
        ok(queue(A)),
        ok(""),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert cancels(made) == [1]
    assert "active_runs=1" in result.stdout


def test_the_summary_counts_every_request(cleanup):
    result, made = cleanup(
        ok(queue(A, B, None)),
        ok(listing(run(1, A), run(2, OBSOLETE))),
        ok(listing()),
        ok(queue(A, B, OBSOLETE, None)),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "queue=main entries=3 built_groups=2 active_runs=2 candidates=1" in (
        result.stdout
    )
    assert "api_calls=4" in result.stdout and "elapsed_s=" in result.stdout
    assert len(made) == 4
