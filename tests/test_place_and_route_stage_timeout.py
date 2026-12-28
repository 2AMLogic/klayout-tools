"""A local stage deadline applies to the engine and its process group."""

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from _openroad_driver_support import alive
from klayout_tools import _openroad_engine as engine
from klayout_tools import place_and_route as flow
from klayout_tools.cli import main
from test_place_and_route import _base_request, _write_request
from test_place_and_route_batch import _run
from test_place_and_route_batch import fake as fake
from test_place_and_route_resume import _env, _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.mark.parametrize(
    "bad", [True, False, 0, -1, None, "5", float("nan"), float("inf"), -float("inf")]
)
def test_invalid_stage_timeout_is_a_request_error(tmp_path, bad):
    path = _write_request(tmp_path / "request.json", _base_request(stage_timeout_s=bad))
    with pytest.raises(
        flow.PlaceAndRouteError, match=r"request\.stage_timeout_s.*positive"
    ):
        flow.load_request(path)


def test_batch_worker_stage_deadline_and_whole_job_timeout(fake):
    path = Path(fake.request_path)
    request = json.loads(path.read_text())
    request.update(stage_timeout_s=2.5, batch={"job_timeout_s": 900})
    _write_request(path, request)
    assert _run(fake)["status"] == "ok"
    for job_id in fake.launched:
        job = json.loads(fake.upload(job_id, "job.json").read_text())
        unit = json.loads(fake.upload(job_id, "request.json").read_text())
        assert job["timeout_seconds"] == 900
        assert unit["stage_timeout_s"] == 2.5


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX process groups")
@pytest.mark.parametrize("wrapper_exit", ["wait", "exit 0"])
def test_timeout_retains_logs_kills_group_and_resumes(
    tmp_path, monkeypatch, capsys, wrapper_exit
):
    path = _env(tmp_path, monkeypatch, stage_timeout_s=0.5, target_stage="place")
    artifacts = tmp_path / "artifacts"
    wrapper = tmp_path / "openroad"
    wrapper.write_text(
        "#!/bin/sh\n"
        'echo "$$" > "$STUB_DIR/wrapper.pid"\n'
        "echo 'placement began'\n"
        "echo 'partial diagnostic' >&2\n"
        'echo partial > "$STUB_DIR/artifacts/gcd_place.odb"\n'
        '(trap "" TERM; sleep 1.5; echo "ran past deadline"; exec sleep 12) &\n'
        'echo "$!" > "$STUB_DIR/child.pid"\n'
        f"{wrapper_exit}\n"
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("STUB_DIR", str(tmp_path))
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    successful_stage = engine.Popen

    def launch(argv, **kwargs):
        if argv[-1].endswith("_place.tcl"):
            return subprocess.Popen(argv, **kwargs)
        return successful_stage(argv, **kwargs)

    try:
        with monkeypatch.context() as slow:
            slow.setattr(engine, "Popen", launch)
            assert main(["place-and-route", path, "--format", "json"]) == 1
        error = json.loads(capsys.readouterr().err)["error"]
        message, _, record_json = error["message"].partition(
            " -- openroad invocation: "
        )
        assert "pnr_gcd_place.tcl timed out after 0.5 seconds" in message
        record = json.loads(record_json)
        assert record["outcome"] == "timed_out"
        assert (
            tmp_path / record["stdout_path"]["path"]
        ).read_text() == "placement began\n"
        assert (
            tmp_path / record["stderr_path"]["path"]
        ).read_text() == "partial diagnostic\n"
        for name in ("wrapper", "child"):
            pid = int((tmp_path / f"{name}.pid").read_text())
            deadline = time.monotonic() + 1
            while alive(pid) and time.monotonic() < deadline:
                time.sleep(0.01)
            assert not alive(pid), f"{name} survived the timeout"
    finally:
        pidfile = tmp_path / "wrapper.pid"
        if pidfile.exists():
            try:
                os.killpg(int(pidfile.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass

    assert (artifacts / "gcd_floorplan.commit.json").is_file()
    assert (artifacts / "gcd_place.odb").read_text() == "partial\n"
    assert not (artifacts / "gcd_place.commit.json").exists()
    request = json.loads(Path(path).read_text())
    request["stage_timeout_s"] = 10
    _write_request(Path(path), request)
    ran = _record_stage_runs(monkeypatch)
    assert main(["place-and-route", path, "--resume", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["resume"]["resumed_stages"] == [
        "floorplan"
    ]
    assert ran == ["place"]
    assert (artifacts / "gcd_place.commit.json").is_file()
