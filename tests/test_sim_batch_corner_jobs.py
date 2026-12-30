"""Issue #11576: a split ``batch`` run's report says which job ran each
corner. The shard map that recorded job-to-units is dropped once the run
completes, and ``environment.remote`` names jobs only at run level, so every
corner report a job's collection returned now carries that ``job_id`` -- and a
corner no job returned a report for carries none. Driven end to end through
``run_sim`` against the intercepted batch transport, with
``options.keep_artifacts`` off (the gap was that only an ``artifacts.*`` path
named the job)."""

from __future__ import annotations

import json
from functools import partial

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_complete
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_corner_jobs import attribute_to_job
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    uploaded_request_of,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_UNITS = [f"default/1.800V/{index}C" for index in range(6)]
_RECORD = sim_batch_complete.COMPLETE_FILENAME


class _Fleet:
    """The intercepted transport. Every uploaded job is answered with a
    report for exactly the units it was sent (recorded in ``ran``), unless a
    hook picks that shard by its units: ``refuse`` (its launch fails, so it
    is lost), ``no_capacity`` (a capacity refusal leaves it unlaunched),
    ``fail`` (its status reads ``failed``) or ``stall`` (its status reads
    ``running``, until ``release`` lets the next read through). ``offline``
    answers nothing, as when the job objects have expired."""

    def __init__(self, monkeypatch):
        self.runner = _FakeRunner()
        self.runner.default = fake_completed(_status("done"))
        _install_fake_batch_transport(monkeypatch, runner=self.runner)
        self.inner = sb._run_subprocess
        self.ran: dict[str, list[str]] = {}
        self.refuse = self.no_capacity = self.fail = self.stall = None
        self.release = False
        self.failed: set[str] = set()
        self.stalled: set[str] = set()
        self.offline = False
        monkeypatch.setattr(sb, "_run_subprocess", self)

    def __call__(self, argv, timeout_s):
        if self.offline:
            return fake_completed("", returncode=1, stderr="NoSuchKey: expired")
        self._register(argv)
        joined = " ".join(argv)
        if joined.endswith("status.json -"):
            job = next((j for j in self.stalled if j in joined), None)
            if job is not None:
                if self.release:
                    self.stalled.discard(job)
                return fake_completed(_status("running"))
            if any(j in joined for j in self.failed):
                return fake_completed(_status("failed", exit_code="1"))
        return self.inner(argv, timeout_s)

    def _register(self, argv):
        """Record an uploaded shard job and arm its hooks."""
        captured = uploaded_request_of(argv)
        if captured is None:
            return
        document, job = captured
        points = sim._corner_points_from_wire(document["_explicit_points"])
        ids = [point.corner_id for point in points]
        self.ran[job] = ids
        self.runner.outputs_by_job[job] = {"report.json": _sim_report(points=points)}
        if self.refuse is not None and self.refuse(ids):
            self.runner.queue(
                f"launch --job {job} --apply",
                fake_completed(returncode=1, stderr="create-fleet refused"),
            )
        if self.no_capacity is not None and self.no_capacity(ids):
            self.runner.queue(
                f"launch --job {job} --apply",
                fake_completed(returncode=1, stderr=_CAPACITY_REFUSAL),
            )
        if self.fail is not None and self.fail(ids):
            self.failed.add(job)
        if self.stall is not None and self.stall(ids):
            self.stalled.add(job)

    def owner(self) -> dict[str, str]:
        """``{corner_id: job_id}`` for every unit every job was sent."""
        return {unit: job for job, units in self.ran.items() for unit in units}


def _request(tmp_path, **batch):
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path, corners={"supply_v": {"vdd": [1.8]}, "temperature_c": list(range(6))}
    )
    request["batch"].update({"max_units_per_job": 2, **batch})
    return _write_request(tmp_path, request), tmp_path / "artifacts"


def _named(report) -> dict[str, str]:
    """``{corner_id: job_id}`` for the corners that name a job."""
    return {c["corner_id"]: c["job_id"] for c in report["corners"] if "job_id" in c}


def _all_named(report) -> dict[str, str]:
    named = _named(report)
    assert len(named) == len(report["corners"])
    return named


def _statuses(report) -> list[str]:
    return [corner["status"] for corner in report["corners"]]


def test_attribute_to_job_copies_each_corner_and_passes_the_rest_through():
    original = {"corner_id": "a", "job_id": "worker-wrote-this"}
    result = ([original, {"corner_id": "b"}], "46", {"job_id": "klt-sim-1"})

    corners, engine_version, environment = attribute_to_job(result, "klt-sim-1")

    assert corners == [
        {"corner_id": "a", "job_id": "klt-sim-1"},
        {"corner_id": "b", "job_id": "klt-sim-1"},
    ]
    assert (engine_version, environment) == ("46", {"job_id": "klt-sim-1"})
    assert original["job_id"] == "worker-wrote-this"  # the collected report is intact


def test_each_corner_names_the_job_that_ran_it(tmp_path, monkeypatch):
    fleet = _Fleet(monkeypatch)
    path, artifacts = _request(tmp_path)

    report = sim.run_sim(str(path), artifacts_dir=str(artifacts))

    assert _statuses(report) == ["pass"] * 6 and len(fleet.ran) == 3
    assert list(_all_named(report)) == _UNITS
    assert _named(report) == fleet.owner()
    # Structured data alone: no artifact was kept, so no path names a job.
    assert all(corner["artifacts"]["log"] is None for corner in report["corners"])
    assert not (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    remote = report["environment"]["remote"]
    assert sorted(remote["job_ids"]) == sorted(fleet.ran)
    record = json.loads((artifacts / _RECORD).read_text())
    assert {c["corner_id"]: c["job_id"] for c in record["corners"]} == fleet.owner()


def test_a_lost_shards_corners_name_no_job(tmp_path, monkeypatch):
    fleet = _Fleet(monkeypatch)
    fleet.refuse = lambda ids: _UNITS[2] in ids
    path, artifacts = _request(tmp_path)

    report = sim.run_sim(str(path), artifacts_dir=str(artifacts))

    lost = next(job for job, units in fleet.ran.items() if _UNITS[2] in units)
    assert [corner["corner_id"] for corner in report["corners"]] == _UNITS
    assert _named(report) == {
        unit: job for unit, job in fleet.owner().items() if job != lost
    }
    for corner in report["corners"][2:4]:
        assert "job_id" not in corner
        assert [d["code"] for d in corner["diagnostics"]] == ["lost_shard"]
    # Nor does the run level list it as a shard that returned.
    assert lost not in report["environment"]["remote"]["job_ids"]


def test_a_replayed_completion_record_keeps_each_corners_job(
    tmp_path, monkeypatch, capsys
):
    fleet = _Fleet(monkeypatch)
    path, artifacts = _request(tmp_path)
    first = sim.run_sim(str(path), artifacts_dir=str(artifacts))
    owner = fleet.owner()
    launches = len(_launches(fleet.runner))
    fleet.ran.clear()
    fleet.offline = True

    second = sim.run_sim(str(path), artifacts_dir=str(artifacts), resume=True)

    assert fleet.ran == {} and len(_launches(fleet.runner)) == launches
    assert _all_named(second) == _all_named(first) == owner
    assert "reused all 6 unit(s) of a completed run" in capsys.readouterr().err


def test_a_record_written_before_the_field_is_reused_without_guessing(
    tmp_path, monkeypatch
):
    fleet = _Fleet(monkeypatch)
    path, artifacts = _request(tmp_path)
    first = sim.run_sim(str(path), artifacts_dir=str(artifacts))
    record_path = artifacts / _RECORD
    record = json.loads(record_path.read_text())
    for corner in record["corners"]:
        corner.pop("job_id")
    record_path.write_text(json.dumps(record))
    fleet.offline = True

    second = sim.run_sim(str(path), artifacts_dir=str(artifacts), resume=True)

    assert _statuses(second) == _statuses(first) == ["pass"] * 6
    assert [corner["corner_id"] for corner in second["corners"]] == _UNITS
    # Absent, not inferred from the run-level job list.
    assert _named(second) == {}
    remote = second["environment"]["remote"]
    assert remote["job_ids"] == first["environment"]["remote"]["job_ids"]
    assert len(remote["job_ids"]) == 3


def test_resume_names_the_earlier_job_and_each_new_one(tmp_path, monkeypatch):
    """An interrupted split run, finished with ``--resume``: the harvested
    shard's corners keep the job that ran them in the earlier run, and the
    units whose job failed name the new jobs this resume sent them under."""
    fleet = _Fleet(monkeypatch)
    fleet.fail = lambda ids: _UNITS[2] in ids
    path, artifacts = _request(tmp_path, max_units_per_job=3)

    def run(**kwargs):
        return sim.run_sim(str(path), artifacts_dir=str(artifacts), hosts=2, **kwargs)

    first = run()
    assert _statuses(first) == ["error"] * 3 + ["pass"] * 3
    (failed_job,) = fleet.failed
    harvested_job = next(job for job in fleet.ran if job != failed_job)
    assert _all_named(first) == fleet.owner()  # a failed job's report names it too
    earlier = dict(fleet.ran)
    fleet.fail = None
    fleet.ran.clear()

    second = run(resume=True)

    assert _statuses(second) == ["pass"] * 6
    attributed = _all_named(second)
    assert fleet.ran and set(fleet.ran).isdisjoint(earlier)
    expected = {unit: harvested_job for unit in earlier[harvested_job]}
    assert attributed == {**expected, **fleet.owner()}
    entries = second["environment"]["remote"]["fleet"]
    assert entries[0]["job_id"] == harvested_job
    assert {entry["job_id"] for entry in entries[1:]} == set(fleet.ran)


def test_a_checkpointed_corner_keeps_its_job_after_that_job_left_the_fleet(
    tmp_path, monkeypatch
):
    """A ``--resume`` that is itself interrupted keeps its finished corners in
    ``checkpoint.json``; the run that finally completes reuses them without
    harvesting, so their jobs are absent from its ``fleet[]``. The corner
    still names the job that ran it, two runs earlier."""
    fleet = _Fleet(monkeypatch)
    fleet.fail = lambda ids: _UNITS[0] in ids
    path, artifacts = _request(tmp_path, max_units_per_job=3)

    def run():
        return sim.run_sim(
            str(path), artifacts_dir=str(artifacts), hosts=2, resume=True
        )

    assert _statuses(run()) == ["error"] * 3 + ["pass"] * 3
    first = fleet.owner()
    first_job = first[_UNITS[5]]
    assert (artifacts / "checkpoint.json").exists()
    fleet.ran.clear()

    assert _statuses(run()) == ["error"] * 2 + ["pass"] * 4
    second_job = next(job for job, units in fleet.ran.items() if _UNITS[2] in units)
    fleet.ran.clear()
    fleet.fail = None

    third = run()

    assert _statuses(third) == ["pass"] * 6
    assert sorted(fleet.owner()) == _UNITS[:2]  # only the last two units ran
    assert _all_named(third) == {
        **fleet.owner(),
        _UNITS[2]: second_job,
        **dict.fromkeys(_UNITS[3:], first_job),
    }
    listed = [entry["job_id"] for entry in third["environment"]["remote"]["fleet"]]
    assert sorted(listed) == sorted(fleet.ran)  # the earlier jobs left the run level
    assert {first_job, second_job}.isdisjoint(third["environment"]["remote"]["job_ids"])


def test_a_shard_resubmitted_under_a_new_id_names_only_the_new_one(
    tmp_path, monkeypatch, capsys
):
    """The first run gives up on a shard whose job is still ``running``; by
    the resume its outputs are gone, so the re-attach is replaced by a fresh
    job. The corner names the job whose results it carries, never the one
    that was paid for and lost."""
    fleet = _Fleet(monkeypatch)
    fleet.stall = lambda ids: _UNITS[3] in ids
    path, artifacts = _request(tmp_path, poll_timeout_s=0)
    first = sim.run_sim(str(path), artifacts_dir=str(artifacts))
    stalled_job = next(iter(fleet.stalled))
    assert _all_named(first) == fleet.owner()
    codes = [c["diagnostics"][0]["code"] for c in first["corners"][2:4]]
    assert codes == ["batch_poll_timeout"] * 2  # the job the report is about
    fleet.runner.outputs_by_job[stalled_job] = {}
    fleet.stall = None
    fleet.release = True
    fleet.ran.clear()

    second = sim.run_sim(str(path), artifacts_dir=str(artifacts), resume=True)

    assert _statuses(second) == ["pass"] * 6
    assert "submitting that shard again" in capsys.readouterr().err
    (replacement,) = fleet.ran
    assert replacement != stalled_job
    attributed = _all_named(second)
    assert {attributed[unit] for unit in _UNITS[2:4]} == {replacement}
    assert stalled_job not in attributed.values()


def test_an_unlaunched_shard_names_its_job_once_that_job_runs_it(tmp_path, monkeypatch):
    fleet = _Fleet(monkeypatch)
    fleet.no_capacity = lambda ids: True
    path, artifacts = _request(tmp_path, capacity_retries=0)
    first = sim.run_sim(str(path), artifacts_dir=str(artifacts))

    assert _named(first) == {}  # no job produced these reports
    assert {d["code"] for c in first["corners"] for d in c["diagnostics"]} == {
        "lost_shard"
    }
    assert first["environment"]["remote"]["unlaunched_shards"] == 3
    owner = fleet.owner()
    fleet.ran.clear()

    second = sim.run_sim(str(path), artifacts_dir=str(artifacts), resume=True)

    assert _statuses(second) == ["pass"] * 6
    assert fleet.ran == {}  # the same jobs were launched, nothing re-uploaded
    assert _all_named(second) == owner


def test_attach_by_id_scopes_a_failed_job_to_its_resumed_shard(tmp_path, monkeypatch):
    fleet = _Fleet(monkeypatch)
    fleet.fail = lambda units: _UNITS[2] in units
    path, artifacts = _request(tmp_path, max_units_per_job=3)
    sim.run_sim(str(path), artifacts_dir=str(artifacts), hosts=2)
    fleet.ran.clear()
    sim.run_sim(str(path), artifacts_dir=str(artifacts), hosts=2, resume=True)
    job_id = fleet.owner()[_UNITS[2]]
    assert fleet.ran[job_id] == [_UNITS[2]]

    report = sim.run_sim(str(path), artifacts_dir=str(artifacts), attach_job_id=job_id)

    assert _all_named(report) == {_UNITS[2]: job_id}
    assert report["corners"][0]["diagnostics"][0]["code"] == "batch_job_failed"


@pytest.mark.parametrize("evidence", ["none", "map", "status"])
def test_attach_timeout_uses_the_shards_launch_evidence(
    tmp_path, monkeypatch, evidence
):
    fleet = _Fleet(monkeypatch)
    if evidence == "map":
        fleet.stall = lambda units: _UNITS[2] in units
    else:
        fleet.no_capacity = lambda units: _UNITS[2] in units
    path, artifacts = _request(tmp_path, capacity_retries=0, poll_timeout_s=0)
    sim.run_sim(str(path), artifacts_dir=str(artifacts))
    job_id = fleet.owner()[_UNITS[2]]
    fleet.stalled.clear()
    response = (
        fake_completed(_status("running"))
        if evidence == "status"
        else fake_completed(returncode=1, stderr="NoSuchKey")
    )
    fleet.runner.queue(f"{job_id}/status.json -", response)
    launches = len(_launches(fleet.runner))

    report = sim.run_sim(str(path), artifacts_dir=str(artifacts), attach_job_id=job_id)

    assert len(_launches(fleet.runner)) == launches
    assert [corner["corner_id"] for corner in report["corners"]] == _UNITS[2:4]
    assert {c["diagnostics"][0]["code"] for c in report["corners"]} == {
        "batch_poll_timeout"
    }
    assert report["environment"]["remote"]["state"] == (
        "running" if evidence == "status" else None
    )
    expected = {} if evidence == "none" else dict.fromkeys(_UNITS[2:4], job_id)
    assert _named(report) == expected


@pytest.mark.parametrize("receipt", ["kept", "gone", "unmatched"])
def test_attach_after_the_map_is_gone_covers_only_what_the_job_was_sent(
    tmp_path, monkeypatch, capsys, receipt
):
    """A completed run drops the map; only the shard's own receipt still says
    which units a failed job was sent."""
    fleet = _Fleet(monkeypatch)
    fleet.fail = lambda units: _UNITS[2] in units
    path, artifacts = _request(tmp_path, max_units_per_job=3)
    run = partial(sim.run_sim, str(path), artifacts_dir=str(artifacts))
    run(hosts=2)
    (job_id,) = fleet.failed
    fleet.fail = None
    assert _statuses(run(hosts=2, resume=True)) == ["pass"] * 6
    assert not (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    record = artifacts / f"batch-receipt-{job_id}.json"
    if receipt == "gone":
        record.unlink()
    elif receipt == "unmatched":
        document = {**json.loads(record.read_text()), "units_sha256": "0" * 64}
        record.write_text(json.dumps(document))
        with pytest.raises(sim.SimError) as refused:
            run(attach_job_id=job_id)
        assert refused.value.code == sb.BATCH_SHARD_MANIFEST_CODE
        return

    report = run(attach_job_id=job_id)

    codes = {c["diagnostics"][0]["code"] for c in report["corners"]}
    assert codes == {"batch_job_failed"}
    notice = capsys.readouterr().err
    if receipt == "kept":
        assert _all_named(report) == dict.fromkeys(_UNITS[:3], job_id)
        assert report["environment"]["remote"]["shard"] == {
            "unit_start": 0,
            "unit_count": 3,
            "request_unit_count": 6,
        }
        assert f"the job's submit receipt in {artifacts} narrows" in notice
        assert "collects the whole request" not in notice
        # The shard that passed is narrowed the same way.
        sibling = fleet.owner()[_UNITS[5]]
        assert _all_named(run(attach_job_id=sibling)) == dict.fromkeys(
            _UNITS[3:], sibling
        )
    else:  # nothing says what the job was sent, so no row claims it
        assert "shard" not in report["environment"]["remote"]
        assert len(report["corners"]) == 6 and _named(report) == {}


@pytest.mark.parametrize("launched", [False, True])
def test_attach_timeout_without_a_map_needs_evidence_the_job_launched(
    tmp_path, monkeypatch, launched
):
    runner = _FakeRunner()
    for _ in range(4):
        runner.queue("status.json -", fake_completed(returncode=1, stderr="NoSuchKey"))
    if not launched:
        runner.queue(
            "launch --job", fake_completed(returncode=1, stderr=_CAPACITY_REFUSAL)
        )
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _batch_request(tmp_path, corners={"temperature_c": [27, 28]})
    request["batch"].update({"capacity_retries": 0, "poll_timeout_s": 0})
    path = str(_write_request(tmp_path, request))
    run = partial(sim.run_sim, path, artifacts_dir=str(tmp_path / "out"))
    if launched:
        run()
    else:
        with pytest.raises(sim.SimError):
            run()
    (launch,) = _launches(runner)
    job_id = launch[3]
    assert job_id.startswith("klt-sim-")

    report = run(attach_job_id=job_id)

    codes = [c["diagnostics"][0]["code"] for c in report["corners"]]
    assert codes == ["batch_poll_timeout"] * 2
    assert report["environment"]["remote"]["state"] is None
    assert _named(report) == (
        {c["corner_id"]: job_id for c in report["corners"]} if launched else {}
    )


def test_a_single_job_names_itself_on_every_corner(tmp_path, monkeypatch):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(("tt_1.800_27", "tt_1.800_28"))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _batch_request(tmp_path, corners={"temperature_c": [27, 28]})

    report = sim.run_sim(
        str(_write_request(tmp_path, request)), artifacts_dir=str(tmp_path / "out")
    )

    job_id = report["environment"]["remote"]["job_id"]
    assert "fleet" not in report["environment"]["remote"]
    assert [corner["job_id"] for corner in report["corners"]] == [job_id, job_id]
