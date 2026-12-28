"""What a failed or timed-out batch job leaves on the client (issue #11572).

A runner stage that crashes, or a job the harness ends at its ceiling, is
still an error with the same ``error.code`` -- but the runner's stage tree
as far as it got is installed on this host, apart from any earlier run's
artifacts, and the error says where: that directory, and the job's S3
``outputs/``. On the job side the generated command copies the stage tree
when it is killed, not only when it returns.

Reuses `test_place_and_route_batch`'s fake transport (`aws` and the launch
script are replaced, OpenROAD on this host fails the test).
"""

# ruff: noqa: F401, F811  (fixtures and helpers are imported from sibling modules)

from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from klayout_tools import _provenance
from klayout_tools import place_and_route_batch as par_batch
from klayout_tools import place_and_route_batch_failure as par_failure
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_batch_async import run_place_and_route_async
from test_place_and_route_batch import _FakeRunner, _status, fake
from test_place_and_route_batch_async import _attach, _stage_root, _submit
from test_place_and_route_batch_single import _single
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ENVELOPE = {
    "schema_version": 1,
    "error": {
        "command": "place-and-route",
        "code": "par_stage_failed",
        "message": "openroad 'place' stage exited with code -11: 0# ... in openroad",
    },
}
_PARTIAL_ENGINE_LOG = "OpenROAD 26Q4-1310-g98c6045c72 \n[INFO PLT-0031] Filled\n"
_PLACE_LOG = "gcd_place/openroad-logs/9f1c/"


def _crashed_outputs(corner: str) -> dict[str, str]:
    """A runner that died in ``place``: its job's ``outputs/``."""
    return {
        "report.json": "",
        "stderr.log": json.dumps(_ENVELOPE) + "\n",
        "tree_root.txt": "/tmp/tmp.Runner01/.klt/place-and-route\n",
        "artifacts/gcd_floorplan.commit.json": json.dumps({"stage": "floorplan"}),
        "artifacts/gcd_floorplan_metrics.json": '{"floorplan__area__core": 1}',
        "artifacts/status.json": json.dumps({"stage_reached": "place"}),
        f"artifacts/{_PLACE_LOG}stdout.log": _PARTIAL_ENGINE_LOG,
        f"artifacts/{_PLACE_LOG}invocation.json": '{"outcome": "running"}',
    }


def _failed_dir(tmp_path: Path, *before: str, job_id: str) -> Path:
    return tmp_path.joinpath(".klt", "place-and-route", *before, f"failed-{job_id}")


def _outputs_uri(job_id: str) -> str:
    return f"s3://<bucket>/jobs/{job_id}/outputs/"


def _tree(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# --------------------------------------------------------------------------- #
# A crashed stage: the client
# --------------------------------------------------------------------------- #


def test_a_crashed_stage_installs_its_stage_files_and_names_where_they_are(
    fake, tmp_path
):
    request_path = _single(fake)
    fake.status[CORNERS[0]] = _status("failed", exit_code="1")
    fake.outputs[CORNERS[0]] = _crashed_outputs(CORNERS[0])

    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path, backend="batch")

    job_id = fake.launched[0]
    installed = _failed_dir(tmp_path, job_id=job_id)
    # The runner's own code, as before.
    assert excinfo.value.code == "par_stage_failed"
    message = str(excinfo.value)
    assert (
        "the runner's klt reported: openroad 'place' stage exited with code -11"
        in message
    )
    # Where the files are: here, and in the job's outputs on S3.
    assert (
        f" -- stage files written so far: {installed} "
        f"(collected from {_outputs_uri(job_id)})"
    ) in message
    assert message.endswith("(no local fallback: OpenROAD was not run on this host)")
    # The stage records and the engine's partial transcript, under this host's
    # stage root (no <corner>/ for a single unit).
    assert json.loads((installed / "gcd_floorplan.commit.json").read_text()) == {
        "stage": "floorplan"
    }
    assert (installed / "gcd_floorplan_metrics.json").is_file()
    assert json.loads((installed / "status.json").read_text()) == {
        "stage_reached": "place"
    }
    logs = installed / "gcd_place" / "openroad-logs" / "9f1c"
    assert (logs / "stdout.log").read_text() == _PARTIAL_ENGINE_LOG
    assert (logs / "invocation.json").is_file()
    # Only the stage tree is installed: not the job's report or stderr.
    assert not (installed / "report.json").exists()
    assert not (installed / "stderr.log").exists()


def test_a_timed_out_job_installs_what_was_written_without_an_envelope(fake, tmp_path):
    request_path = _single(fake)
    fake.status[CORNERS[0]] = _status(
        "timeout", exit_code="124", detail="job exceeded 7200s"
    )
    fake.outputs[CORNERS[0]] = {
        "stderr.log": "[INFO GRT-0096] Final congestion report:\nOpenROAD killed\n",
        "artifacts/gcd_cts.commit.json": '{"stage": "cts"}',
        "artifacts/gcd_route/openroad-logs/77/stdout.log": "[INFO DRT-0199] Route 1\n",
    }

    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path, backend="batch")

    job_id = fake.launched[0]
    assert excinfo.value.code == par_batch.BATCH_JOB_TIMEOUT_CODE
    message = str(excinfo.value)
    assert "finished 'timeout' (exit 124) without a usable report" in message
    assert f"-- full log: s3://<bucket>/jobs/{job_id}/harness.log" in message
    tail = (
        "\nlast of the runner's stderr.log:\n[INFO GRT-0096] Final congestion report:\n"
    )
    assert tail + "OpenROAD killed -- stage files" in message
    assert (
        f" -- stage files written so far: {_failed_dir(tmp_path, job_id=job_id)}"
        f" (collected from {_outputs_uri(job_id)})" in message
    )
    installed = _failed_dir(tmp_path, job_id=job_id)
    assert (installed / "gcd_cts.commit.json").read_text() == '{"stage": "cts"}'
    assert (installed / "gcd_route/openroad-logs/77/stdout.log").is_file()


def test_a_failed_job_with_nothing_collected_names_only_the_outputs_uri(fake, tmp_path):
    request_path = _single(fake)
    fake.status[CORNERS[0]] = _status("failed", exit_code="1", detail="boom")
    fake.outputs[CORNERS[0]] = {"stderr.log": "boom\n"}

    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path, backend="batch")

    message = str(excinfo.value)
    assert " -- the job's outputs: " + _outputs_uri(fake.launched[0]) in message
    assert "stage files" not in message
    assert excinfo.value.code == par_batch.BATCH_JOB_FAILED_CODE
    assert not _stage_root(request_path).exists()
    # Nothing to install is also an empty artifacts/ tree, or none at all.
    unit = tmp_path / "unit"
    (tmp_path / "empty").mkdir()
    assert (
        par_failure.install_partial_artifacts(str(tmp_path / "empty"), str(unit), "j")
        is None
    )
    assert (
        par_failure.install_partial_artifacts(str(tmp_path / "absent"), str(unit), "j")
        is None
    )
    assert not unit.exists()


def test_a_failed_unit_of_a_multi_corner_run_installs_under_its_corner(fake, tmp_path):
    fake.status[CORNERS[1]] = _status("failed", exit_code="1")
    fake.outputs[CORNERS[1]] = _crashed_outputs(CORNERS[1])
    _poll(fake.request_path)

    report = run_place_and_route(fake.request_path, backend="batch")

    assert report["status"] == "failed"
    assert report["failed_corners"] == [CORNERS[1]]
    (failed,) = [run for run in report["corner_runs"] if run["corner"] == CORNERS[1]]
    assert failed["error_code"] == "par_stage_failed"
    installed = _failed_dir(tmp_path, CORNERS[1], job_id=failed["job_id"])
    assert failed["output_dir"] == str(
        tmp_path / ".klt" / "place-and-route" / CORNERS[1]
    )
    assert (
        f" -- stage files written so far: {installed} "
        f"(collected from {_outputs_uri(failed['job_id'])})" in failed["error"]
    )
    assert (installed / "gcd_floorplan.commit.json").is_file()
    # The other corner's unit directory is its own, and untouched.
    corner_dir = Path(failed["output_dir"])
    assert not (corner_dir / "gcd_floorplan.commit.json").exists()
    assert not _failed_dir(tmp_path, CORNERS[0], job_id=fake.launched[0]).exists()
    assert (corner_dir.parent / CORNERS[0] / "gcd_floorplan.odb").is_file()


def _poll(request_path: str) -> None:
    path = Path(request_path)
    request = json.loads(path.read_text(encoding="utf-8"))
    request["batch"] = {"poll_interval_s": 0, **request.get("batch", {})}
    path.write_text(json.dumps(request), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Partial artifacts never pass for a run (issue #11572, criterion 5)
# --------------------------------------------------------------------------- #


def test_a_failed_jobs_files_never_merge_with_an_earlier_runs(fake, tmp_path):
    request_path = _single(fake)
    # An earlier run of the same request completed: its artifacts sit in the
    # stage root, where --check, --rerun and --resume read a run.
    run_place_and_route(request_path, backend="batch")
    earlier = _tree(_stage_root(request_path))
    assert "gcd_floorplan.odb" in earlier

    fake.status[CORNERS[0]] = _status("failed", exit_code="1")
    fake.outputs[CORNERS[0]] = {
        **_crashed_outputs(CORNERS[0]),
        "artifacts/gcd_floorplan.odb": "odb for a run that died in place",
        "artifacts/gcd_route.commit.json": '{"stage": "route"}',
    }
    with pytest.raises(PlaceAndRouteError):
        run_place_and_route(request_path, backend="batch")

    failed = _failed_dir(tmp_path, job_id=fake.launched[1])
    assert (
        failed / "gcd_floorplan.odb"
    ).read_text() == "odb for a run that died in place"
    assert (failed / "gcd_route.commit.json").is_file()
    # The stage root holds the earlier run and nothing of the failed job's:
    # no commit record of either run reads as a stage the other finished.
    root = _stage_root(request_path)
    installed = {
        str((failed / name).relative_to(root)): content
        for name, content in _tree(failed).items()
    }
    assert _tree(root) == {**earlier, **installed}


# --------------------------------------------------------------------------- #
# --attach
# --------------------------------------------------------------------------- #


def test_attach_to_a_crashed_job_installs_its_stage_files_and_names_them(
    fake, tmp_path
):
    request_path = _single(fake)
    manifest = _submit(request_path)["manifest_path"]
    fake.status[CORNERS[0]] = _status("failed", exit_code="1")
    fake.outputs[CORNERS[0]] = _crashed_outputs(CORNERS[0])

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _attach(request_path, manifest)

    job_id = fake.launched[0]
    assert excinfo.value.code == "par_stage_failed"
    assert (
        f" -- stage files written so far: {_failed_dir(tmp_path, job_id=job_id)}"
        f" (collected from {_outputs_uri(job_id)})" in str(excinfo.value)
    )
    assert (_failed_dir(tmp_path, job_id=job_id) / "status.json").is_file()
    assert Path(manifest).is_file()  # still there, should the job be read again


def test_attaching_again_to_the_same_failed_job_installs_the_same_files(fake, tmp_path):
    request_path = _single(fake)
    manifest = _submit(request_path)["manifest_path"]
    fake.status[CORNERS[0]] = _status("timeout", exit_code="124")
    fake.outputs[CORNERS[0]] = _crashed_outputs(CORNERS[0])
    for _ in range(2):
        with pytest.raises(PlaceAndRouteError) as excinfo:
            _attach(request_path, manifest)
    installed = _failed_dir(tmp_path, job_id=fake.launched[0])
    assert str(installed) in str(excinfo.value)
    assert sorted(path.name for path in installed.iterdir()) == [
        "gcd_floorplan.commit.json",
        "gcd_floorplan_metrics.json",
        "gcd_place",
        "status.json",
    ]


# --------------------------------------------------------------------------- #
# The job side: a job the harness's `timeout` ends still copies its stage tree
# --------------------------------------------------------------------------- #


def _killed_job(
    tmp_path: Path, monkeypatch
) -> tuple[subprocess.CompletedProcess, Path]:
    """The generated job command run the way the harness runs it, under
    ``timeout``, with a ``klt`` that writes stage files and then hangs."""
    monkeypatch.setattr(_provenance, "klt_version", lambda: "0.10.13")
    inputs, outputs, bin_dir = (tmp_path / name for name in ("in", "out", "bin"))
    for directory in (inputs, outputs, bin_dir):
        directory.mkdir()
    request_file = tmp_path / "request.json"
    request_file.write_text("{}\n", encoding="utf-8")
    with tarfile.open(inputs / "tree.tar.gz", "w:gz") as archive:
        archive.add(request_file, arcname="request.json")
    shutil.copyfile(request_file, inputs / "request.json")
    stage = ".klt/place-and-route"
    klt = bin_dir / "klt"
    klt.write_text(
        "#!/bin/sh\n"
        "[ \"$1\" = --version ] && echo 'klt 0.10.13' && exit 0\n"
        f"mkdir -p {stage}/gcd_place/openroad-logs/3a0\n"
        f'echo \'{{"stage": "floorplan"}}\' > {stage}/gcd_floorplan.commit.json\n'
        f"printf 'OpenROAD 26Q4-1310-g98c6045c72 \\n[INFO PLT-0031] Filled\\n'"
        f" > {stage}/gcd_place/openroad-logs/3a0/stdout.log\n"
        "sleep 1000\n",
        encoding="utf-8",
    )
    klt.chmod(0o755)
    spec = par_batch.build_job_spec(
        request_name="request.json",
        unit={},
        tarball_path=str(inputs / "tree.tar.gz"),
        pdk_variant=None,
        timeout_s=60,
    )
    result = subprocess.run(
        ["timeout", "3", "bash", "-c", spec.cmd],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "EDA_INPUT_DIR": str(inputs),
            "EDA_OUTPUT_DIR": str(outputs),
            "HOME": str(tmp_path),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return result, outputs


@pytest.mark.skipif(shutil.which("timeout") is None, reason="needs coreutils timeout")
def test_a_job_killed_at_its_ceiling_leaves_its_stage_files_in_outputs(
    tmp_path, monkeypatch
):
    result, outputs = _killed_job(tmp_path, monkeypatch)

    assert result.returncode == 124  # the harness's timeout, as it reports it
    artifacts = outputs / "artifacts"
    assert (artifacts / "gcd_floorplan.commit.json").read_text() == (
        '{"stage": "floorplan"}\n'
    )
    # The engine's partial transcript came off the runner with the records.
    log = artifacts / "gcd_place" / "openroad-logs" / "3a0" / "stdout.log"
    assert log.read_text() == _PARTIAL_ENGINE_LOG


def test_the_job_command_copies_the_stage_tree_when_killed_as_when_it_returns():
    spec = par_batch.build_job_spec(
        request_name="request.json",
        unit={},
        tarball_path="/unused/tree.tar.gz",
        pdk_variant=None,
        timeout_s=60,
    )
    stage = ".klt/place-and-route"
    artifacts = '"$EDA_OUTPUT_DIR/artifacts'
    copy = f'if [ -d {stage} ]; then mkdir -p {artifacts}" && cp -a'
    copy += f' {stage}/. {artifacts}/"; fi'
    assert spec.cmd.endswith(copy + "; exit $rc")  # once klt returns
    # And when the job is signalled first: the same copy as a trap in the
    # prologue, naming the tree by "$w" because it runs from any directory.
    killed = copy.replace(f"[ -d {stage} ]", f'[ -d "$w/{stage}" ]').replace(
        f"cp -a {stage}/.", f'cp -a "$w/{stage}"/.'
    )
    assert f" && trap '{killed}' TERM INT HUP && " in spec.cmd
    run = spec.cmd.index("klt place-and-route request.json")
    assert spec.cmd.index("trap '") < run < spec.cmd.rindex(copy)
