"""``--resume`` never gives up a ``launching`` shard whose job it has read
(issue #10670).

A launch command the client did not see the end of leaves its shard
``launching`` in the map. The harvest cleared ``unstarted_waited_at`` once it
read a state of that job (issue #10613), but the entry kept saying
``launching``, so a later ``--resume`` that could not read the status waited
it out as never started and stamped it, and the one after that submitted its
units again: one duplicate paid job. Once any state is read -- by the harvest
or by the dispatch's own poll -- the entry is now ``launched``, which every
``--resume`` polls again and none gives up. Every test here goes through
``run_sim`` against the fake S3 transport: nothing calls the cloud.
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch_resume as sbr
from klayout_tools import sim_batch_shard_map as sbm
from test_sim_batch import _launches
from test_sim_batch_resume_running_shard import (
    UNREADABLE,
    _abandoned,
    _codes,
    _Fleet,
    _unit,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

WAITED = sbm.UNSTARTED_WAITED_FIELD
_UNREADABLE = [UNREADABLE]
_LAUNCHED = ["launched"] * 4
#: One resume's reads of the shard when its harvest cannot read the status
#: at all and the dispatch's own first poll then finds the job ``running``.
_READ_BY_THE_POLL = [UNREADABLE] * sbr._STATUS_READ_ATTEMPTS + ["running"]


def _entry(fleet, job):
    """``job``'s map entry, or ``None`` once the map has none for it: its
    units took a new job."""
    return next(
        (entry for entry in fleet.read_map()["shards"] if entry["job_id"] == job), None
    )


@pytest.mark.parametrize(
    ("reads", "launches", "states"),
    [
        ((["running"], _UNREADABLE, _UNREADABLE, _UNREADABLE), [0, 0, 0, 0], _LAUNCHED),
        (
            (_UNREADABLE, ["running"], _UNREADABLE, _UNREADABLE),
            [0, 0, 0, 0],
            ["launching", "launched", "launched", "launched"],
        ),
        (
            (_READ_BY_THE_POLL, _UNREADABLE, _UNREADABLE, _UNREADABLE),
            [0, 0, 0, 0],
            _LAUNCHED,
        ),
        (
            (_UNREADABLE, _UNREADABLE, _UNREADABLE, _UNREADABLE),
            [0, 1, 0, 0],
            ["launching", None, None, None],
        ),
    ],
    ids=["read-first", "read-second", "read-by-the-poll", "never-read"],
)
def test_a_launching_shard_is_not_launched_again_once_its_job_was_read(
    tmp_path, monkeypatch, reads, launches, states
):
    """Four ``--resume`` runs against a shard left ``launching``, its sibling
    still running throughout. ``reads`` is what each resume reads of the
    shard's status, ``launches`` the paid launches of each and ``states`` the
    map entry each leaves behind (``None``: its units took a new job). A job
    whose state was read is ``launched`` from then on and polled by every
    resume, however its status reads afterwards. One never read is waited out
    once -- the entry stays ``launching``, stamped ``unstarted_waited_at`` --
    and submitted again by the next resume alone."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    other, late = fleet.job(_unit(0)), fleet.job(_unit(2))
    fleet.set_launching(late)
    fleet.scripts[other] = ["running"]
    before = len(_launches(fleet.runner))

    paid, left = [], []
    for script in reads:
        fleet.scripts[late] = script
        seen = len(_launches(fleet.runner))
        assert _codes(fleet.run(resume=True)) == {"batch_poll_timeout"}
        paid.append(len(_launches(fleet.runner)) - seen)
        left.append(_entry(fleet, late))

    assert paid == launches
    assert [entry and entry["state"] for entry in left] == states
    # Only the shard that was waited out is stamped; one whose state was read
    # is `launched` with its stamp cleared.
    assert [bool(entry and entry[WAITED]) for entry in left] == [
        state == "launching" for state in states
    ]

    fleet.scripts = {other: ["done"], late: ["done"]}
    last = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in last["corners"])
    assert len(_launches(fleet.runner)) == before + sum(paid)
    assert len(fleet.submitted) == 2 + sum(paid)
    assert not fleet.map_path.exists()


@pytest.fixture
def waited_shard(tmp_path, monkeypatch):
    """A resume waited out the first shard. Its sibling is still running."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    job, sibling = fleet.job(_unit(0)), fleet.job(_unit(2))
    fleet.set_launching(job)
    fleet.scripts = {job: _UNREADABLE, sibling: ["running"]}
    assert _codes(fleet.run(resume=True)) == {"batch_poll_timeout"}
    entry = fleet.entry(job)
    assert entry["state"] == "launching" and entry[WAITED]
    return fleet, job, sibling


def _assert_launch_survives_unreadable_resumes(fleet, job):
    observed = fleet.entry(job)
    assert observed["state"] == "launched"
    assert observed[WAITED] is None
    assert observed["launched_at"]
    fleet.scripts[job] = _UNREADABLE
    for _ in range(2):
        assert _codes(fleet.run(resume=True)) == {"batch_poll_timeout"}
        assert fleet.reads[job] > sbr._STATUS_READ_ATTEMPTS  # polled after harvest
        assert fleet.entry(job)["launched_at"] == observed["launched_at"]
        assert len(_launches(fleet.runner)) == len(fleet.submitted) == 2


@pytest.mark.parametrize("failed_collection", ["same-shard", "sibling"])
def test_observed_launch_survives_failed_harvest(waited_shard, failed_collection):
    fleet, job, sibling = waited_shard
    fleet.scripts[job] = ["running"]
    terminal = job if failed_collection == "same-shard" else sibling
    fleet.scripts[terminal] = ["done"]
    fleet.runner.queue(
        f"/{terminal}/job.json -", fake_completed(returncode=1, stderr="AccessDenied")
    )

    with pytest.raises(sim.SimError, match="AccessDenied"):
        fleet.run(resume=True)

    fleet.scripts[sibling] = ["running"]
    _assert_launch_survives_unreadable_resumes(fleet, job)


def test_partial_attach_persists_observed_launch(waited_shard):
    fleet, job, sibling = waited_shard
    fleet.set_launching(sibling)
    unreadable = fleet.entry(sibling)
    fleet.scripts[sibling] = _UNREADABLE
    fleet.scripts[job] = ["running"]
    report = fleet.run(attach_job_id=str(fleet.map_path), collect_partial=True)

    unfinished = report["environment"]["remote"]["unfinished_shards"]
    assert {row["job_id"]: row["state"] for row in unfinished} == {
        job: "running",
        sibling: "unknown",
    }
    assert fleet.reads[job] == 1
    assert fleet.entry(sibling) == unreadable
    fleet.scripts[sibling] = ["running"]
    _assert_launch_survives_unreadable_resumes(fleet, job)
