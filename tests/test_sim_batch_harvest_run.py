"""A ``--resume`` harvest through ``run_sim`` collects concurrently, so
finished work no longer delays new work one shard at a time (issue #11772),
and a session stopped in the harvest keeps what it collected. Every test
here runs against the fake S3 transport through the ``_Fleet`` fixture of
test_sim_batch_resume_running_shard.py: nothing calls the cloud. The harvest
one layer down is in test_sim_batch_harvest.py."""

from __future__ import annotations

import json
import threading
import time

import pytest

from helpers.legacy_fingerprint_campaign import all_units, legacy_campaign, passed
from helpers.subprocess_fakes import fake_completed, job_id_of
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_harvest as sbh
from klayout_tools import sim_batch_resume as sbr
from test_sim_batch import _launches
from test_sim_batch_resume_running_shard import (
    _abandoned,
    _Fleet,
    _unit,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: How the AWS CLI reports a ``head-object`` or ``get-object`` of a key that
#: is not there: no ``status.json`` yet, so a submitted job still needs its
#: launch.
_UNSTARTED = fake_completed(returncode=1, stderr="404 Not Found")


def _never_launched(fleet, job):
    """Rewrite ``job``'s entry as a submit that stopped before its launch."""
    document = fleet.read_map()
    for entry in document["shards"]:
        if entry["job_id"] == job:
            entry.update(state="submitted", launch_started_at=None, launched_at=None)
    fleet.map_path.write_text(json.dumps(document))


class _Transport:
    """Over the fixture's fleet: ``download(job)`` runs before each output
    download and may answer it (``None`` delegates to the fleet), ``status(job)``
    may answer a ``status.json`` read itself (``None`` delegates), and
    ``launch(job)`` sees each paid launch. Tests reassign the hooks between runs."""

    def __init__(self, monkeypatch) -> None:
        inner = sb._run_subprocess
        self.download = lambda _job: None
        self.status = lambda _job: None
        self.launch = lambda _job: None

        def transport(argv, timeout_s):
            joined = " ".join(argv)
            if "launch" in argv and "--job" in argv and "--apply" in argv:
                self.launch(argv[argv.index("--job") + 1])
            elif joined.endswith("status.json -"):
                answered = self.status(job_id_of(argv[-2]))
                if answered is not None:
                    return answered
            elif "outputs/" in joined and "--recursive" in joined:
                answered = self.download(job_id_of(joined))
                if answered is not None:
                    return answered
            return inner(argv, timeout_s)

        monkeypatch.setattr(sb, "_run_subprocess", transport)


class _Unstarted:
    """Hooks for one submitted shard (``job``): ``status`` answers ``404`` for
    it until ``launch`` has seen it, so the dispatch confirms it still needs
    its launch; every other job's reads go to the fleet."""

    def __init__(self, job) -> None:
        self.job = job
        self.launched: set[str] = set()

    def status(self, job):
        if job == self.job and job not in self.launched:
            return _UNSTARTED
        return None

    def launch(self, job) -> None:
        self.launched.add(job)


def test_resume_launches_the_outstanding_shard_before_the_harvest_is_done(
    tmp_path, monkeypatch
):
    """Six finished shards whose downloads each take ``d``, and one that was
    never launched. The launch goes out in less than ``F·d/2`` after the
    harvest starts -- collected one at a time, it could not start before
    ``F·d``. Every download is in flight at once, and only the never-launched
    job is launched, under its recorded id."""
    # ``download_s`` is long enough that the harvest's fixed work -- faked
    # transport, netlist capture, checkpoint and map writes -- stays a small
    # fraction of ``F·d/2`` on a loaded host.
    finished, download_s = 6, 3.0
    # The never-launched shard keeps its index, so dispatch reuses its job.
    fleet = _Fleet(tmp_path, monkeypatch, units=finished + 1, hosts=finished + 1)
    _abandoned(fleet)
    outstanding = fleet.job(_unit(0))
    _never_launched(fleet, outstanding)
    launches_before = len(_launches(fleet.runner))
    done = {fleet.job(_unit(index)) for index in range(1, finished + 1)}
    barrier = threading.Barrier(finished, timeout=60)
    timeline: dict[str, object] = {"downloads": []}
    gate = _Unstarted(outstanding)

    def download(job):
        if job not in done:  # the launched shard's own collection, later
            return None
        barrier.wait()
        started = time.monotonic()
        threading.Event().wait(download_s)  # a real wait: the fleet fakes sleep
        timeline["downloads"].append((job, started, time.monotonic()))

    def paid(job):
        gate.launch(job)
        timeline["launch_at"] = time.monotonic()

    wire = _Transport(monkeypatch)
    wire.download, wire.status, wire.launch = download, gate.status, paid
    real_harvest = sbr.harvest_resume_shards

    def timed_harvest(**kwargs):
        timeline.setdefault("harvest_start", time.monotonic())
        return real_harvest(**kwargs)

    monkeypatch.setattr(sbr, "harvest_resume_shards", timed_harvest)

    second = fleet.run(resume=True)

    downloads = timeline["downloads"]
    assert all(corner["status"] == "pass" for corner in second["corners"])
    assert [c["corner_id"] for c in second["corners"]] == [
        _unit(index) for index in range(finished + 1)
    ]
    assert second["environment"]["resume"]["resumed_corners"] == finished
    assert sorted(job for job, _, _ in downloads) == sorted(
        fleet.job(_unit(index)) for index in range(1, finished + 1)
    )
    # Every download overlapped every other: none ended before the last began.
    assert max(start for _, start, _ in downloads) < min(end for _, _, end in downloads)
    assert gate.launched == {outstanding}
    assert len(_launches(fleet.runner)) == launches_before + 1
    first_start = min(start for _, start, _ in downloads)
    last_end = max(end for _, _, end in downloads)
    # The downloads together took about one ``d``, not ``F`` of them.
    assert last_end - first_start < finished * download_s / 2
    # And so the launch went out before ``F·d/2`` had passed.
    assert timeline["launch_at"] < timeline["harvest_start"] + finished * download_s / 2


def test_a_resume_stopped_in_the_harvest_keeps_the_shards_it_collected(
    tmp_path, monkeypatch
):
    """Four finished shards and one never launched. The client stops while the
    third finished shard's download fails and the fourth is still in flight.
    What was collected by then -- the first two, and the fourth once its
    download completed on the way out -- is in ``checkpoint.json`` and
    ``collected`` in the map. The next ``--resume`` into the same ``-o``
    downloads only the rest and launches only the never-launched shard."""
    # The never-launched shard keeps its index, so dispatch reuses its job.
    fleet = _Fleet(tmp_path, monkeypatch, units=5, hosts=5)
    _abandoned(fleet)
    outstanding = fleet.job(_unit(0))
    _never_launched(fleet, outstanding)
    finished = [fleet.job(_unit(index)) for index in range(1, 5)]
    stopped_on, slow = finished[2], finished[3]
    started = threading.Barrier(4, timeout=60)  # every download has begun
    gate = _Unstarted(outstanding)

    def download(job):
        if job in finished:
            started.wait()
            if job == stopped_on:
                raise KeyboardInterrupt("client terminated")
            if job == slow:
                threading.Event().wait(0.5)  # still downloading at the stop

    wire = _Transport(monkeypatch)
    wire.download, wire.status, wire.launch = download, gate.status, gate.launch
    launches_before = len(_launches(fleet.runner))

    with pytest.raises(KeyboardInterrupt):
        fleet.run(resume=True)

    assert gate.launched == set()  # the stop came before any launch
    checkpoint = json.loads((fleet.artifacts / "checkpoint.json").read_text())
    assert set(checkpoint["completed"]) == {_unit(1), _unit(2), _unit(4)}
    assert [fleet.entry(job)["state"] for job in finished] == [
        "collected",
        "collected",
        "launched",
        "collected",
    ]
    assert fleet.entry(outstanding)["state"] == "submitted"

    downloaded: list[str] = []
    wire.download = downloaded.append

    second = fleet.run(resume=True)

    # The harvest re-downloads only the shard it never collected; the
    # never-launched job's own download follows its launch.
    assert downloaded == [stopped_on, outstanding]
    assert [corner["status"] for corner in second["corners"]] == ["pass"] * 5
    assert second["environment"]["resume"]["resumed_corners"] == 4
    assert gate.launched == {outstanding}
    assert len(_launches(fleet.runner)) == launches_before + 1
    assert not fleet.map_path.exists()


@pytest.mark.parametrize("width", [1, 8], ids=["serial", "concurrent"])
def test_a_failed_download_holds_that_shards_units_and_launches_nothing(
    tmp_path, monkeypatch, width
):
    """Four shards: one finished and collected, one finished whose download
    fails, one still running and one whose launch is unconfirmed (left
    ``launching``, its job then read ``running``). The running and the
    unconfirmed shard are polled under their recorded ids and the collected
    one is left alone -- neither is launched again because a sibling's
    download failed. The failed download's units are held under their recorded
    job for a later ``--resume`` (#11010), so nothing at all is launched --
    exactly what a harvest one shard at a time does, whatever order the
    harvest collected in."""
    monkeypatch.setattr(sbh, "HARVEST_MAX_CONCURRENT", width)
    fleet = _Fleet(tmp_path, monkeypatch, units=8, hosts=4)
    _abandoned(fleet)
    collected, failed, running, unconfirmed = [
        fleet.job(_unit(index)) for index in range(0, 8, 2)
    ]
    fleet.scripts[running] = ["running", "running", "done"]
    fleet.set_launching(unconfirmed)
    fleet.scripts[unconfirmed] = ["running", "running", "done"]
    denied = fake_completed(
        "", returncode=1, stderr="download failed: ... An error occurred (AccessDenied)"
    )
    wire = _Transport(monkeypatch)
    wire.download = lambda job: denied if job == failed else None
    launches_before = len(_launches(fleet.runner))

    second = fleet.run(resume=True)

    statuses = [corner["status"] for corner in second["corners"]]
    assert statuses == ["pass", "pass", "error", "error", *["pass"] * 4]
    for corner in second["corners"][2:4]:
        (diagnostic,) = corner["diagnostics"]
        assert diagnostic["code"] == "lost_shard"
        assert failed in diagnostic["message"]
    assert len(_launches(fleet.runner)) == launches_before
    fleet_entries = second["environment"]["remote"]["fleet"]
    assert [
        entry and (entry["job_id"], entry["resumed"]) for entry in fleet_entries
    ] == [(collected, True), None, (running, True), (unconfirmed, True)]
    assert fleet.map_path.exists()


def test_a_stopped_harvest_of_an_adopted_map_checkpoints_only_verified_corners(
    tmp_path, monkeypatch
):
    """Under a legacy adoption (#11555) a corner without worker evidence of its
    drawn seeds must not reach the checkpoint, including through the per-shard
    record a stopped harvest leaves behind: the next ``--resume`` runs it."""

    def mutate(corner, point):
        if point.sample_index == 4:
            corner["monte_carlo"]["seed"] += 1

    campaign = legacy_campaign(tmp_path, monkeypatch, mutate=mutate)
    campaign.fleet.mutate = None  # a replacement job reports faithfully
    unverified = campaign.units[0][4]
    monkeypatch.setattr(sbh, "HARVEST_MAX_CONCURRENT", 1)  # shard 0, then shard 1
    wire = _Transport(monkeypatch)

    def stop(job):
        if job == campaign.jobs[1]:
            raise KeyboardInterrupt("client terminated")

    wire.download = stop

    with pytest.raises(KeyboardInterrupt):
        campaign.run(resume=True, adopt_legacy_fingerprint=True)

    completed = json.loads(campaign.checkpoint_path.read_text())["completed"]
    assert set(campaign.units[0]) - {unverified} <= set(completed)
    assert unverified not in completed

    wire.download = lambda _job: None
    report = campaign.run(resume=True)

    assert passed(report) == all_units(campaign)
    assert unverified in campaign.fleet.uploaded_ids()
