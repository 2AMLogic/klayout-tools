"""An unreadable or incomplete snapshot cancels nothing (#11412).

The other half of `scripts/ci_merge_queue_cleanup.py`'s contract, split from
`tests/test_ci_merge_queue_cleanup.py` under the per-file size ratchet: an
API error, a response that is not JSON, a GraphQL error, a queue object that
is missing (a response that looks empty because of an error), a page that
does not end, a ``totalCount`` that moves, a malformed entry, a group whose
head cannot be read, and an unreadable runs listing all produce zero cancel
requests, exit 3 and a ``::warning::``. The same holds for the recheck:
a candidate is never cancelled on the strength of the first read alone.

Everything runs against the scripted fake `gh` in
`tests/helpers/merge_queue_cleanup_fakes.py`. Never a live Actions API.
"""

from __future__ import annotations

import json

import pytest

from helpers.merge_queue_cleanup_fakes import (
    HOUR_AGO,
    OBSOLETE,
    A,
    B,
    bare,
    bare_listing,
    cancels,
    fails,
    listing,
    no_queue_object,
    ok,
    queue,
    queue_page,
    run,
    run_cleanup,
)


@pytest.fixture
def cleanup(tmp_path):
    """Runs the real script under the fake `gh`; hands back what it did."""

    def go(*responses, args=(), repo="owner/name", env=None):
        return run_cleanup(tmp_path, *responses, args=args, repo=repo, env=env)

    return go


UNREADABLE_QUEUES = [
    pytest.param(fails(), id="api-error"),
    pytest.param(
        fails("gh: Could not resolve to a MergeQueue with the branch 'main'"),
        id="no-such-queue",
    ),
    pytest.param(ok("<html>not json</html>"), id="not-json"),
    pytest.param(ok(json.dumps([])), id="not-an-object"),
    pytest.param(
        ok(json.dumps({"errors": [{"message": "Resource not accessible"}]})),
        id="graphql-errors",
    ),
    pytest.param(ok(json.dumps({"data": None})), id="no-data"),
    pytest.param(ok(json.dumps({"data": {"repository": None}})), id="no-repository"),
    pytest.param(ok(no_queue_object()), id="no-queue-object"),
    pytest.param(ok(queue_page({"entries": None})), id="no-entries-object"),
    pytest.param(ok(queue(A, name="other/name")), id="another-repository"),
    pytest.param(ok(queue(A, B, total=3)), id="fewer-entries-than-totalcount"),
    pytest.param(ok(queue(A, B, total=1)), id="more-entries-than-totalcount"),
    pytest.param(ok(queue(A, B, total=None)), id="null-totalcount"),
    pytest.param(ok(queue(A, B, total="2")), id="string-totalcount"),
    pytest.param(ok(queue(A, B, has_next=True, cursor=None)), id="no-cursor"),
    pytest.param(
        ok(queue(A, None, state_of={None: "AWAITING_CHECKS"})),
        id="awaiting-checks-without-a-head",
    ),
    pytest.param(
        ok(queue(A, None, state_of={None: "MERGEABLE"})),
        id="mergeable-without-a-head",
    ),
    pytest.param(
        ok(queue(A, None, state_of={None: "REBUILDING"})),
        id="unknown-state-without-a-head",
    ),
    pytest.param(ok(bare(nodes=["x"])), id="entry-not-an-object"),
    pytest.param(
        ok(bare(nodes=[{"state": "AWAITING_CHECKS", "headCommit": "abc"}])),
        id="head-not-an-object",
    ),
    pytest.param(
        ok(bare(nodes=[{"state": "AWAITING_CHECKS", "headCommit": {"oid": "abc"}}])),
        id="short-head",
    ),
    pytest.param(ok(bare(nodes=None)), id="nodes-not-a-list"),
    pytest.param(ok(bare(pageInfo=None)), id="no-page-info"),
    pytest.param(
        ok(bare(pageInfo={"hasNextPage": "false", "endCursor": None})),
        id="has-next-not-a-boolean",
    ),
    pytest.param(
        ok(bare(pageInfo={"hasNextPage": False, "endCursor": 7})),
        id="cursor-not-a-string",
    ),
    pytest.param(ok(queue("garbage")), id="malformed-head"),
    pytest.param(ok(queue(123)), id="numeric-head"),
    pytest.param(ok(queue(None, state_of={None: 42})), id="numeric-state"),
]


@pytest.mark.parametrize("response", UNREADABLE_QUEUES)
def test_an_unreadable_queue_cancels_nothing(cleanup, response):
    result, made = cleanup(response)
    assert result.returncode == 3, result.stdout + result.stderr
    assert cancels(made) == []
    assert len(made) == 1  # the runs are not even listed
    assert "::warning::Could not read the main merge queue" in result.stdout
    assert "cancelled nothing" in result.stdout
    assert "pass=undetermined" in result.stdout and "api_calls=1" in result.stdout


@pytest.mark.parametrize(
    "responses",
    [
        pytest.param(
            (
                ok(queue(*([A] * 100), total=150, has_next=True, cursor="p2")),
                ok(queue(B, total=151)),
            ),
            id="totalcount-moves-between-pages",
        ),
        pytest.param(
            (
                ok(queue(*([A] * 100), total=101, has_next=True, cursor="p2")),
                fails(),
            ),
            id="second-page-fails",
        ),
        pytest.param(
            (ok(queue(A, B, has_next=True, cursor="p2")),),
            id="second-page-missing",
        ),
        pytest.param(
            (
                ok(queue(*([A] * 100), total=101, has_next=True, cursor="p2")),
                ok(queue(B, total=101, has_next=True, cursor="p2")),
            ),
            id="cursor-does-not-advance",
        ),
        pytest.param(
            (ok(queue(A, total=2, has_next=True, cursor="p2")), ok(queue(B, total=1))),
            id="totalcount-moves-down-between-pages",
        ),
        pytest.param(
            (
                ok(queue(*([A] * 100), total=101, has_next=True, cursor="p2")),
                ok(queue(B, total=101)),
                ok(listing(run(1, OBSOLETE))),
                ok(listing()),
                ok(queue(*([A] * 100), total=101, has_next=True, cursor="p2")),
                fails(),
            ),
            id="second-page-of-the-recheck-fails",
        ),
    ],
)
def test_an_incomplete_queue_cancels_nothing(cleanup, responses):
    result, made = cleanup(*responses)
    assert result.returncode == 3, result.stdout + result.stderr
    assert cancels(made) == []
    assert "pass=undetermined" in result.stdout


def test_a_missing_queue_object_never_reads_as_an_empty_queue(cleanup):
    """`mergeQueue: null` -- no queue for the branch, or a failure that looks
    like one -- must not be taken as "every group has left"."""
    result, made = cleanup(ok(no_queue_object()))
    assert result.returncode == 3, result.stdout + result.stderr
    assert cancels(made) == [] and len(made) == 1
    assert "merge queue for this branch is None" in result.stdout


def test_a_queue_that_shrinks_between_pages_is_inconsistent(cleanup):
    """An entry removed between the two pages: the pages still add up to the
    first page's count, so only the per-page count notices."""
    result, made = cleanup(
        ok(queue(A, total=2, has_next=True, cursor="p2")), ok(queue(B, total=1))
    )
    assert result.returncode == 3, result.stdout + result.stderr
    assert cancels(made) == []
    assert "totalCount moved from 2 to 1" in result.stdout


def test_the_queue_page_count_is_bounded(cleanup):
    pages = [ok(queue(A, has_next=True, cursor=f"p{n}")) for n in range(1, 51)]
    result, made = cleanup(*pages)
    assert result.returncode == 3, result.stdout + result.stderr
    assert len(made) == 50
    assert "more than 50 pages of entries" in result.stdout


UNREADABLE_RECHECKS = [
    pytest.param(fails(), id="api-error"),
    pytest.param(ok("<html>not json</html>"), id="not-json"),
    pytest.param(
        ok(json.dumps({"errors": [{"message": "boom"}]})), id="graphql-errors"
    ),
    pytest.param(ok(queue(A, total=2)), id="incomplete-page"),
    pytest.param(
        ok(queue(A, None, state_of={None: "AWAITING_CHECKS"})),
        id="a-group-whose-head-cannot-be-read",
    ),
]


@pytest.mark.parametrize("recheck", UNREADABLE_RECHECKS)
def test_an_unreadable_recheck_cancels_nothing(cleanup, recheck):
    result, made = cleanup(
        ok(queue(A)), ok(listing(run(1, OBSOLETE))), ok(listing()), recheck
    )
    assert result.returncode == 3, result.stdout + result.stderr
    assert cancels(made) == []
    assert "::warning::The recheck of the main merge queue failed" in result.stdout
    assert "cancelled nothing" in result.stdout
    assert "pass=undetermined" in result.stdout


NO_HEAD = {"id": 1, "event": "merge_group", "status": "queued", "head_sha": OBSOLETE}

UNREADABLE_LISTINGS = [
    pytest.param(fails(), id="api-error"),
    pytest.param(ok("<html>not json</html>"), id="not-json"),
    pytest.param(ok(json.dumps([])), id="not-an-object"),
    pytest.param(ok(json.dumps({})), id="no-workflow_runs-key"),
    pytest.param(ok(json.dumps({"workflow_runs": None})), id="null-list"),
    pytest.param(ok(json.dumps({"workflow_runs": {}})), id="object-instead-of-list"),
    pytest.param(ok(bare_listing("garbage")), id="run-not-an-object"),
    pytest.param(ok(bare_listing(NO_HEAD)), id="run-without-head-branch"),
    pytest.param(
        ok(bare_listing({**NO_HEAD, "head_branch": None})),
        id="run-without-created-at",
    ),
    pytest.param(
        ok(
            bare_listing(
                {**NO_HEAD, "head_branch": None, "created_at": HOUR_AGO, "id": "1"}
            )
        ),
        id="string-id",
    ),
    pytest.param(
        ok(bare_listing({**run(1, OBSOLETE), "event": None})), id="null-event"
    ),
    pytest.param(
        ok(bare_listing({**run(1, OBSOLETE), "status": 3})), id="numeric-status"
    ),
    pytest.param(
        ok(bare_listing({**run(1, OBSOLETE), "head_sha": None})),
        id="null-head-sha",
    ),
]


@pytest.mark.parametrize("response", UNREADABLE_LISTINGS)
def test_an_unreadable_runs_listing_cancels_nothing(cleanup, response):
    result, made = cleanup(ok(queue(A)), response)
    assert result.returncode == 3, result.stdout + result.stderr
    assert cancels(made) == []
    assert len(made) == 2
    assert "pass=undetermined" in result.stdout


def test_an_unreadable_queued_listing_cancels_nothing(cleanup):
    result, made = cleanup(ok(queue(A)), ok(listing(run(1, OBSOLETE))), fails())
    assert result.returncode == 3, result.stdout + result.stderr
    assert cancels(made) == []


def test_a_listing_longer_than_the_page_cap_cancels_nothing(cleanup):
    full = [run(n, A) for n in range(100)]
    result, made = cleanup(ok(queue(A)), *([ok(listing(*full))] * 50))
    assert result.returncode == 3, result.stdout + result.stderr
    assert len(made) == 51
    assert "more than 50 pages of in_progress runs" in result.stdout
