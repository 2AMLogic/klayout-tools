"""Collection and replay of the per-corner values artifact on off-host backends."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import remote_transport, sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_corner_recovery as recovery
from klayout_tools import sim_values_artifact as sva
from test_sim import (
    _base_remote_request,
    _install_fake_remote_transport,
    _write_body,
    _write_request,
)
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _shard_resume_fixture,
    _sim_report,
    _status,
)
from test_sim_batch_corner_recovery import setup_job

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

# -------------------------------------------------------- batch installation

REMOTE = "/var/tmp/eda-job-1/outputs/artifacts"
VALUES_BYTES = sva.serialize([{"name": "vdd", "value": 1.8}])


def _corner(slug="tt_27C", **artifacts):
    return {
        "corner_id": slug,
        "status": "pass",
        "diagnostics": [],
        "artifacts": {
            "log": None,
            "raw": None,
            "waveform": None,
            "deck": None,
            **artifacts,
        },
    }


def _install(tmp_path, corners, files):
    local = tmp_path / "local"
    collected = tmp_path / "collected"
    for name, content in files.items():
        path = collected / "artifacts" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    sb._install_batch_artifacts(
        corners, collected_dir=str(collected), artifacts_dir=str(local)
    )
    return local


def test_install_copies_the_values_artifact_and_points_the_report_at_it(tmp_path):
    corner = _corner(values=f"{REMOTE}/tt_27C/{sva.FILENAME}")
    local = _install(tmp_path, [corner], {f"tt_27C/{sva.FILENAME}": VALUES_BYTES})

    path = Path(corner["artifacts"]["values"])
    assert path == local / "tt_27C" / sva.FILENAME and path.read_bytes() == VALUES_BYTES
    assert [
        d for d in corner["diagnostics"] if d["code"] != "engine_log_not_retained"
    ] == []


def test_a_values_file_absent_from_the_collection_is_not_listed(tmp_path):
    local = tmp_path / "local"
    stale = local / "tt_27C" / sva.FILENAME
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an earlier job's values")
    corner = _corner(values=f"{REMOTE}/tt_27C/{sva.FILENAME}")
    sb._install_batch_artifacts(
        [corner],
        collected_dir=str(tmp_path / "collected"),
        artifacts_dir=str(local),
    )

    assert corner["artifacts"]["values"] is None
    assert stale.read_bytes() == b"an earlier job's values"  # left as it was


@pytest.mark.parametrize(
    "reported",
    [None, f"{REMOTE}/../elsewhere/{sva.FILENAME}"],
    ids=["null", "off-tree"],
)
def test_a_values_path_that_cannot_be_checked_is_not_listed(tmp_path, reported):
    corner = _corner(log=f"{REMOTE}/tt_27C/ngspice.log", values=reported)
    local = _install(tmp_path, [corner], {"tt_27C/ngspice.log": b"log"})

    assert corner["artifacts"]["values"] is None
    assert corner["artifacts"]["log"] == str(local / "tt_27C" / "ngspice.log")


def test_nothing_collected_lists_no_values_path(tmp_path):
    corner = _corner(values=f"{REMOTE}/tt_27C/{sva.FILENAME}")
    sb._install_batch_artifacts(
        [corner],
        collected_dir=str(tmp_path / "collected"),
        artifacts_dir=str(tmp_path / "local"),
    )
    assert corner["artifacts"]["values"] is None
    assert not (tmp_path / "local").exists()


def test_a_runner_that_predates_the_feature_leaves_no_values_key(tmp_path):
    corner = _corner()
    _install(tmp_path, [corner], {"tt_27C/ngspice.log": b"log"})

    assert set(corner["artifacts"]) == {"log", "raw", "waveform", "deck"}


# ------------------------------------------------- batch end to end (fakes)


def _shards_with_values(tmp_path, monkeypatch):
    """`_shard_resume_fixture`'s two fake shards, each report also listing a
    values artifact that the job's collected `outputs/` carries."""
    runner, fleet, _ = _shard_resume_fixture(tmp_path, monkeypatch)
    inner = sb._run_subprocess

    def with_values(argv, timeout_s):
        result = inner(argv, timeout_s)  # the fixture registers the shard's report
        captured = uploaded_request_of(argv)
        if captured is not None:
            outputs = runner.outputs_by_job[captured[1]]
            document = json.loads(outputs["report.json"])
            for corner in document["corners"]:
                corner["artifacts"]["values"] = _worker_values_path(corner)
                outputs[_collected_values_path(corner)] = VALUES_BYTES.decode()
            outputs["report.json"] = json.dumps(document)
        return result

    monkeypatch.setattr(sb, "_run_subprocess", with_values)
    return runner, fleet


def test_a_sharded_kept_run_lists_each_values_artifact_locally(tmp_path, monkeypatch):
    _, fleet = _shards_with_values(tmp_path, monkeypatch)

    corners, _, environment = fleet(keep_artifacts=True)

    assert len(corners) == 4 and len(environment["fleet"]) == 2
    assert not [
        d
        for corner in corners
        for d in corner["diagnostics"]
        if d["severity"] != "info"
    ]
    listed = [corner["artifacts"]["values"] for corner in corners]
    assert len(set(listed)) == 4
    for value in listed:
        path = Path(value)
        assert path.read_bytes() == VALUES_BYTES
        assert path.is_relative_to(tmp_path / "artifacts")


def test_a_resumed_run_harvesting_a_terminal_shard_lists_its_values_artifacts(
    tmp_path, monkeypatch
):
    runner, fleet = _shards_with_values(tmp_path, monkeypatch)
    fleet(keep_artifacts=True)
    launches = len(runner.argvs_matching("launch", "--apply"))

    corners, _, environment = fleet(keep_artifacts=True, resume=True)

    assert (
        len(runner.argvs_matching("launch", "--apply")) == launches
    )  # nothing re-billed
    assert [entry["resumed"] for entry in environment["fleet"]] == [True, True]
    for corner in corners:
        assert Path(corner["artifacts"]["values"]).read_bytes() == VALUES_BYTES


def _unit_dir(corner):
    """The unit's artifact directory, spelled as the worker spells a slug."""
    return corner["corner_id"].replace("/", "_")


def _worker_values_path(corner):
    return f"{REMOTE}/{_unit_dir(corner)}/{sva.FILENAME}"


def _collected_values_path(corner):
    return f"artifacts/{_unit_dir(corner)}/{sva.FILENAME}"


def _kept_batch_job(tmp_path, monkeypatch, *, with_file, corner_ids=None):
    """A one-unit fake job whose report lists a values artifact; with
    ``with_file`` its collected `outputs/` also carries the file."""
    _write_body(tmp_path)
    path = _write_request(
        tmp_path, _batch_request(tmp_path, options={"keep_artifacts": True})
    )
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    document = json.loads(_sim_report(corner_ids=corner_ids or ("tt_1.800_27",)))
    corner = document["corners"][0]
    corner["artifacts"]["values"] = _worker_values_path(corner)
    runner.outputs = {"report.json": json.dumps(document)}
    if with_file:
        runner.outputs[_collected_values_path(corner)] = VALUES_BYTES.decode()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    return path


def test_attach_collects_the_values_artifact(tmp_path, monkeypatch):
    # The request's one unit: with no receipt, nothing else ties job to it.
    path = _kept_batch_job(
        tmp_path, monkeypatch, with_file=True, corner_ids=("default/novdd/27C",)
    )
    out = tmp_path / "kept"

    report = sim.run_sim(str(path), attach_job_id="job-1", artifacts_dir=str(out))

    (corner,) = report["corners"]
    assert Path(corner["artifacts"]["values"]).read_bytes() == VALUES_BYTES
    assert Path(corner["artifacts"]["values"]).parent.parent == out
    assert not [d for d in corner["diagnostics"] if d.get("severity") == "error"]


def test_a_job_whose_collection_dropped_the_values_file_lists_none(
    tmp_path, monkeypatch
):
    path = _kept_batch_job(tmp_path, monkeypatch, with_file=False)
    out = tmp_path / "kept"
    stale = out / "tt_1.800_27" / sva.FILENAME
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"previous run")

    report = sim.run_sim(str(path), artifacts_dir=str(out))

    (corner,) = report["corners"]
    assert corner["artifacts"]["values"] is None
    assert stale.read_bytes() == b"previous run"


def _completed_worker(tmp_path, monkeypatch, *, temps, keep=True):
    fleet, request = setup_job(tmp_path, monkeypatch, temps=temps, keep=keep)
    fleet.real_engine = True
    fleet.keep_report = True
    fleet.default = fake_completed(_status("done"))
    return request


@SKIP_NO_NGSPICE
def test_completed_resume_rechecks_each_local_values_file(tmp_path, monkeypatch):
    request = _completed_worker(tmp_path, monkeypatch, temps=(0, 10, 20, 30))
    out = tmp_path / "client"
    run_options = dict(
        artifacts_dir=str(out), max_units_per_job=2, max_concurrent_jobs=1
    )
    first = sim.run_sim(str(request), **run_options)
    assert len(first["environment"]["remote"]["fleet"]) == 2
    paths = {c["corner_id"]: Path(c["artifacts"]["values"]) for c in first["corners"]}
    assert len(paths) == 4
    assert all(path.is_relative_to(out) and path.is_file() for path in paths.values())
    missing_id = first["corners"][0]["corner_id"]
    paths[missing_id].unlink()

    def offline(*args, **kwargs):
        pytest.fail("completed replay contacted the fleet")

    monkeypatch.setattr(sb, "_run_subprocess", offline)
    replay = sim.run_sim(str(request), resume=True, **run_options)

    assert replay["environment"]["resume"]["resumed_corners"] == 4
    assert {c["corner_id"]: c["artifacts"]["values"] for c in replay["corners"]} == {
        key: None if key == missing_id else str(path) for key, path in paths.items()
    }


@SKIP_NO_NGSPICE
def test_attach_without_plot_clears_the_workers_values_path(tmp_path, monkeypatch):
    request = _completed_worker(tmp_path, monkeypatch, temps=(27,), keep=False)
    out = tmp_path / "client"
    first = sim.run_sim(
        str(request), artifacts_dir=str(out), plot_dir=str(tmp_path / "plots")
    )
    (original,) = first["corners"]
    path = Path(original["artifacts"]["values"])
    assert path.is_relative_to(out)
    assert json.loads(path.read_bytes())["values"] == {"peak": 1.0}

    job_id = first["environment"]["remote"]["job_id"]
    attached = sim.run_sim(str(request), artifacts_dir=str(out), attach_job_id=job_id)

    (corner,) = attached["corners"]
    assert corner["measurements"] == original["measurements"]
    assert corner["artifacts"]["values"] is None
    assert path.is_file()


# ------------------------------------------------------ the `remote` backend


def test_remote_backend_rewrites_the_values_path_like_every_other_artifact(
    tmp_path, monkeypatch
):
    """`remote` pulls the job's whole artifact tree in one copy, so its
    contract for every artifact key is the localized path, existence aside."""
    _write_body(tmp_path)
    artifacts_dir = tmp_path / "artifacts"
    request = _write_request(
        tmp_path, _base_remote_request(options={"keep_artifacts": True})
    )

    def remote_report(state):
        remote_root = remote_transport.artifacts_root(state["remote_job_dir"])
        report = json.loads(_sim_report())
        report["corners"][0]["artifacts"].update(
            log=f"{remote_root}/c/ngspice.log", values=f"{remote_root}/c/{sva.FILENAME}"
        )
        return report

    _install_fake_remote_transport(monkeypatch, remote_report_factory=remote_report)
    report = sim.run_sim(str(request), artifacts_dir=str(artifacts_dir))

    artifacts = report["corners"][0]["artifacts"]
    assert artifacts["values"] == str(artifacts_dir / "c" / sva.FILENAME)
    assert artifacts["log"] == str(artifacts_dir / "c" / "ngspice.log")


# ------------------------------------------------ completion-record recovery


def test_publish_hashes_the_values_artifact_with_the_corners_other_files(tmp_path):
    point = sim.CornerPoint("tt", {}, 0.0)
    directory = tmp_path / "artifacts" / point.slug
    directory.mkdir(parents=True)
    (directory / sva.FILENAME).write_bytes(VALUES_BYTES)
    (directory / "ngspice.log").write_text("log")
    result = _corner(
        point.slug,
        log=str(directory / "ngspice.log"),
        values=str(directory / sva.FILENAME),
    )

    recovery.publish("identity", point, result, "47", str(tmp_path / "artifacts"), 1)

    record = json.loads(
        (tmp_path / "corner-results" / f"{point.slug}.json").read_bytes()
    )
    assert set(record["payload"]["files"]) == {sva.FILENAME, "ngspice.log"}


@SKIP_NO_NGSPICE
def test_an_engine_graded_values_artifact_survives_a_ceiling_kill(
    tmp_path, monkeypatch
):
    fleet, request = setup_job(tmp_path, monkeypatch, temps=(27,))
    fleet.real_engine = True
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "client"))

    (corner,) = report["corners"]
    path = Path(corner["artifacts"]["values"])
    assert path.is_relative_to(tmp_path / "client")
    assert json.loads(path.read_bytes())["values"] == {
        m["name"]: m["value"] for m in corner["measurements"]
    }


def test_a_worker_predating_the_feature_recovers_no_values_key(tmp_path, monkeypatch):
    _, request = setup_job(tmp_path, monkeypatch, temps=(27,))
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "client"))

    (corner,) = report["corners"]
    assert corner["status"] == "pass"
    assert "values" not in corner["artifacts"]
