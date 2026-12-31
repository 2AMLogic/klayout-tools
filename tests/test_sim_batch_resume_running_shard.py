"""``--resume`` keeps a shard whose job is still running (issue #10613).

The harvest collects what is already terminal and leaves a running shard
outstanding. Dispatch then split the outstanding units again under ``hosts``,
so once a sibling had finished that shard no longer sat at its recorded index
with its recorded units: its entry did not match, and its units were launched
a second time. Dispatch now keeps every such shard's recorded job id and unit
list and polls its job. Every test here goes through ``run_sim`` against the
fake S3 transport: nothing calls the cloud. The plan one layer down is in
test_sim_batch_resume_plan.py.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from helpers.subprocess_fakes import fake_completed, job_id_of, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_harvest as sbh
from klayout_tools import sim_batch_resume_status as sbrs
from klayout_tools.cli.sim_cmd import _exit_code_for
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_launching_unstarted import (
    _install_per_job_clocks,
    _submit_two_shards_with_shard1_state,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: Three fake poll intervals of ``POLL_INTERVAL_S``: the first run gives up.
POLL_TIMEOUT_S = 90.0
POLL_INTERVAL_S = 30.0
#: A ``status.json`` read that fails: there is none yet, or the read is
#: throttled.
UNREADABLE = "?"
THROTTLED = "~"
_FAILED_READS = {
    UNREADABLE: "404 Not Found",
    THROTTLED: "An error occurred (SlowDown) when calling the GetObject operation",
}
#: How the AWS CLI reports a ``head-object`` of a key that is not there.
_NO_SUCH_OBJECT = (
    "An error occurred (404) when calling the HeadObject operation: Not Found"
)


def _unit(index: int) -> str:
    return f"default/1.800V/{index}C"


def _codes(report):
    return {d["code"] for c in report["corners"] for d in c["diagnostics"]}


def _fleet(report):
    return report["environment"]["remote"]["fleet"]


def _entries(*jobs):
    return [(job["job_id"], job["resumed"]) for job in jobs]


class _Fleet:
    """A fake fleet behind ``run_sim``: submit and launch as usual, and a
    per-job *script* of what each ``status.json`` read answers. A job's script
    is consumed by its reads within one run and its last state repeats; a job
    without one answers ``default``. ``absent`` names the jobs whose
    ``job.json`` is gone. ``holder`` is the oracle for which job last received
    each unit."""

    def __init__(self, tmp_path, monkeypatch, *, units, hosts, cap=None):
        self.runner = _FakeRunner()
        self.runner.default = fake_completed(_status("done"))
        _install_fake_batch_transport(monkeypatch, runner=self.runner)
        _install_per_job_clocks(monkeypatch)
        monkeypatch.setattr(sbh, "_STATUS_READ_BACKOFF_S", 0)
        #: The pauses a harvest took before reading an interrupted job again.
        self.grace_waits: list[float] = []
        clock = SimpleNamespace(sleep=self.grace_waits.append)
        monkeypatch.setattr(sbrs, "time", clock)
        self.default = ["done"]
        self.scripts: dict[str, list[str]] = {}
        self.absent: set[str] = set()
        self.reads: dict[str, int] = {}
        self.holder: dict[str, str] = {}
        self.submitted: list[list[str]] = []
        inner = sb._run_subprocess

        def transport(argv, timeout_s):
            captured = uploaded_request_of(argv)
            if captured is not None:
                document, job = captured
                ids = [
                    point.corner_id
                    for point in sim._corner_points_from_wire(
                        document["_explicit_points"]
                    )
                ]
                self.runner.outputs_by_job[job] = {
                    "report.json": _sim_report(corner_ids=tuple(ids))
                }
                self.submitted.append(ids)
                self.holder.update({unit: job for unit in ids})
            joined = " ".join(argv)
            if joined.endswith("status.json -"):
                return self._status(job_id_of(argv[-2]))
            if self._absent(argv, joined):
                return fake_completed("", returncode=254, stderr=_NO_SUCH_OBJECT)
            return inner(argv, timeout_s)

        monkeypatch.setattr(sb, "_run_subprocess", transport)
        _write_body(tmp_path)
        request = _batch_request(
            tmp_path,
            corners={"supply_v": {"vdd": [1.8]}, "temperature_c": list(range(units))},
        )
        request["batch"].update(poll_interval_s=POLL_INTERVAL_S, poll_timeout_s=90.0)
        if cap is not None:
            request["batch"]["max_units_per_job"] = cap
        self.path = _write_request(tmp_path, request)
        self.artifacts = tmp_path / "artifacts"
        self.map_path = self.artifacts / sb.BATCH_SHARDS_FILENAME
        self.hosts = hosts

    def _absent(self, argv, joined):
        """Whether ``argv`` looks a job up that is gone: its ``head-object``
        probe or a read of its ``job.json``."""
        looked_up = "head-object" in argv or joined.endswith("/job.json -")
        return looked_up and any(f"/{job}/job.json" in joined for job in self.absent)

    def _status(self, job):
        self.reads[job] = self.reads.get(job, 0) + 1
        script = self.scripts.get(job, self.default)
        state = script[min(self.reads[job], len(script)) - 1]
        if state in _FAILED_READS:
            return fake_completed("", returncode=1, stderr=_FAILED_READS[state])
        failed = {"exit_code": "1"} if state == "failed" else {}
        return fake_completed(_status(state, job_id=job, **failed))

    def job(self, *units):
        """The one job that last received exactly these units."""
        (job,) = {self.holder[unit] for unit in units}
        return job

    def read_map(self):
        return json.loads(self.map_path.read_text())

    def entry(self, job):
        """The map entry of ``job``."""
        (entry,) = [e for e in self.read_map()["shards"] if e["job_id"] == job]
        return entry

    def set_launching(self, job):
        """Rewrite ``job``'s entry as a submit that stopped mid-launch."""
        document = self.read_map()
        for entry in document["shards"]:
            if entry["job_id"] == job:
                entry.update(state="launching", launched_at=None)
        self.map_path.write_text(json.dumps(document))

    def run(self, **options):
        self.reads = {}
        return sim.run_sim(
            str(self.path),
            artifacts_dir=str(self.artifacts),
            hosts=self.hosts,
            **options,
        )


def _abandoned(fleet):
    """The first run: every shard is launched, then the client gives up
    polling while each job is still ``running``."""
    fleet.default = ["running"]
    first = fleet.run()
    assert _exit_code_for(first, False) == 4
    assert _codes(first) == {"batch_poll_timeout"}
    assert len(fleet.submitted) == len(_launches(fleet.runner))
    fleet.default = ["done"]
    return first


@pytest.mark.parametrize(
    ("units", "hosts"), [(4, 2), (2, 2), (6, 3)], ids=["2x4", "2x2", "3x6"]
)
def test_resume_polls_a_running_shard_instead_of_launching_it_again(
    tmp_path, monkeypatch, units, hosts
):
    """The report's table: the first shard is done by the resume and the
    others are still running. The done one is harvested, each running one is
    polled under its recorded job id, and nothing is launched or uploaded
    again."""
    fleet = _Fleet(tmp_path, monkeypatch, units=units, hosts=hosts)
    first = _abandoned(fleet)
    size = units // hosts
    done = fleet.job(_unit(0))
    running = [fleet.job(_unit(index)) for index in range(size, units, size)]
    for job in running:
        fleet.scripts[job] = ["running", "running", "done"]
    launches = len(_launches(fleet.runner))

    second = fleet.run(resume=True)

    assert len(_launches(fleet.runner)) == launches
    assert len(fleet.submitted) == hosts
    assert [c["corner_id"] for c in second["corners"]] == [
        c["corner_id"] for c in first["corners"]
    ]
    assert all(c["status"] == "pass" for c in second["corners"])
    assert _entries(*_fleet(second)) == [
        (done, True),
        *[(job, True) for job in running],
    ]
    assert [fleet.reads[job] for job in running] == [3] * len(running)
    assert not fleet.map_path.exists()


@pytest.mark.parametrize(("units", "cap"), [(4, 2), (2, 1)], ids=["4x2", "2x1"])
def test_a_running_shard_keeps_its_job_on_the_single_job_path(
    tmp_path, monkeypatch, units, cap
):
    """A ``max_units_per_job`` split with one job's worth of units left takes
    the single-job path. It used to read the receipt only and submit again;
    it now re-attaches to the recorded shard."""
    fleet = _Fleet(tmp_path, monkeypatch, units=units, hosts=1, cap=cap)
    first = _abandoned(fleet)
    done, running = fleet.job(_unit(0)), fleet.job(_unit(units - 1))
    fleet.scripts[running] = ["running", "done"]
    launches = len(_launches(fleet.runner))

    second = fleet.run(resume=True)

    assert len(_launches(fleet.runner)) == launches
    assert len(fleet.submitted) == 2
    assert [c["corner_id"] for c in second["corners"]] == [
        c["corner_id"] for c in first["corners"]
    ]
    assert all(c["status"] == "pass" for c in second["corners"])
    assert _entries(*_fleet(second)) == [(done, True), (running, True)]
    assert fleet.reads[running] == 2  # probed, then collected
    assert not fleet.map_path.exists()


def test_resume_polls_a_shard_whose_status_the_harvest_could_not_read(
    tmp_path, monkeypatch, capsys
):
    """``status unreadable`` is the same bug: the shard keeps its job and the
    dispatch's own poll reads it."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    done, running = fleet.job(_unit(0)), fleet.job(_unit(2))
    fleet.scripts[running] = [UNREADABLE] * sbh._STATUS_READ_ATTEMPTS + [
        "running",
        "done",
    ]
    launches = len(_launches(fleet.runner))

    second = fleet.run(resume=True)

    assert len(_launches(fleet.runner)) == launches
    assert all(c["status"] == "pass" for c in second["corners"])
    assert _entries(*_fleet(second)) == [(done, True), (running, True)]
    assert (
        f"--resume did not harvest shard 1 (job {running}): status unreadable"
        in capsys.readouterr().err
    )


def test_a_running_shard_that_outlasts_the_resume_stays_in_the_map(
    tmp_path, monkeypatch
):
    """The poll gives up again: the map still lists the job by id and unit
    list, and the next ``--resume`` harvests it. Nothing is launched twice."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    running = fleet.job(_unit(2))
    fleet.scripts[running] = ["running"]
    launches = len(_launches(fleet.runner))

    first = fleet.run(resume=True)

    assert _exit_code_for(first, False) == 4
    assert _codes(first) == {"batch_poll_timeout"}
    assert len(_launches(fleet.runner)) == launches
    (entry,) = [e for e in fleet.read_map()["shards"] if e["job_id"] == running]
    assert (entry["state"], entry["units"]) == ("launched", [_unit(2), _unit(3)])

    fleet.scripts[running] = ["done"]

    second = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in second["corners"])
    assert len(_launches(fleet.runner)) == launches
    assert len(fleet.submitted) == 2
    assert fleet.reads[running] == 1  # the harvest probe collected it


def test_only_a_failed_shards_units_are_launched_again(tmp_path, monkeypatch):
    """One done, one running and one failed shard: the failed job's units are
    split under the hosts the running shard leaves free."""
    fleet = _Fleet(tmp_path, monkeypatch, units=6, hosts=3)
    _abandoned(fleet)
    done, running, failed = (
        fleet.job(_unit(0)),
        fleet.job(_unit(2)),
        fleet.job(_unit(4)),
    )
    fleet.scripts[running] = ["running", "running", "done"]
    fleet.scripts[failed] = ["failed"]
    launches = len(_launches(fleet.runner))

    second = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in second["corners"])
    assert len(_launches(fleet.runner)) == launches + 2
    assert sorted(fleet.submitted[3:]) == [[_unit(4)], [_unit(5)]]
    assert _entries(*_fleet(second))[:2] == [(done, True), (running, True)]
    assert [job["resumed"] for job in _fleet(second)[2:]] == [False, False]
    assert {fleet.job(_unit(4)), fleet.job(_unit(5))}.isdisjoint({failed})


def test_a_shard_whose_job_is_gone_is_submitted_again_once(tmp_path, monkeypatch):
    """A confirmed missing ``job.json`` is the one unreadable case that cannot
    be polled: its recorded group is submitted once under a new id."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    gone = fleet.job(_unit(2))
    fleet.scripts[gone] = [UNREADABLE]
    fleet.absent.add(gone)
    launches = len(_launches(fleet.runner))

    second = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in second["corners"])
    assert len(_launches(fleet.runner)) == launches + 1
    assert fleet.submitted[2:] == [[_unit(2), _unit(3)]]
    assert fleet.job(_unit(2), _unit(3)) != gone
    assert not fleet.map_path.exists()


@pytest.mark.parametrize(
    ("units", "before", "after"), [(4, 2, 4), (8, 4, 2)], ids=["2-then-4", "4-then-2"]
)
def test_resume_with_another_hosts_count_keeps_every_running_shard(
    tmp_path, monkeypatch, units, before, after
):
    """Changing ``--hosts`` between the runs has the same cause: the recorded
    groups stay, so each running job is polled, whatever the new count. No
    shard is terminal at the harvest, so its probe record alone says so."""
    fleet = _Fleet(tmp_path, monkeypatch, units=units, hosts=before)
    _abandoned(fleet)
    fleet.default = ["running", "running", "done"]
    fleet.hosts = after
    launches = len(_launches(fleet.runner))

    second = fleet.run(resume=True)

    assert len(_launches(fleet.runner)) == launches
    assert all(c["status"] == "pass" for c in second["corners"])
    assert [job["resumed"] for job in _fleet(second)] == [True] * before


def test_a_launching_shard_is_relaunched_under_its_id_by_the_same_resume(
    tmp_path, monkeypatch, capsys
):
    """Issue #9100's bound still holds while the launch may still land, and
    since #11574 the same ``--resume`` then acts on it: a ``launching`` shard
    whose launch began long ago and that published no status, with no
    instance to show for it, is launched again under its recorded job id
    once the inventory and the status have been checked. No second
    ``--resume`` is needed, and nothing is submitted under a new id."""
    runner, req_path, artifacts_dir, manifest_path, shards = (
        _submit_two_shards_with_shard1_state(tmp_path, monkeypatch, "launching")
    )
    relaunching = shards[1]["job_id"]
    document = json.loads(open(manifest_path, encoding="utf-8").read())
    for entry in document["shards"]:
        if entry["job_id"] == relaunching:
            entry["launch_started_at"] = "2020-01-01T00:00:00+00:00"
    with open(manifest_path, "w", encoding="utf-8") as handle:
        json.dump(document, handle)
    inner = sb._run_subprocess
    hidden = {"on": True}

    def _starts_once_relaunched(argv, timeout_s):
        if hidden["on"] and f"{relaunching}/status.json" in " ".join(argv):
            return fake_completed("", returncode=1, stderr="404 Not Found")
        result = inner(argv, timeout_s)
        if "launch" in argv and "--apply" in argv and relaunching in argv:
            hidden["on"] = False
        return result

    monkeypatch.setattr(sb, "_run_subprocess", _starts_once_relaunched)
    launches = len(runner.argvs_matching("launch", "--apply"))

    report = sim.run_sim(str(req_path), artifacts_dir=artifacts_dir, resume=True)

    assert _exit_code_for(report, False) == 0
    assert all(c["status"] == "pass" for c in report["corners"])
    relaunched = runner.argvs_matching("launch", "--apply")[launches:]
    assert [argv[3] for argv in relaunched] == [relaunching]
    assert not os.path.exists(manifest_path)
    assert "had been submitted but never launched; launched it" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize("read", [UNREADABLE, THROTTLED], ids=["queued", "throttled"])
@pytest.mark.parametrize("sibling", ["done", "running", None])
def test_a_launched_shard_without_a_status_is_polled_by_every_resume(
    tmp_path, monkeypatch, read, sibling
):
    """A ``launched`` job was paid for. While it is still queued, or its status
    reads fail, each ``--resume`` waits for it again and none launches its
    units; the one that finds it done collects it. ``None``: the sibling
    cannot be read either."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    fleet.default = [read]
    assert _codes(fleet.run()) == {"batch_poll_timeout"}
    other, silent = fleet.job(_unit(0)), fleet.job(_unit(2))
    fleet.scripts = {other: [sibling or read], silent: [read]}
    launches = len(_launches(fleet.runner))

    for _ in range(2):
        report = fleet.run(resume=True)

        assert _exit_code_for(report, False) == 4
        assert len(_launches(fleet.runner)) == launches
        entry = fleet.entry(silent)
        assert (entry["state"], entry["units"]) == ("launched", [_unit(2), _unit(3)])
        assert entry["launched_at"]

    fleet.scripts = {other: ["done"], silent: ["done"]}

    last = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in last["corners"])
    assert len(_launches(fleet.runner)) == launches
    assert len(fleet.submitted) == 2


def test_a_launching_shard_later_read_running_is_not_launched_again(
    tmp_path, monkeypatch
):
    """A ``launching`` shard an earlier client stamped as waited out keeps
    its job (issue #11574): the stamp counts for nothing. Once a resume reads
    that job ``running``, the stamp is cleared and the entry is ``launched``.
    A status read that fails after that starts a new wait, never a second
    launch or a new job."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    late = fleet.job(_unit(2))
    fleet.set_launching(late)
    document = fleet.read_map()
    for entry in document["shards"]:
        if entry["job_id"] == late:
            entry["unstarted_waited_at"] = "2026-12-01T00:00:00+00:00"
    fleet.map_path.write_text(json.dumps(document))
    launches = len(_launches(fleet.runner))

    fleet.scripts[late] = ["running"]
    fleet.run(resume=True)
    entry = fleet.entry(late)
    assert (entry["state"], entry["job_id"]) == ("launched", late)
    assert entry["unstarted_waited_at"] is None
    assert entry["launched_at"]

    fleet.scripts[late] = [UNREADABLE] * sbh._STATUS_READ_ATTEMPTS + ["done"]
    last = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in last["corners"])
    assert len(_launches(fleet.runner)) == launches
    assert len(fleet.submitted) == 2
