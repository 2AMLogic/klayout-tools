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

import os
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_harvest as sbh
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
_READ_BY_THE_POLL = [UNREADABLE] * sbh._STATUS_READ_ATTEMPTS + ["running"]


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
        assert fleet.reads[job] > sbh._STATUS_READ_ATTEMPTS  # polled after harvest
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


def _launching_shard(tmp_path, monkeypatch):
    """The first run gives up on two shards, the first one still mid-launch."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    job, sibling = fleet.job(_unit(0)), fleet.job(_unit(2))
    fleet.set_launching(job)
    fleet.scripts[sibling] = ["running"]
    return fleet, job, sibling


@pytest.mark.parametrize(
    ("options", "reads"),
    [
        ({"resume": True}, [*_UNREADABLE * sbh._STATUS_READ_ATTEMPTS, "running"]),
        ({"resume": True}, ["running", UNREADABLE]),
        ({"attach": True}, ["running"]),
    ],
    ids=["read-by-the-error-probe", "read-by-the-harvest-only", "plain-attach"],
)
def test_a_running_job_is_not_replaced_when_reattaching_fails(
    tmp_path, monkeypatch, options, reads
):
    """The job's ``head-object`` is throttled once, and its state is read by
    the lost-shard probe or was already read by the harvest."""
    fleet, job, _sibling = _launching_shard(tmp_path, monkeypatch)
    fleet.scripts[job] = reads
    fleet.runner.queue(f"/{job}/job.json", _throttled())
    if "attach" in options:
        options = {"attach_job_id": str(fleet.map_path)}

    report = fleet.run(**options)

    assert "lost_shard" in _codes(report)
    _assert_launch_survives_unreadable_resumes(fleet, job)


def test_failed_lookup_preserves_launch_observed_during_harvest(waited_shard):
    fleet, job, sibling = waited_shard
    fleet.scripts[job] = ["done"]
    fleet.runner.queue(f"/{job}/job.json", _throttled())

    report = fleet.run(resume=True)

    assert _codes(report) == {"lost_shard", "batch_poll_timeout"}
    _assert_launch_survives_unreadable_resumes(fleet, job)
    fleet.scripts = {job: ["done"], sibling: ["done"]}
    assert _codes(fleet.run(resume=True)) == set()
    assert len(_launches(fleet.runner)) == len(fleet.submitted) == 2


def _throttled():
    return fake_completed(
        returncode=254,
        stderr="An error occurred (SlowDown) when calling the HeadObject operation",
    )


@pytest.mark.parametrize("first_read", ["previous-resume", "poll"])
def test_inconclusive_reattach_keeps_the_observed_job(
    tmp_path, monkeypatch, first_read
):
    fleet, job, _sibling = _launching_shard(tmp_path, monkeypatch)
    if first_read == "previous-resume":
        fleet.scripts[job] = ["running"]
        fleet.run(resume=True)
        assert fleet.entry(job)["state"] == "launched"
        fleet.scripts[job] = _UNREADABLE
        fleet.runner.queue(f"/{job}/job.json", _throttled())
    else:
        # The poll sees running, then a stateless response. The diagnostic
        # read fails, just like the harvest reads before the poll.
        fleet.scripts[job] = [*_READ_BY_THE_POLL, "", UNREADABLE]

    report = fleet.run(resume=True)

    assert "lost_shard" in _codes(report)
    _assert_launch_survives_unreadable_resumes(fleet, job)


@pytest.mark.parametrize("failures", [1, 1000], ids=["transient", "persistent"])
def test_dispatch_requires_published_harvest(tmp_path, monkeypatch, failures):
    """With the sibling finished, a missing probe result splits the two
    running units into two new jobs. Fail only the final harvest write."""
    fleet, job, sibling = _launching_shard(tmp_path, monkeypatch)
    fleet.scripts = {job: ["running"], sibling: ["done"]}
    publish = sbm._publish_batch_json

    def fail_handoff(path, document):
        nonlocal failures
        if failures and document.get("probed", {}).get(job) == "running":
            failures -= 1
            raise OSError("No space left on device")
        publish(path, document)

    monkeypatch.setattr(sbm, "_publish_batch_json", fail_handoff)
    if failures == 1:
        assert _codes(fleet.run(resume=True)) == {"batch_poll_timeout"}
        assert failures == 0
        assert fleet.entry(sibling)["state"] == "collected"
    else:
        with pytest.raises(sim.SimError, match="No space left on device"):
            fleet.run(resume=True)
        assert failures < 999

    assert fleet.entry(job)["state"] == "launched"
    assert len(_launches(fleet.runner)) == len(fleet.submitted) == 2


@pytest.mark.parametrize("observed", [False, True])
def test_applied_launch_timeout_records_the_diagnostic_status(
    tmp_path, monkeypatch, capsys, observed
):
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    fleet.runner.queue("--apply", subprocess.TimeoutExpired("launch", 60))
    read_status = fleet._status

    def status(job):
        # Only the first launch times out, regardless of which worker runs first.
        if not observed and job == _launches(fleet.runner)[0][3]:
            return fake_completed(returncode=1)
        return read_status(job)

    monkeypatch.setattr(fleet, "_status", status)
    report = fleet.run()
    assert len(_launches(fleet.runner)) == len(fleet.submitted) == 2
    assert "never launched" not in capsys.readouterr().err
    if observed:
        # A readable status confirms the launch (issue #10665): nothing is lost.
        assert all(c["status"] == "pass" for c in report["corners"])
        assert not fleet.map_path.exists()
        return
    assert _codes(report) == {"lost_shard"}
    timed_out, sibling = (argv[3] for argv in _launches(fleet.runner))
    assert fleet.entry(timed_out)["state"] == "launching"
    assert fleet.entry(sibling)["state"] == "collected"


def test_failed_replacement_launch_records_its_own_job(waited_shard):
    fleet, old_job, _sibling = waited_shard
    fleet.default = ["running"]
    fleet.runner.queue(
        "launch --job", fake_completed(returncode=1, stderr="Connection reset")
    )

    report = fleet.run(resume=True)

    replacement = fleet.job(_unit(0), _unit(1))
    assert replacement != old_job
    assert "lost_shard" in _codes(report)
    assert fleet.reads[replacement] == 1
    assert fleet.entry(replacement)["state"] == "launched"
    fleet.scripts[replacement] = _UNREADABLE
    for _ in range(2):
        assert _codes(fleet.run(resume=True)) == {"batch_poll_timeout"}
        assert fleet.entry(replacement)["state"] == "launched"
        assert len(_launches(fleet.runner)) == len(fleet.submitted) == 3


def _fail_map_writes(monkeypatch, times):
    publish = sbm._publish_batch_json
    left = [times]

    def flaky(path, document):
        if path.endswith(sb.BATCH_SHARDS_FILENAME) and left[0]:
            left[0] -= 1
            raise OSError("No space left on device")
        publish(path, document)

    monkeypatch.setattr(sbm, "_publish_batch_json", flaky)


_OBSERVERS = {
    "harvest": {"resume": True},
    "partial-attach": {"attach": True, "collect_partial": True},
    "poll": {"attach": True},
}


def _observe(fleet, observer):
    options = dict(_OBSERVERS[observer])
    if options.pop("attach", False):
        options["attach_job_id"] = str(fleet.map_path)
    return fleet.run(**options)


@pytest.mark.parametrize("observer", _OBSERVERS)
def test_a_transient_map_write_failure_still_records_the_launch(
    waited_shard, monkeypatch, observer
):
    fleet, job, _sibling = waited_shard
    fleet.scripts[job] = ["running"]
    _fail_map_writes(monkeypatch, 1)

    _observe(fleet, observer)

    _assert_launch_survives_unreadable_resumes(fleet, job)


@pytest.mark.parametrize("observer", _OBSERVERS)
def test_a_launch_that_cannot_be_recorded_is_reported(
    waited_shard, monkeypatch, observer
):
    """The map write keeps failing: the run says which job was seen and what
    to do about the map, and launches nothing."""
    fleet, job, _sibling = waited_shard
    fleet.scripts[job] = ["running"]
    before = fleet.entry(job)
    _fail_map_writes(monkeypatch, 1000)

    if observer == "harvest":
        with pytest.raises(sim.SimError) as raised:
            _observe(fleet, observer)
        said = str(raised.value)
    else:
        said = " ".join(
            d["message"]
            for corner in _observe(fleet, observer)["corners"]
            for d in corner["diagnostics"]
        )

    assert f"batch job {job} was observed" in said
    assert '"state" to "launched"' in said
    assert fleet.entry(job) == before
    assert len(_launches(fleet.runner)) == len(fleet.submitted) == 2


@pytest.mark.parametrize("stateless", ["{}", '{"state": ""}', '{"state": null}'])
@pytest.mark.parametrize("observer", _OBSERVERS)
def test_a_status_without_a_state_does_not_record_a_launch(
    tmp_path, monkeypatch, observer, stateless
):
    """Such a shard is still waited out once and then submitted again."""
    fleet, job, _sibling = _launching_shard(tmp_path, monkeypatch)
    answer = fleet._status
    supplied = [stateless]
    monkeypatch.setattr(
        fleet,
        "_status",
        lambda asked: (
            fake_completed(supplied[0]) if supplied and asked == job else answer(asked)
        ),
    )
    fleet.scripts[job] = _UNREADABLE

    if observer != "harvest":
        _observe(fleet, observer)
        assert fleet.entry(job)["state"] == "launching"
        supplied.clear()
        paid = []
        for _ in range(3):
            seen = len(_launches(fleet.runner))
            fleet.run(resume=True)
            paid.append(len(_launches(fleet.runner)) - seen)
        assert paid == [0, 1, 0]
    else:
        published = []
        replace = os.replace

        def record(source, target):
            replace(source, target)
            if str(target) == str(fleet.map_path):
                published.append(_entry(fleet, job))

        monkeypatch.setattr(os, "replace", record)
        fleet.run(resume=True)
        assert published
        assert all(e is None or e["state"] == "launching" for e in published)
