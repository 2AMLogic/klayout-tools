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

from helpers.subprocess_fakes import fake_completed, job_id_of, uploaded_request_of
from klayout_tools import sim, sim_batch_receipt
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_history import _utc
from klayout_tools.sim_batch_netlist import BatchNetlist
from klayout_tools.sim_batch_resume_receipt import follow_receipt_job
from test_sim_batch import (
    _batch_request,
    _config,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _measurements_spec,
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
                    _status(state, exit_code="1" if state == "failed" else "0")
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
        ("gone", "cannot re-attach batch job {job}"),
    ],
    ids=["failed", "gone"],
)
def test_resume_with_more_hosts_shards_a_spent_recorded_job_once(
    tmp_path, monkeypatch, capsys, spent, notice
):
    """The recorded job cannot be followed -- it terminally failed, or its
    contract is gone: its units are outstanding, and the shard dispatch
    submits each exactly once under the raised host count -- two shards of
    two units -- without relaunching the spent job."""
    fixture = _receipt_fleet_fixture(tmp_path, monkeypatch)
    recorded = _abandoned_first_run(fixture)
    if spent == "failed":
        fixture.states[recorded] = "failed"
    else:
        fixture.gone.add(recorded)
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
    fleet = sharded["environment"]["remote"]["fleet"]
    assert sorted(entry["job_id"] for entry in fleet) == sorted(shard_jobs)
    assert [entry["resumed"] for entry in fleet] == [False, False]
    assert notice.format(job=recorded) in capsys.readouterr().err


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


# --------------------------------------------------------------------------- #
# The helper's own guards
# --------------------------------------------------------------------------- #


def _matching_receipt(tmp_path) -> dict:
    """Write a submit receipt naming a job that covers the one-unit request
    in ``tmp_path``; the ``follow_receipt_job`` arguments that match it."""
    _write_body(tmp_path)
    request = _batch_request(tmp_path, corners={"temperature_c": [27]})
    netlist = tmp_path / "body.spice"
    points = sim.expand_corners(request["corners"], [])
    snapshot = BatchNetlist.capture(request, str(netlist))
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / sb.BATCH_RECEIPT_FILENAME).write_text(
        json.dumps(
            sim_batch_receipt.new_receipt(
                _config(tmp_path),
                "klt-sim-unit",
                request,
                points,
                snapshot.sha256,
                snapshot.closure_key(),
            )
        )
    )
    return dict(
        artifacts_dir=str(artifacts),
        request=request,
        corner_points=points,
        netlist_path=str(netlist),
        batch_netlist=snapshot,
        config=_config(tmp_path),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        measurements_spec=_measurements_spec(),
        request_dir=None,
        resume=True,
        attach_only=False,
    )


def _spy_receipt_reads(monkeypatch):
    """Count the helper's reads of the submit receipt."""
    reads = []
    real = sim_batch_receipt._read_receipt

    def spy(artifacts_dir):
        reads.append(artifacts_dir)
        return real(artifacts_dir)

    monkeypatch.setattr(sim_batch_receipt, "_read_receipt", spy)
    return reads


@pytest.mark.parametrize(
    "guard",
    [
        {"resume": False, "attach_only": False},
        {"resume": True, "attach_only": True},
    ],
    ids=["fresh-run", "attach-map"],
)
def test_a_fresh_run_and_an_attach_never_read_the_receipt(tmp_path, monkeypatch, guard):
    reads = _spy_receipt_reads(monkeypatch)

    assert follow_receipt_job(**{**_matching_receipt(tmp_path), **guard}) is None
    assert reads == []


def test_a_retained_shard_map_is_consulted_before_the_receipt(tmp_path, monkeypatch):
    """A map on disk is the record the shard path already follows, so the
    receipt beside it -- here one that matches -- is not even read."""
    reads = _spy_receipt_reads(monkeypatch)
    kwargs = _matching_receipt(tmp_path)
    (tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME).write_text("{}")

    assert follow_receipt_job(**kwargs) is None
    assert reads == []


def test_another_requests_receipt_is_not_followed(tmp_path):
    kwargs = _matching_receipt(tmp_path)
    receipt = tmp_path / "artifacts" / sb.BATCH_RECEIPT_FILENAME
    document = json.loads(receipt.read_text())
    document["request_sha256"] = "0" * 64
    receipt.write_text(json.dumps(document))

    assert follow_receipt_job(**kwargs) is None


def test_a_client_interrupt_while_following_is_the_one_job_paths_sim_error(
    tmp_path, monkeypatch
):
    from klayout_tools.sim_batch_contract import BatchClientInterrupted

    def interrupt(**kwargs):
        raise BatchClientInterrupted(
            "client terminated by SIGINT", job_id="x", signum=2
        )

    monkeypatch.setattr(sb, "_run_batch_job", interrupt)

    with pytest.raises(sim.SimError) as raised:
        follow_receipt_job(**_matching_receipt(tmp_path))
    assert raised.value.code == sb.BATCH_INTERRUPTED_CODE
