"""``klt equiv`` owns its ``.klt/equiv/`` artifact directory for the whole
run (issue #11349).

Every artifact of a run has a fixed name under the request directory's
``.klt/equiv/``, so two requests run at once from one directory used to
overwrite each other's scripts, netlists and logs: Yosys executed whichever
script was on disk when it opened it, and a run reported ``"equivalent"``
for a broken pair while still naming its own inputs. A run now takes the
shared output-directory lock (:mod:`klayout_tools.output_lock`, issue
#2770) before anything under that directory is created or read and holds it
until its report is built, so concurrent runs serialize instead of
interleaving.

- **Deterministic tests** mock Yosys and park runs at chosen points, with a
  real second process (``test_output_lock.Holder``) or a thread owning the
  directory: a run waits for the owner and then proceeds; past
  ``LOCK_WAIT_S`` it fails with the shared ``outdir_locked`` code (CLI exit
  ``1``, no report, nothing written); a host that cannot lock fails at
  once; cheap-mode ``--check`` takes no lock; a ``--resume`` run never
  looks at its record while another run is mid-flight in the directory.
- **The acceptance regression** (skipif without ``yosys``) launches two
  real ``klt equiv`` processes for two requests in one directory -- one
  equivalent, one broken -- with overlapping lifetimes for both engines and
  checks that each verdict is its own. The broken run's ``yosys`` is a
  wrapper that signals readiness at its first script and then waits,
  bounded, for the other run -- so the test also passes if runs serialize
  and the other run can only finish after the wrapper is released.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import equiv, equiv_artifacts, output_lock
from klayout_tools.cli import main
from klayout_tools.equiv import EquivError, run_equiv
from test_output_lock import Holder

pytestmark = [
    pytest.mark.skipif(
        output_lock.fcntl is None, reason="output-directory locking needs fcntl.flock"
    ),
    pytest.mark.usefixtures("real_build_identity_git"),
]

HAVE_YOSYS = shutil.which("yosys") is not None


@pytest.fixture(autouse=True)
def _registry(tmp_path_factory, monkeypatch):
    """A private lock registry, inherited by the holder and CLI processes."""
    registry = tmp_path_factory.mktemp("klt-lock-registry")
    monkeypatch.setenv(output_lock.LOCK_DIR_ENV, str(registry))


#: Every park below is bounded and released by the test; a run that never
#: reaches or leaves it fails the test instead of hanging the suite.
_BOUND_S = 30.0

_GOLD_AND = """\
module top(input a, input b, output y);
  assign y = a & b;
endmodule
"""
_GATE_EQUIVALENT = """\
module top(input a, input b, output y);
  assign y = b & a;
endmodule
"""
_GATE_BROKEN = """\
module top(input a, input b, output y);
  assign y = a | b;
endmodule
"""

_SEQ_GOLD = """\
module top(input clk, input d, output reg q);
  always @(posedge clk) q <= d;
endmodule
"""
_SEQ_GATE_EQUIVALENT = """\
module top(input clk, input d, output reg q);
  wire d_buf = ~(~d);
  always @(posedge clk) q <= d_buf;
endmodule
"""
_SEQ_GATE_BROKEN = """\
module top(input clk, input d, output reg q);
  always @(posedge clk) q <= ~d;
endmodule
"""

_SAT_SUCCESS_TEXT = "SAT proof finished - no model found: SUCCESS!\n"
_SEQ_ALL_PROVEN_TEXT = """\
4. Executing EQUIV_STATUS pass.
Equivalence successfully proven!
"""


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _request(path: Path, engine: str, gate: str, **extra: object) -> str:
    return _write(
        path,
        json.dumps(
            {
                "engine": engine,
                "gold": {"sources": ["gold.v"], "top": "top"},
                "gate": {"sources": [gate], "top": "top"},
                **extra,
            }
        ),
    )


def _comb_pair(tmp_path: Path, name: str = "r.json") -> str:
    _write(tmp_path / "gold.v", _GOLD_AND)
    _write(tmp_path / "gate.v", _GATE_EQUIVALENT)
    return _request(tmp_path / name, "yosys", "gate.v")


def _out_dir(tmp_path: Path) -> Path:
    return tmp_path / ".klt" / "equiv"


class _Yosys:
    """A ``subprocess.run`` stand-in for ``yosys``: answers the ``-V`` probe
    and every ``-s <script>`` from canned text. The first script call after
    :meth:`arm` parks until :attr:`release` is set (bounded), standing in
    for a run that is mid-flight with its script already written."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.entered = threading.Event()
        self.release = threading.Event()
        self.scripts: list[str] = []
        self._armed = False

    def arm(self) -> None:
        self._armed = True

    def __call__(self, cmd, **kwargs):
        if cmd[1:2] == ["-s"]:
            self.scripts.append(Path(cmd[2]).read_text(encoding="utf-8"))
            if self._armed:
                self._armed = False
                self.entered.set()
                assert self.release.wait(timeout=_BOUND_S), "never released"
            return fake_completed(stdout=self.text, returncode=0)
        if cmd[1:] == ["-V"]:
            return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
        raise AssertionError(f"unexpected subprocess.run call: {cmd!r}")


class _Run:
    """``target()`` on a thread; ``report`` once it has returned."""

    def __init__(self, target) -> None:
        self.outcome: dict[str, object] = {}
        self._thread = threading.Thread(target=self._target, args=(target,))
        self._thread.start()

    def _target(self, target) -> None:
        try:
            self.outcome["report"] = target()
        except BaseException as exc:  # surfaced by `report` or `error`
            self.outcome["error"] = exc

    def join(self, timeout: float = _BOUND_S) -> bool:
        self._thread.join(timeout)  # True once the call returned
        return not self._thread.is_alive()

    @property
    def report(self) -> dict:
        assert "error" not in self.outcome, repr(self.outcome.get("error"))
        return self.outcome["report"]  # type: ignore[return-value]


def _assert_refused(capsys, out_dir: Path, pid: int | None) -> None:
    """The CLI's contention envelope: no report on stdout, an error naming
    the owned directory and its owner."""
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "equiv"
    assert error["code"] == "outdir_locked"
    assert output_lock.canonical_dir(out_dir) in error["message"]
    assert pid is None or str(pid) in error["message"]


# --------------------------------------------------------------------------- #
# A run waits for the owner of its artifact directory
# --------------------------------------------------------------------------- #


def test_run_waits_for_another_process_then_proceeds(tmp_path, monkeypatch):
    """A real second process owns ``.klt/equiv``: the run waits -- creating
    nothing, since a refused run must leave the directory untouched -- and
    completes with its own verdict once that owner is gone."""
    request = _comb_pair(tmp_path)
    monkeypatch.setattr(equiv.subprocess, "run", _Yosys(_SAT_SUCCESS_TEXT))
    out_dir = _out_dir(tmp_path)
    holder = Holder(out_dir)
    try:
        waiting = _Run(lambda: run_equiv(request))
        assert not waiting.join(0.3)
        assert not out_dir.exists()
    finally:
        holder.kill()

    assert waiting.join()
    assert waiting.report["status"] == "equivalent"


def test_run_gives_up_after_the_wait_bound(tmp_path, monkeypatch, capsys):
    """Past ``LOCK_WAIT_S`` a run stops waiting: ``EquivError`` with the
    shared ``outdir_locked`` code and the owner's diagnostics, which the CLI
    reports as ``klt sta`` does (exit ``1`` in both formats, nothing
    written) and which a retry survives once the owner is gone."""
    request = _comb_pair(tmp_path)
    monkeypatch.setattr(equiv.subprocess, "run", _Yosys(_SAT_SUCCESS_TEXT))
    monkeypatch.setattr(equiv_artifacts, "LOCK_WAIT_S", 0.2)
    monkeypatch.setattr(equiv_artifacts, "LOCK_POLL_S", 0.02)
    out_dir = _out_dir(tmp_path)
    holder = Holder(out_dir)
    try:
        with pytest.raises(EquivError) as info:
            run_equiv(request)
        assert info.value.code == output_lock.CODE_LOCKED
        assert str(holder.proc.pid) in str(info.value)
        assert "already waited 0.2 s" in str(info.value)

        assert main(["equiv", request, "--format", "json"]) == 1
        _assert_refused(capsys, out_dir, holder.proc.pid)
        assert main(["equiv", request, "--format", "text"]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("klt equiv: output directory ")
        assert "owned by another run" in captured.err
        assert not out_dir.exists()
    finally:
        holder.release()

    assert main(["equiv", request, "--format", "json"]) == 0


def test_host_that_cannot_lock_is_refused_at_once(tmp_path, monkeypatch):
    """``outdir_lock_unavailable`` is not contention: waiting cannot change
    it, so the run fails immediately whatever the wait bound is."""
    request = _comb_pair(tmp_path)
    monkeypatch.setattr(equiv.subprocess, "run", _Yosys(_SAT_SUCCESS_TEXT))
    monkeypatch.setattr(equiv_artifacts, "LOCK_WAIT_S", 30.0)
    registry = tmp_path / "registry"
    _write(registry, "a file cannot be the lock registry directory\n")
    monkeypatch.setenv(output_lock.LOCK_DIR_ENV, str(registry))

    started = time.monotonic()
    with pytest.raises(EquivError) as info:
        run_equiv(request)

    assert info.value.code == output_lock.CODE_UNAVAILABLE
    assert time.monotonic() - started < 10
    assert not _out_dir(tmp_path).exists()


def test_uncreatable_artifact_directory_is_a_clean_error(tmp_path, monkeypatch):
    """Ownership is taken first and the lock lives outside the artifact
    root, so a root that cannot be created still reports the usual error."""
    request = _comb_pair(tmp_path)
    monkeypatch.setattr(equiv.subprocess, "run", _Yosys(_SAT_SUCCESS_TEXT))
    _write(tmp_path / ".klt", "a file where the artifact root's parent goes\n")

    with pytest.raises(EquivError, match="could not create output directory"):
        run_equiv(request)


def test_cheap_check_takes_no_lock_but_a_rerun_waits(tmp_path, monkeypatch, capsys):
    """``--check`` without ``--rerun`` only re-hashes inputs, so it verifies
    a committed report while another run owns the directory; ``--check
    --rerun`` runs the proof, so it waits for that run like any other."""
    request = _comb_pair(tmp_path)
    monkeypatch.setattr(equiv.subprocess, "run", _Yosys(_SAT_SUCCESS_TEXT))
    assert main(["equiv", request, "--format", "json"]) == 0
    committed = _write(tmp_path / "report.json", capsys.readouterr().out)

    holder = Holder(_out_dir(tmp_path))
    try:
        assert main(["equiv", request, "--check", committed, "--format", "json"]) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "match"

        rerun = _Run(
            lambda: main(
                ["equiv", request, "--check", committed, "--rerun", "--format", "json"]
            )
        )
        assert not rerun.join(0.3)
        assert capsys.readouterr().out == ""
    finally:
        holder.release()

    assert rerun.join()
    assert rerun.report == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


# --------------------------------------------------------------------------- #
# --resume never looks at its record while another run is mid-flight
# --------------------------------------------------------------------------- #


def _seq_pair(tmp_path: Path, gate_file: str, gate: str) -> str:
    _write(tmp_path / "gold.v", _SEQ_GOLD)
    _write(tmp_path / gate_file, gate)
    return _request(tmp_path / f"{gate_file}.json", "yosys-sequential", gate_file)


def test_resume_waits_for_a_run_in_flight_and_adopts_only_its_own_record(
    tmp_path, monkeypatch
):
    """Request ``x`` committed an ``all_proven`` stage-1 record. A second
    request ``y`` then starts in the same directory and is parked inside
    stage 1 -- its script written, its log and record not yet. ``x
    --resume`` started meanwhile used to validate ``x``'s record against
    whatever was on disk at that moment; it now waits until ``y`` has
    finished, finds ``y``'s record, discards it by fingerprint, re-runs
    stage 1 and reports ``x``'s own verdict -- and once ``x`` has
    recommitted, an unchanged ``x --resume`` still adopts its record."""
    x = _seq_pair(tmp_path, "gate_x.v", _SEQ_GATE_EQUIVALENT)
    y = _seq_pair(tmp_path, "gate_y.v", _SEQ_GATE_BROKEN)
    yosys = _Yosys(_SEQ_ALL_PROVEN_TEXT)
    monkeypatch.setattr(equiv.subprocess, "run", yosys)
    assert run_equiv(x)["status"] == "equivalent"

    assert len(yosys.scripts) == 1

    yosys.arm()
    y_run = _Run(lambda: run_equiv(y))
    assert yosys.entered.wait(timeout=_BOUND_S)
    assert "gate_y.v" in yosys.scripts[-1]
    resumed = _Run(lambda: run_equiv(x, resume=True))
    assert not resumed.join(0.3), "resume ran while another run owned the dir"
    assert len(yosys.scripts) == 2, "the resumed run reached Yosys early"

    yosys.release.set()
    assert resumed.join() and y_run.join()
    assert len(yosys.scripts) == 3, "the resumed run re-ran stage 1 itself"

    report = resumed.report
    assert report["resume"]["resumed_stage"] == 0
    assert [d["code"] for d in report["diagnostics"]] == [
        "resume_stage_record_discarded"
    ]
    assert "fingerprint mismatch" in report["diagnostics"][0]["message"]
    assert report["status"] == "equivalent"
    assert report["gate"]["sources"] == [str(tmp_path / "gate_x.v")]
    assert y_run.report["status"] == "equivalent"

    again = run_equiv(x, resume=True)
    assert again["resume"]["resumed_stage"] == 1
    assert again["diagnostics"] == []


# --------------------------------------------------------------------------- #
# The acceptance regression: two overlapping processes, both engines
# --------------------------------------------------------------------------- #

#: A ``yosys`` stand-in that records each script it runs, then runs the real
#: one; ``yosys_hold.py`` also signals ``READY`` at its first script and waits,
#: bounded, for ``RELEASE`` -- the moment the issue's reproduction overwrote it.
_WRAPPER = """\
#!{python}
import os, sys, time
real = {real!r}
here = os.path.dirname(os.path.abspath(__file__))
tag = os.path.basename(__file__).split(".")[0]
prefix = "exec_" + tag + "_"
if sys.argv[1:2] == ["-s"]:
    mine = [name for name in os.listdir(here) if name.startswith(prefix)]
    with open(sys.argv[2], encoding="utf-8") as src, open(
        os.path.join(here, prefix + str(len(mine)) + ".ys"), "w", encoding="utf-8"
    ) as dst:
        dst.write(src.read())
    if tag == "yosys_hold" and not mine:
        open(os.path.join(here, "READY"), "w").close()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not os.path.exists(
            os.path.join(here, "RELEASE")
        ):
            time.sleep(0.02)
os.execv(real, [real] + sys.argv[1:])
"""


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + _BOUND_S
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.02)


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.parametrize("engine", ["yosys", "yosys-sequential"])
def test_overlapping_processes_each_report_their_own_verdict(tmp_path, engine):
    """Two requests share a directory and a gold design: an equivalent gate
    and a broken one. The broken run's ``yosys`` is held after its script
    was written; the equivalent run starts meanwhile and runs to
    completion if it can -- under serialization it waits for the broken
    run -- then the broken run's real Yosys executes. Each process must
    report its own verdict and have executed its own script."""
    gold, ok, bad = _SEQ_GOLD, _SEQ_GATE_EQUIVALENT, _SEQ_GATE_BROKEN
    if engine == "yosys":
        gold, ok, bad = _GOLD_AND, _GATE_EQUIVALENT, _GATE_BROKEN
    _write(tmp_path / "gold.v", gold)
    _write(tmp_path / "gate_eq.v", ok)
    _write(tmp_path / "gate_broken.v", bad)
    for name in ("yosys_rec", "yosys_hold"):
        wrapper = tmp_path / f"{name}.py"
        _write(
            wrapper,
            _WRAPPER.format(python=sys.executable, real=shutil.which("yosys")),
        )
        wrapper.chmod(0o755)
    equivalent = _request(
        tmp_path / "equivalent.json",
        engine,
        "gate_eq.v",
        yosys_binary="./yosys_rec.py",
    )
    broken = _request(
        tmp_path / "broken.json",
        engine,
        "gate_broken.v",
        yosys_binary="./yosys_hold.py",
    )

    def argv(request: str) -> list[str]:
        return [sys.executable, "-m", "klayout_tools.cli", "equiv", request]

    held = subprocess.Popen(
        [*argv(broken), "--format", "json"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    procs = [held]
    try:
        _wait_for(tmp_path / "READY")
        other = subprocess.Popen(
            [*argv(equivalent), "--format", "json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        procs.append(other)
        try:
            other.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
        (tmp_path / "RELEASE").touch()
        outputs = []
        for proc in procs:
            out, err = proc.communicate(timeout=120)
            assert proc.returncode in (0, 3), (proc.returncode, out, err[-2000:])
            outputs.append(json.loads(out))
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()

    broken_report, equivalent_report = outputs
    assert broken_report["status"] == "counterexample"
    assert broken_report["gate"]["sources"] == [str(tmp_path / "gate_broken.v")]
    assert equivalent_report["status"] == "equivalent"
    assert equivalent_report["gate"]["sources"] == [str(tmp_path / "gate_eq.v")]
    executed = {
        name: (tmp_path / f"exec_{name}_0.ys").read_text(encoding="utf-8")
        for name in ("yosys_hold", "yosys_rec")
    }
    assert "gate_broken.v" in executed["yosys_hold"]
    assert "gate_eq.v" not in executed["yosys_hold"]
    assert "gate_eq.v" in executed["yosys_rec"]
    assert "gate_broken.v" not in executed["yosys_rec"]
