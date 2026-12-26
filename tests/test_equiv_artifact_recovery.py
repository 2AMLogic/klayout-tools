"""An interrupted writer can outlive its CLI. Its files must stay with its proof."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools import equiv, output_lock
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
    assert not previous.exists()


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
    for name in ("stage1.commit.json", "equiv_seq_stage1.log", "equiv_seq_stage1.ys"):
        public = root / name
        contents = public.read_bytes()
        public.unlink()
        public.write_bytes(contents)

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
