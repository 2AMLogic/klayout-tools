"""How long a resumed deck job may stay ``interrupted`` (issue #12377). The
earlier run already waited out ``batch.interrupted_grace_s``, so ``--resume``
waits about one poll before it submits the replacement. The real
``poll_status`` runs, on a clock that only its ``sleep`` moves."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim_batch as sb
from test_sim_decks_resume_running_job import (
    IDS,
    _request,
    _run,
    _run_set,
    _statuses,
    install_fleet,
)

#: Bound before any test swaps in the fake fleet's instant ``poll``.
POLL_STATUS = sb.poll_status
INTERVAL_S = 30.0
GRACE_S = sb.DEFAULT_INTERRUPTED_GRACE_S


@pytest.fixture
def fleet(monkeypatch, tmp_path_factory):
    return install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))


def _timed_request(tmp_path: Path, **batch) -> Path:
    path = _request(tmp_path, **batch)
    request = json.loads(path.read_text())
    request["batch"]["poll_interval_s"] = INTERVAL_S
    path.write_text(json.dumps(request))
    return path


def _real_polls(monkeypatch) -> list[tuple[str, float]]:
    """Poll for real; returns ``(job_id, seconds waited)`` for every poll."""
    now = [0.0]
    waited: list[tuple[str, float]] = []

    def sleep(seconds: float) -> None:
        now[0] += seconds

    def poll(config, job_id, **kwargs):
        started = now[0]
        kwargs.update(sleep=sleep, monotonic=lambda: now[0])
        try:
            return POLL_STATUS(config, job_id, **kwargs)
        finally:
            waited.append((job_id, now[0] - started))

    monkeypatch.setattr(sb, "poll_status", poll)
    return waited


def _reclaim_the_first_job(monkeypatch, fleet) -> None:
    def launch(config, job_id, **kwargs):
        fleet.launch(config, job_id, **kwargs)
        if len(fleet.launched) == 1:
            fleet.jobs[job_id] = "interrupted"

    monkeypatch.setattr(sb, "launch_job", launch)


def _script(monkeypatch, fleet, *states: str | None) -> None:
    """Successive status reads answer ``states``, then ``done``."""
    reads = iter(states)
    monkeypatch.setattr(fleet, "state", lambda job_id: next(reads, "done"))


@pytest.mark.parametrize("how", ["resume", "retry-interrupted"])
def test_a_resume_waits_one_poll_before_it_replaces_the_reclaimed_job(
    tmp_path, fleet, monkeypatch, how
):
    path = _timed_request(tmp_path)
    _reclaim_the_first_job(monkeypatch, fleet)
    waited = _real_polls(monkeypatch)

    if how == "resume":
        _run(path, resume=False)
        report = _run(path)
    else:
        report = _run_set(path, resume=False, retry_interrupted=1)

    first, replacement = fleet.launched
    assert [seconds for job, seconds in waited if job == first] == [
        GRACE_S,  # the run that saw the reclaim
        INTERVAL_S,  # the resume
    ]
    assert _statuses(report) == dict.fromkeys(IDS, "pass")
    assert report["environment"]["remote"]["job_id"] == replacement
    (_run if how == "resume" else _run_set)(path)  # a further --resume
    assert fleet.launched == [first, replacement]


@pytest.mark.parametrize(
    "reads",
    [
        # Relaunched, then reclaimed again for longer than the short wait: the
        # second interruption is a new one, with the full grace.
        ["interrupted"] * 2 + ["running"] + ["interrupted"] * 5,
        # An unreadable status neither expires the grace nor counts as gone.
        ["interrupted"] * 2 + [None] * 3 + ["running"],
        ["interrupted"] * 2 + ["done"],
    ],
    ids=["reclaimed-twice", "unreadable", "done"],
)
def test_a_job_that_comes_back_keeps_its_id(tmp_path, fleet, monkeypatch, reads):
    path = _timed_request(tmp_path)
    _run(path, resume=False, submit_only=True)
    (first,) = fleet.launched
    _real_polls(monkeypatch)
    _script(monkeypatch, fleet, *reads)

    report = _run(path)

    assert fleet.launched == [first]
    assert _statuses(report) == dict.fromkeys(IDS, "pass")
    assert report["environment"]["remote"]["job_id"] == first


def test_a_job_cancelled_during_the_wait_is_replaced(tmp_path, fleet, monkeypatch):
    path = _timed_request(tmp_path)
    _run(path, resume=False, submit_only=True)
    (first,) = fleet.launched
    _real_polls(monkeypatch)
    _script(monkeypatch, fleet, "interrupted", "interrupted", "cancelled")

    report = _run(path)

    (_, replacement) = fleet.launched
    assert _statuses(report) == dict.fromkeys(IDS, "pass")
    assert report["environment"]["remote"]["job_id"] == replacement != first


def test_a_disabled_grace_keeps_waiting_on_the_reclaimed_job(
    tmp_path, fleet, monkeypatch
):
    path = _timed_request(tmp_path, interrupted_grace_s=0)
    _run(path, resume=False, submit_only=True)
    (first,) = fleet.launched
    waited = _real_polls(monkeypatch)
    _script(monkeypatch, fleet, *["interrupted"] * 100)

    report = _run(path)

    assert fleet.launched == [first]
    assert _statuses(report) == dict.fromkeys(IDS, "pass")
    assert sum(seconds for _, seconds in waited) > GRACE_S
