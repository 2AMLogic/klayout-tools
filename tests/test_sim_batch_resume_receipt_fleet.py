"""`klt sim --resume --hosts N` after an unsharded `batch` run recorded one
job in its submit receipt (issue #10663), end to end through `run_sim`
against the fake transport.

The first run dispatched the whole grid as one job and gave up polling it,
so its receipt names a job that may still be running every corner. The
`--resume` that raises the host count used to take the shard path, which
never read the receipt: it opened a fresh shard map and paid for one new job
per shard. It now follows the recorded job -- collected once `done`, polled
while live or unreadable -- and launches nothing; only a spent job hands its
units to the shard dispatch, which submits each once. Split from
test_sim_batch.py to keep both under the per-file size ratchet.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from helpers.batch_launch_fakes import PaidFleet
from helpers.subprocess_fakes import fake_completed, job_id_of, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_history import _utc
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

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _receipt_fleet_fixture(tmp_path, monkeypatch):
    """A `run_sim`-level batch run over four temperature units against the
    fake S3 transport, sharing one artifacts dir.

    Every job's collected report covers the units its upload names (the whole
    grid for an unsharded job, its explicit points for a shard). A job in
    `states` answers each of its `status.json` reads with that state, a job
    in `unreadable` with a failed read, and every other job with
    `default_state`; a job in `gone` has no `job.json`, as an expired or
    never-submitted one would not. `uploads` maps each job id to the corner
    ids it was submitted for.
    """
    runner = _FakeRunner()
    runner.default = fake_completed(_status("running"))
    inner = _install_fake_batch_transport(monkeypatch, runner=runner)
    states: dict[str, str] = {}
    unreadable: set[str] = set()
    gone: set[str] = set()
    uploads: dict[str, list[str]] = {}
    grid = SimpleNamespace(ids=[], default_state="running")

    def _transport(argv, timeout_s):
        joined = " ".join(argv)
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            points = sim._corner_points_from_wire(
                document.get("_explicit_points") or []
            )
            ids = [point.corner_id for point in points] or list(grid.ids)
            uploads[job_id] = ids
            runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(corner_ids=tuple(ids))
            }
        if "head-object" in argv and any(
            f"jobs/{job}/job.json" in joined for job in gone
        ):
            return fake_completed(
                "",
                254,
                "An error occurred (404) when calling the HeadObject operation: "
                "Not Found",
            )
        if joined.endswith("status.json -"):
            job_id = job_id_of(joined)
            if job_id in unreadable:
                return fake_completed("Could not connect to the endpoint URL", 255)
            state = states.get(job_id, grid.default_state)
            if state != "running":
                return fake_completed(
                    _status(state, exit_code="0" if state == "done" else "1")
                )
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _transport)
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [-40, 0, 27, 125]},
    )
    request["batch"]["poll_timeout_s"] = 0.05
    grid.ids = [point.corner_id for point in sim.expand_corners(request["corners"], [])]
    assert len(grid.ids) == 4
    path = _write_request(tmp_path, request)
    artifacts = tmp_path / "artifacts"

    def run(**kwargs):
        return sim.run_sim(str(path), artifacts_dir=str(artifacts), **kwargs)

    return SimpleNamespace(
        runner=runner,
        run=run,
        states=states,
        unreadable=unreadable,
        gone=gone,
        uploads=uploads,
        artifacts=artifacts,
        request=request,
        rewrite=lambda document: _write_request(tmp_path, document),
        ids=grid.ids,
        fleet=grid,
    )


def _recorded_job(artifacts) -> str:
    return json.loads((artifacts / sb.BATCH_RECEIPT_FILENAME).read_text())["job_id"]


def _codes(corners) -> set[str]:
    return {d["code"] for c in corners for d in c.get("diagnostics") or []}


def _abandoned_first_run(fixture) -> str:
    """Run the unsharded first sweep to its poll timeout; the recorded job."""
    first = fixture.run()
    assert [corner["corner_id"] for corner in first["corners"]] == fixture.ids
    assert _codes(first["corners"]) == {"batch_poll_timeout"}
    assert len(_launches(fixture.runner)) == 1
    return _recorded_job(fixture.artifacts)


@pytest.mark.parametrize("unreadable_status", [False, True], ids=["live", "unreadable"])
def test_resume_with_more_hosts_launches_nothing_while_the_recorded_job_may_run(
    tmp_path, monkeypatch, capsys, unreadable_status
):
    """Issue #10663: the recorded job is `running`, or its status cannot be
    read, on every `--resume --hosts 2`. Each one re-attaches to that job and
    adds no launch, where the shard path used to launch one job per shard."""
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    recorded = _abandoned_first_run(fixture)
    if unreadable_status:
        fixture.unreadable.add(recorded)

    for _ in range(2):
        resumed = fixture.run(resume=True, hosts=2)

        assert len(_launches(fixture.runner)) == 1
        assert set(fixture.uploads) == {recorded}
        assert [c["corner_id"] for c in resumed["corners"]] == fixture.ids
        assert _codes(resumed["corners"]) == {"batch_poll_timeout"}
        remote = resumed["environment"]["remote"]
        assert [entry["job_id"] for entry in remote["fleet"]] == [recorded]
        assert [entry["resumed"] for entry in remote["fleet"]] == [True]
        assert remote["fleet"][0]["state"] == (None if unreadable_status else "running")
        # Nothing was minted for a shard, so no map is left to re-bill from.
        assert not (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()
        assert _recorded_job(fixture.artifacts) == recorded

    err = capsys.readouterr().err
    assert err.count(f"--resume re-attaching to batch job {recorded}") == 2
    assert err.count(f"--resume follows batch job {recorded}, which covers all 4") == 2


def test_resume_with_more_hosts_collects_the_recorded_job_once_done(
    tmp_path, monkeypatch
):
    """The recorded job finished in the meantime: one `--resume --hosts 2`
    collects its four corners and launches nothing, as a `done` shard of a
    retained map is harvested."""
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    recorded = _abandoned_first_run(fixture)
    fixture.states[recorded] = "done"

    resumed = fixture.run(resume=True, hosts=2)

    assert len(_launches(fixture.runner)) == 1
    assert [c["corner_id"] for c in resumed["corners"]] == fixture.ids
    assert all(c["status"] == "pass" for c in resumed["corners"])
    assert _codes(resumed["corners"]) == set()
    assert resumed["status"] != "error"
    fleet = resumed["environment"]["remote"]["fleet"]
    assert [entry["job_id"] for entry in fleet] == [recorded]
    assert [entry["resumed"] for entry in fleet] == [True]
    assert fleet[0]["state"] == "done"
    assert fleet[0]["client_collected_at"]
    assert fleet[0]["client_launched_at"] is None
    # The followed job's launch evidence is its receipt: the run summary
    # counts it as the launched job that completed the units.
    receipt = json.loads((fixture.artifacts / sb.BATCH_RECEIPT_FILENAME).read_text())
    summary = resumed["environment"]["remote"]["run"]
    assert summary["observed_launched_jobs"] == 1
    assert summary["first_launch"] == _utc(receipt["launched_at"])
    assert summary["complete"] is True
    assert summary["completed_units"] == summary["total_units"] == 4


@pytest.mark.parametrize(
    ("spent", "notice"),
    [
        ("failed", "batch job {job} had failed; submitting the request again"),
        ("timeout", "batch job {job} was killed at the job ceiling"),
        ("gone", "cannot re-attach batch job {job}"),
    ],
    ids=["failed", "killed-at-ceiling", "gone"],
)
def test_resume_with_more_hosts_shards_a_spent_recorded_job_once(
    tmp_path, monkeypatch, capsys, spent, notice
):
    """The recorded job cannot be followed -- it terminally failed, was killed
    at the fleet's job ceiling (which more hosts are the remedy for), or its
    contract is gone: its units are outstanding, and the shard dispatch
    submits each exactly once under the raised host count -- two shards of
    two units -- without relaunching the spent job."""
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    recorded = _abandoned_first_run(fixture)
    receipt = json.loads((fixture.artifacts / sb.BATCH_RECEIPT_FILENAME).read_text())
    if spent == "gone":
        fixture.gone.add(recorded)
    else:
        fixture.states[recorded] = spent
        fixture.runner.outputs_by_job[recorded] = {"harness.log": "no report"}
    fixture.fleet.default_state = "done"  # the replacement shards finish

    sharded = fixture.run(resume=True, hosts=2)

    launches = _launches(fixture.runner)
    assert len(launches) == 3  # the recorded job, then one per shard
    shard_jobs = [argv[3] for argv in launches[1:]]
    assert recorded not in shard_jobs
    assert sorted(
        unit for job in shard_jobs for unit in fixture.uploads[job]
    ) == sorted(fixture.ids)
    assert all(len(fixture.uploads[job]) == 2 for job in shard_jobs)
    assert [c["corner_id"] for c in sharded["corners"]] == fixture.ids
    assert all(c["status"] == "pass" for c in sharded["corners"])
    remote = sharded["environment"]["remote"]
    fleet = remote["fleet"]
    assert sorted(entry["job_id"] for entry in fleet) == sorted(shard_jobs)
    assert [entry["resumed"] for entry in fleet] == [False, False]
    assert remote["run"]["observed_launched_jobs"] == 3
    assert remote["run"]["first_launch"] == _utc(receipt["launched_at"])
    assert notice.format(job=recorded) in capsys.readouterr().err


def test_units_recovered_from_a_job_killed_at_its_ceiling_are_not_run_again(
    tmp_path, monkeypatch
):
    """Two of the four units left a completion record before the kill. They
    are reported by the resume that follows the job; the next one shards only
    the other two."""
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    recorded = _abandoned_first_run(fixture)
    finished = json.loads(_sim_report(corner_ids=tuple(fixture.ids)))["corners"][:2]
    fixture.states[recorded] = "timeout"
    fixture.runner.outputs_by_job[recorded] = {"harness.log": "no report"}
    fixture.fleet.default_state = "done"
    monkeypatch.setattr(
        sb.corner_recovery, "recover", lambda *a, **k: (dict(enumerate(finished)), {})
    )

    followed = fixture.run(resume=True, hosts=2)

    assert len(_launches(fixture.runner)) == 1
    assert [c["status"] == "pass" for c in followed["corners"]] == [
        True,
        True,
        False,
        False,
    ]
    assert _codes(followed["corners"]) == {"batch_job_timeout"}

    rest = fixture.run(resume=True, hosts=2)

    shard_jobs = [argv[3] for argv in _launches(fixture.runner)[1:]]
    assert sorted(unit for job in shard_jobs for unit in fixture.uploads[job]) == (
        sorted(fixture.ids[2:])
    )
    assert all(c["status"] == "pass" for c in rest["corners"])


#: Each way to raise the job count of an unsharded request: the request fields
#: before and after the edit, and the arguments of the `--resume`.
_RAISED = {
    "hosts-flag": ({}, {}, {"hosts": 2}),
    "remote.hosts": ({}, {"remote": {"hosts": 2}}, {}),
    "remote.hosts-from-1": ({"remote": {"hosts": 1}}, {"remote": {"hosts": 2}}, {}),
    "max-units-flag": ({}, {}, {"max_units_per_job": 2}),
    "max_units_per_job": ({}, {"batch": {"max_units_per_job": 2}}, {}),
    "max_units_per_job-lowered": (
        {"batch": {"max_units_per_job": 4}},
        {"batch": {"max_units_per_job": 2}},
        {},
    ),
    "remote.hosts-and-check": (
        {"batch": {"job_ceiling_check": "enforce"}},
        {"remote": {"hosts": 2}, "batch": {"job_ceiling_check": "split"}},
        {},
    ),
}


def _edited(request: dict, edit: dict) -> dict:
    """`request` with the fields of `edit` set block by block."""
    return {**request, **{k: {**request.get(k, {}), **v} for k, v in edit.items()}}


@pytest.mark.parametrize("finished", [False, True], ids=["running", "done"])
@pytest.mark.parametrize("raised", _RAISED)
def test_every_way_to_raise_the_job_count_follows_the_recorded_job(
    tmp_path, monkeypatch, raised, finished
):
    """The count can be raised by a flag or in the request file. The fields
    that say so group the units into jobs and change nothing a unit runs, so
    the recorded job is still this request's: a running one is polled by every
    `--resume`, a `done` one collected, and neither is billed again."""
    before, after, flags = _RAISED[raised]
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    fixture.rewrite(_edited(fixture.request, before))
    recorded = _abandoned_first_run(fixture)
    if finished:
        fixture.states[recorded] = "done"
    fixture.rewrite(_edited(fixture.request, after))

    for _ in range(1 if finished else 3):
        resumed = fixture.run(resume=True, **flags)

        assert len(_launches(fixture.runner)) == 1
        assert [c["corner_id"] for c in resumed["corners"]] == fixture.ids
        assert _codes(resumed["corners"]) == (
            set() if finished else {"batch_poll_timeout"}
        )
        remote = resumed["environment"]["remote"]
        assert [entry["job_id"] for entry in remote["fleet"]] == [recorded]
        # Every route that raises the count reports the assessment.
        assert remote["job_ceiling"]["unit_count"] == 4
        receipt = json.loads(
            (fixture.artifacts / sb.BATCH_RECEIPT_FILENAME).read_text()
        )
        assert remote["run"]["observed_launched_jobs"] == 1
        assert remote["run"]["first_launch"] == _utc(receipt["launched_at"])


def test_lowering_the_job_count_again_still_follows_the_recorded_job(
    tmp_path, monkeypatch
):
    """Raised in the request file, then written back as 1: the one-job path
    makes the same comparison, so it re-attaches too."""
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    recorded = _abandoned_first_run(fixture)
    for hosts in (2, 1, 2):
        fixture.rewrite(_edited(fixture.request, {"remote": {"hosts": hosts}}))
        fixture.run(resume=True)
        assert len(_launches(fixture.runner)) == 1
    assert _recorded_job(fixture.artifacts) == recorded


@pytest.mark.parametrize(
    "edit",
    [
        {"options": {"timeout_s": 7}},
        {"corners": {"temperature_c": [-40, 0, 27, 85]}},
    ],
    ids=["timeout", "corner-list"],
)
def test_an_edit_to_what_the_units_run_does_not_follow_the_recorded_job(
    tmp_path, monkeypatch, edit
):
    """Beside a raised count, an edit to the simulation itself makes the
    recorded job another request's: its corners are submitted afresh."""
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    recorded = _abandoned_first_run(fixture)
    fixture.rewrite(_edited(fixture.request, {**edit, "remote": {"hosts": 2}}))

    resumed = fixture.run(resume=True)

    assert len(_launches(fixture.runner)) == 3
    fleet = resumed["environment"]["remote"]["fleet"]
    assert recorded not in [entry["job_id"] for entry in fleet]


def test_a_retained_shard_map_outranks_the_receipt_of_a_spent_job(
    tmp_path, monkeypatch, capsys
):
    """Once the shard dispatch has written a map, a further `--resume`
    follows that map -- re-attaching its live shards -- and never the spent
    job's receipt, which is still on disk."""
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    recorded = _abandoned_first_run(fixture)
    fixture.states[recorded] = "failed"
    sharded = fixture.run(resume=True, hosts=2)
    shard_jobs = [
        entry["job_id"] for entry in sharded["environment"]["remote"]["fleet"]
    ]
    assert _codes(sharded["corners"]) == {"batch_poll_timeout"}
    assert (fixture.artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    assert _recorded_job(fixture.artifacts) == recorded
    capsys.readouterr()

    again = fixture.run(resume=True, hosts=2)

    assert len(_launches(fixture.runner)) == 3
    assert [entry["job_id"] for entry in again["environment"]["remote"]["fleet"]] == (
        shard_jobs
    )
    assert [entry["resumed"] for entry in again["environment"]["remote"]["fleet"]] == (
        [True, True]
    )
    assert _codes(again["corners"]) == {"batch_poll_timeout"}
    assert f"re-attaching to batch job {recorded}" not in capsys.readouterr().err


@pytest.fixture
def unstarted_receipt(tmp_path, monkeypatch):
    """A first launch with an unknown outcome that did not allocate a host."""
    _write_body(tmp_path)
    request = _batch_request(tmp_path, corners={"temperature_c": [-40, 27]})
    ids = [point.corner_id for point in sim.expand_corners(request["corners"], [])]
    fleet = PaidFleet(ids[0])
    fleet.outputs = {"report.json": _sim_report(corner_ids=tuple(ids))}
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    path = _write_request(tmp_path, request)
    artifacts = tmp_path / "artifacts"

    def run(**kwargs):
        return sim.run_sim(str(path), artifacts_dir=str(artifacts), **kwargs)

    fleet.launch_outcomes = [fake_completed("", 1, "error: create-fleet failed")]
    with pytest.raises(sim.SimError):
        run()
    receipt_path = artifacts / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(receipt_path.read_text())
    assert receipt["state"] == "launching"
    assert fleet.paid == []
    return run, fleet, artifacts, receipt_path, receipt


@pytest.mark.parametrize("state", ["done", "failed", "timeout"])
def test_more_hosts_recovers_an_unstarted_launch_once(unstarted_receipt, state):
    """#10567: even a raised-count resume treats a recovered launch as fresh.

    A job launched in this invocation may fail or reach its ceiling; a further
    paid attempt belongs to the next invocation.
    """
    run, fleet, artifacts, receipt_path, receipt = unstarted_receipt
    recorded = receipt["job_id"]
    fleet.default = fake_completed(
        _status(state, exit_code="0" if state == "done" else "1")
    )
    if state != "done":
        fleet.outputs = {"harness.log": "no report"}

    report = run(resume=True, hosts=2)

    assert fleet.paid == [recorded]
    assert fleet.submitted == {recorded}
    assert not (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    assert json.loads(receipt_path.read_text())["job_id"] == recorded
    (entry,) = report["environment"]["remote"]["fleet"]
    assert entry["job_id"] == recorded
    assert entry["client_launched_at"]
    assert all(
        c["status"] == ("pass" if state == "done" else "error")
        for c in report["corners"]
    )


def test_more_hosts_leaves_unreadable_launch_outcome_alone(unstarted_receipt):
    """A launch without a readable status cannot be replaced by shards."""
    run, fleet, artifacts, receipt_path, receipt = unstarted_receipt
    unreadable = fake_completed("", 255, "An error occurred (SlowDown)")
    fleet.status_reads = [unreadable, unreadable]

    with pytest.raises(sim.SimError) as error:
        run(resume=True, hosts=2)

    assert error.value.code == "batch_job_status_unreadable"
    assert fleet.paid == []
    assert fleet.submitted == {receipt["job_id"]}
    assert json.loads(receipt_path.read_text()) == receipt
    assert not (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
