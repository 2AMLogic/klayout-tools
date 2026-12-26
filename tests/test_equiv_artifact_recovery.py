"""An interrupted writer can outlive its CLI. Its files must stay with its proof."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools import equiv, output_lock, remote_transport
from test_equiv_artifact_lock import (
    _GATE_BROKEN,
    _GATE_EQUIVALENT,
    _GOLD_AND,
    _SAT_SUCCESS_TEXT,
    _SEQ_GATE_BROKEN,
    _SEQ_GATE_EQUIVALENT,
    _SEQ_GOLD,
    HAVE_YOSYS,
    _comb_pair,
    _request,
    _wait_for,
    _Yosys,
)

pytestmark = [
    pytest.mark.skipif(output_lock.fcntl is None, reason="requires fcntl.flock"),
    pytest.mark.usefixtures("real_build_identity_git"),
]


@pytest.mark.parametrize("engine", ["yosys", "yosys-sequential"])
@pytest.mark.skipif(not HAVE_YOSYS, reason="requires native Yosys")
def test_killed_cli_cannot_publish_another_requests_netlist(
    tmp_path, monkeypatch, engine
):
    """The first engine writes its netlist twice, once on either side of CLI death.

    On the sequential path the waiter also has a valid older stage-1 commit.
    It must never combine that record with the interrupted engine's netlist.
    """
    monkeypatch.setenv(output_lock.LOCK_DIR_ENV, str(tmp_path / "registry"))
    sequential = engine == "yosys-sequential"
    (tmp_path / "gold.v").write_text(_SEQ_GOLD if sequential else _GOLD_AND)
    (tmp_path / "ok.v").write_text(
        _SEQ_GATE_EQUIVALENT if sequential else _GATE_EQUIVALENT
    )
    (tmp_path / "bad.v").write_text(_SEQ_GATE_BROKEN if sequential else _GATE_BROKEN)
    broken = _request(tmp_path / "broken.json", engine, "bad.v")
    assert equiv.run_equiv(broken)["status"] == "counterexample"

    wrapper = tmp_path / "park.py"
    wrapper.write_text(f"""#!{sys.executable}
import os, subprocess, sys, time
from pathlib import Path
real = {shutil.which("yosys")!r}
if sys.argv[1:2] != ["-s"]:
    os.execv(real, [real, *sys.argv[1:]])
here = Path(__file__).parent
# Keep the parsed script, exactly as a solver stalled on input would.
script = here / "engine.ys"
script.write_bytes(Path(sys.argv[2]).read_bytes())
args = [real, "-s", str(script)]
subprocess.run(args, stdout=subprocess.DEVNULL, check=True)
(here / "READY").touch()
deadline = time.monotonic() + 45
while not (here / "RELEASE").exists() and time.monotonic() < deadline:
    time.sleep(0.02)
subprocess.run(args, stdout=subprocess.DEVNULL, check=True)
(here / "DONE").touch()
""")
    wrapper.chmod(0o755)
    equivalent = _request(
        tmp_path / "ok.json", engine, "ok.v", yosys_binary=str(wrapper)
    )
    cli = [sys.executable, "-m", "klayout_tools.cli", "equiv"]
    owner = subprocess.Popen([*cli, equivalent], stdout=subprocess.DEVNULL)
    try:
        _wait_for(tmp_path / "READY")
        waiter = subprocess.Popen(
            [*cli, broken, "--resume", "--format", "json"], stdout=subprocess.PIPE
        )
        try:
            owner.kill()
            owner.wait(timeout=10)
            stdout, _ = waiter.communicate(timeout=30)
            assert waiter.returncode == 3, stdout
            report = json.loads(stdout)
        finally:
            waiter.kill()
            waiter.wait(timeout=10)
        assert report["status"] == "counterexample"
        netlist = Path(report["artifacts"]["netlist_path"])
        assert not netlist.is_symlink()
        before = netlist.read_bytes()
        (tmp_path / "RELEASE").touch()
        _wait_for(tmp_path / "DONE")
        assert netlist.read_bytes() == before
        if sequential:
            resumed = equiv.run_equiv(broken, resume=True)
            assert resumed["resume"]["resumed_stage"] == 1
            assert resumed["status"] == "counterexample"
    finally:
        (tmp_path / "RELEASE").touch()
        owner.kill()
        owner.wait(timeout=10)


def test_attempt_without_a_netlist_reports_null_after_a_success(tmp_path, monkeypatch):
    request = _comb_pair(tmp_path)
    yosys = _Yosys(_SAT_SUCCESS_TEXT)

    def write_netlist(cmd, **kwargs):
        if cmd[1:2] == ["-s"]:
            Path(cmd[2]).with_name("equiv_netlist.v").write_text("first attempt")
        return yosys(cmd, **kwargs)

    def timeout(cmd, **kwargs):
        if cmd[1:2] == ["-s"]:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return yosys(cmd, **kwargs)

    monkeypatch.setattr(equiv.subprocess, "run", write_netlist)
    previous = Path(equiv.run_equiv(request)["artifacts"]["netlist_path"])
    assert previous.is_file()
    monkeypatch.setattr(equiv.subprocess, "run", timeout)
    report = equiv.run_equiv(request)
    assert report["status"] == "inconclusive"
    assert report["artifacts"]["netlist_path"] is None
    assert not (Path(report["artifacts"]["attempt_dir"]) / previous.name).exists()


def test_resume_accepts_a_legacy_checkpoint_and_preserves_it_on_copy_failure(
    tmp_path, monkeypatch
):
    """A pre-workspace checkpoint consists entirely of plain sibling files."""
    (tmp_path / "gold.v").write_text(_SEQ_GOLD)
    (tmp_path / "ok.v").write_text(_SEQ_GATE_EQUIVALENT)
    request = _request(tmp_path / "r.json", "yosys-sequential", "ok.v")
    yosys = _Yosys("Equivalence successfully proven!\n")
    monkeypatch.setattr(equiv.subprocess, "run", yosys)
    first = equiv.run_equiv(request, resume=True)
    root = Path(first["resume"]["record_path"]).parent
    # A completed run leaves what a pre-workspace build did: plain sibling
    # files and a record that names no private directory.
    assert "evidence_dir" not in json.loads((root / "stage1.commit.json").read_text())
    assert not any(path.is_symlink() for path in root.rglob("*"))

    def fail_copy(src, dst):
        raise OSError("checkpoint copy interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copyfile", fail_copy)
        with pytest.raises(equiv.EquivError, match="checkpoint copy interrupted"):
            equiv.run_equiv(request, resume=True)

    resumed = equiv.run_equiv(request, resume=True)
    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["status"] == "equivalent"
    assert len(yosys.scripts) == 1


@pytest.mark.skipif(not HAVE_YOSYS, reason="requires native Yosys")
def test_stage1_commit_is_resumable_before_cli_finishes(tmp_path, monkeypatch):
    """Kill the very first run in stage 2, before it can publish a report."""
    monkeypatch.setenv(output_lock.LOCK_DIR_ENV, str(tmp_path / "registry"))
    (tmp_path / "gold.v").write_text(_SEQ_GOLD)
    (tmp_path / "bad.v").write_text(_SEQ_GATE_BROKEN)
    wrapper = tmp_path / "stage2.py"
    wrapper.write_text(f"""#!{sys.executable}
import os, sys, time
from pathlib import Path
ready = Path(__file__).with_name("READY")
if sys.argv[1:2] == ["-s"] and Path(sys.argv[2]).name == "equiv_seq_stage2.ys":
    if not ready.exists():
        ready.touch()
        deadline = time.monotonic() + 30
        while not ready.with_name("RELEASE").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
real = {shutil.which("yosys")!r}
os.execv(real, [real, *sys.argv[1:]])
""")
    wrapper.chmod(0o755)
    request = _request(
        tmp_path / "r.json", "yosys-sequential", "bad.v", yosys_binary=str(wrapper)
    )
    owner = subprocess.Popen(
        [sys.executable, "-m", "klayout_tools.cli", "equiv", request]
    )
    try:
        _wait_for(tmp_path / "READY")
    finally:
        owner.kill()
        owner.wait(timeout=10)
        (tmp_path / "RELEASE").touch()
    resumed = equiv.run_equiv(request, resume=True)
    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["status"] == "counterexample"


def _scp_like_pull(remote_job: Path, local_root: Path) -> None:
    """``pull_artifacts`` with a local recursive copy standing in for ``scp -r``,
    which, like it, follows links."""

    def copy(argv, timeout_s):
        shutil.copytree(remote_job / ".klt" / "equiv", argv[-1])
        return subprocess.CompletedProcess(argv, 0, "", "")

    remote_transport.pull_artifacts(
        host="remote",
        remote_job_dir=str(remote_job),
        local_artifacts_dir=str(local_root),
        job=remote_transport.JobDescription(
            label="equiv",
            inputs=[],
            command="true",
            artifacts_relative_dir=".klt/equiv",
        ),
        runner=copy,
    )


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize("engine", ["yosys", "yosys-sequential"])
@pytest.mark.parametrize("populated", [False, True])
@pytest.mark.skipif(not HAVE_YOSYS, reason="requires native Yosys")
def test_pulled_artifacts_keep_local_attempts_and_resume(
    tmp_path, monkeypatch, engine, populated
):
    monkeypatch.setenv(output_lock.LOCK_DIR_ENV, str(tmp_path / "registry"))
    sequential = engine == "yosys-sequential"
    requests = {}
    for job, gate in (
        ("local", _SEQ_GATE_EQUIVALENT if sequential else _GATE_EQUIVALENT),
        ("remote", _SEQ_GATE_BROKEN if sequential else _GATE_BROKEN),
    ):
        (tmp_path / job).mkdir()
        (tmp_path / job / "gold.v").write_text(_SEQ_GOLD if sequential else _GOLD_AND)
        (tmp_path / job / "gate.v").write_text(gate)
        requests[job] = _request(tmp_path / job / "r.json", engine, "gate.v")
    root = tmp_path / "local" / ".klt" / "equiv"
    kept = {}
    if populated:
        attempt = equiv.run_equiv(requests["local"])["artifacts"]["attempt_dir"]
        kept = _files(Path(attempt))
    assert equiv.run_equiv(requests["remote"])["status"] == "counterexample"

    _scp_like_pull(tmp_path / "remote", root)

    if populated:
        assert _files(Path(attempt)) == kept
    # The retrieved proof is the remote request's: resume it, then prove afresh.
    (tmp_path / "local" / "gate.v").write_text(
        (tmp_path / "remote" / "gate.v").read_text()
    )
    resumed = equiv.run_equiv(requests["local"], resume=True)
    assert resumed["status"] == "counterexample"
    assert resumed["resume"]["resumed_stage"] == (1 if sequential else 0)
    assert equiv.run_equiv(requests["local"])["status"] == "counterexample"


def _committed_sequential_proof(tmp_path: Path) -> str:
    (tmp_path / "gold.v").write_text(_SEQ_GOLD)
    (tmp_path / "ok.v").write_text(_SEQ_GATE_EQUIVALENT)
    return _request(tmp_path / "r.json", "yosys-sequential", "ok.v")


@pytest.mark.parametrize(
    "failure", [KeyboardInterrupt(), subprocess.TimeoutExpired("yosys", 1)]
)
def test_failed_retry_keeps_the_committed_checkpoint(tmp_path, monkeypatch, failure):
    request = _committed_sequential_proof(tmp_path)
    yosys = _Yosys("Equivalence successfully proven!\n")
    monkeypatch.setattr(equiv.subprocess, "run", yosys)
    equiv.run_equiv(request)

    def fail(cmd, **kwargs):
        if cmd[1:2] == ["-s"]:
            raise failure
        return yosys(cmd, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(equiv.subprocess, "run", fail)
        if isinstance(failure, KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                equiv.run_equiv(request)
        else:
            assert equiv.run_equiv(request)["status"] == "inconclusive"

    resumed = equiv.run_equiv(request, resume=True)
    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["status"] == "equivalent"


@pytest.mark.skipif(not HAVE_YOSYS, reason="requires native Yosys")
def test_cli_killed_during_a_retry_keeps_the_committed_checkpoint(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(output_lock.LOCK_DIR_ENV, str(tmp_path / "registry"))
    _committed_sequential_proof(tmp_path)
    wrapper = tmp_path / "park.py"
    wrapper.write_text(f"""#!{sys.executable}
import os, sys, time
from pathlib import Path
here = Path(__file__).parent
if sys.argv[1:2] == ["-s"] and (here / "PARK").exists():
    (here / "READY").touch()
    time.sleep(20)
    sys.exit(1)
real = {shutil.which("yosys")!r}
os.execv(real, [real, *sys.argv[1:]])
""")
    wrapper.chmod(0o755)
    request = _request(
        tmp_path / "r.json", "yosys-sequential", "ok.v", yosys_binary=str(wrapper)
    )
    equiv.run_equiv(request)
    (tmp_path / "PARK").touch()
    owner = subprocess.Popen(
        [sys.executable, "-m", "klayout_tools.cli", "equiv", request]
    )
    try:
        _wait_for(tmp_path / "READY")
    finally:
        owner.kill()
        owner.wait(timeout=10)
    (tmp_path / "PARK").unlink()

    resumed = equiv.run_equiv(request, resume=True)
    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["status"] == "equivalent"


@pytest.mark.parametrize("engine", ["yosys", "yosys-sequential"])
@pytest.mark.skipif(not HAVE_YOSYS, reason="requires native Yosys")
def test_a_previous_reports_netlist_can_be_the_next_input(tmp_path, engine):
    sequential = engine == "yosys-sequential"
    (tmp_path / "gold.v").write_text(_SEQ_GOLD if sequential else _GOLD_AND)
    (tmp_path / "ok.v").write_text(
        _SEQ_GATE_EQUIVALENT if sequential else _GATE_EQUIVALENT
    )
    first = equiv.run_equiv(_request(tmp_path / "r.json", engine, "ok.v"))
    again = tmp_path / "again.json"
    request = json.loads((tmp_path / "r.json").read_text())
    request["gate"] = {"sources": [first["artifacts"]["netlist_path"]], "top": "gate"}
    again.write_text(json.dumps(request))

    assert equiv.run_equiv(str(again))["status"] == "equivalent"


@pytest.mark.parametrize("engine", ["yosys", "yosys-sequential"])
def test_report_names_an_attempt_no_later_run_rewrites(
    tmp_path, monkeypatch, capsys, engine
):
    (tmp_path / "gold.v").write_text(_SEQ_GOLD)
    requests = []
    for name in ("first", "second"):
        (tmp_path / f"{name}.v").write_text(_SEQ_GATE_EQUIVALENT)
        requests.append(_request(tmp_path / f"{name}.json", engine, f"{name}.v"))
    success = (
        "Equivalence successfully proven!\n"
        if engine == "yosys-sequential"
        else _SAT_SUCCESS_TEXT
    )
    monkeypatch.setattr(equiv.subprocess, "run", _Yosys(success))

    first = equiv.run_equiv(requests[0])
    equiv.run_equiv(requests[1])

    script = Path(first["artifacts"]["script_path"])
    pinned = Path(first["artifacts"]["attempt_dir"]) / script.name
    assert "first.v" in pinned.read_text()
    assert "second.v" in script.read_text()
    # The per-run directory is not drift.
    report = tmp_path / "report.json"
    report.write_text(json.dumps(equiv.run_equiv(requests[0])))
    checked = equiv.rerun_equiv_report(str(report), requests[0])
    assert checked["status"] == "match", checked
