"""``klt erc --progress``: stage lines and a heartbeat on stderr (issue #10717).

``klt erc`` printed nothing between start and the final report, so a long run
on a dense layout could not be told from a hang. The flag is ``klt extract``'s
and ``klt lvs``'s: stage lines and a heartbeat on **stderr** only, with the
JSON report unchanged. New file rather than a ``tests/test_erc.py`` addition:
that file sits at its file-size ceiling.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import io
import json
import os
import re
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterator
from pathlib import Path

import klayout.db as kdb
import pytest

import klayout_tools.erc as erc
import klayout_tools.erc_progress as erc_progress
from klayout_tools._broken_pipe import accepts_line, print_best_effort
from klayout_tools.cli import main
from klayout_tools.erc import run_erc
from klayout_tools.extract_progress import StageTimer
from test_erc import DBU, _um

UNTIED_STAGES = [
    "connectivity_extraction",
    "l2n_extract_netlist",
    "l2n_extract_netlist",
    "connectivity_extraction",
    "gate_loop",
    "gate_loop",
    "net_findings",
    "net_findings",
]
TIE_STAGES = [
    "tie_extraction",
    "l2n_extract_netlist",
    "l2n_extract_netlist",
    "tie_extraction",
    "substrate_pass",
    "substrate_pass",
]
SILENCE_NOTE = "-- no further output until it returns"


def _write_inputs(dir_path: Path, *, tie: bool) -> tuple[str, str]:
    """A layout of three candidate nets and its spec, as ``(gds, spec)``.

    Gate ``A`` is routed up to ``met1`` and labelled; gate ``B`` is a bare
    poly bar; a third net is a gateless ``li1`` island, the candidate the gate
    loop skips for want of gate area. ``tie`` adds a well whose tap sits on a
    labelled ``VDD`` rail (a fourth net), so the spec declares ``ties`` and
    the tie and substrate stages run.
    """
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    poly = layout.layer(1, 0)
    licon = layout.layer(2, 0)
    li1 = layout.layer(3, 0)
    label = layout.layer(3, 5)
    mcon = layout.layer(4, 0)
    met1 = layout.layer(5, 0)

    top.shapes(poly).insert(kdb.Box.new(_um(0), _um(0), _um(1), _um(1)))
    top.shapes(licon).insert(kdb.Box.new(_um(0.2), _um(0.2), _um(0.4), _um(0.4)))
    top.shapes(li1).insert(kdb.Box.new(_um(0), _um(0), _um(2), _um(1)))
    top.shapes(label).insert(kdb.Text("A", kdb.Trans(_um(1), _um(0.5))))
    top.shapes(mcon).insert(kdb.Box.new(_um(0.5), _um(0.3), _um(0.7), _um(0.5)))
    top.shapes(met1).insert(kdb.Box.new(_um(0), _um(0), _um(3), _um(0.5)))

    top.shapes(poly).insert(kdb.Box.new(_um(10), _um(0), _um(10.5), _um(1)))

    top.shapes(li1).insert(kdb.Box.new(_um(0), _um(10), _um(1), _um(11)))

    spec: dict = {
        "stackup": [
            {"name": "poly", "layer": "1/0", "role": "gate"},
            {"name": "li1", "layer": "3/0", "label_layer": "3/5"},
            {"name": "met1", "layer": "5/0"},
        ],
        "vias": [
            {"name": "licon", "layer": "2/0", "between": ["poly", "li1"]},
            {"name": "mcon", "layer": "4/0", "between": ["li1", "met1"]},
        ],
    }
    if tie:
        well = layout.layer(10, 0)
        tap = layout.layer(11, 0)
        top.shapes(well).insert(kdb.Box.new(_um(20), _um(0), _um(24), _um(4)))
        top.shapes(tap).insert(kdb.Box.new(_um(21), _um(1), _um(22), _um(2)))
        top.shapes(li1).insert(kdb.Box.new(_um(20.5), _um(0.5), _um(22.5), _um(2.5)))
        top.shapes(label).insert(kdb.Text("VDD", kdb.Trans(_um(21), _um(1.5))))
        spec["ties"] = [
            {
                "name": "nwell_tie",
                "well_layer": "10/0",
                "tap_layer": "11/0",
                "connect_to": "li1",
                "net": "VDD",
            }
        ]
    dir_path.mkdir(exist_ok=True)
    gds = dir_path / "layout.gds"
    layout.write(str(gds))
    spec_path = dir_path / "spec.json"
    spec_path.write_text(json.dumps(spec))
    return str(gds), str(spec_path)


def _stages(err: str) -> list[str]:
    """Every stage named on a ``started`` or ``finished`` line, in order."""
    return re.findall(r"^klt erc: (\S+) (?:started|finished)", err, flags=re.M)


def _lines(err: str, fragment: str) -> list[str]:
    return [line for line in err.splitlines() if fragment in line]


@pytest.fixture
def slow_gate_loop(monkeypatch):
    """A 10 ms heartbeat and a gate loop slow enough for it to fire in."""
    monkeypatch.setattr(
        erc_progress,
        "StageTimer",
        functools.partial(StageTimer, heartbeat_s=0.01),
    )
    accumulate = erc._accumulated_levels

    def slow(*args, **kwargs):
        time.sleep(0.05)
        return accumulate(*args, **kwargs)

    monkeypatch.setattr(erc, "_accumulated_levels", slow)


def test_progress_goes_to_stderr_and_stdout_stays_json(tmp_path, capsys):
    gds, spec = _write_inputs(tmp_path, tie=False)

    assert main(["erc", gds, spec, "--progress", "--format", "json"]) == 3
    captured = capsys.readouterr()

    report = json.loads(captured.out)
    assert report["gate_count"] == 2 and "timing" not in report
    assert captured.err
    unexpected_lines = [
        line for line in captured.err.splitlines() if not line.startswith("klt erc: ")
    ]
    assert not unexpected_lines


def test_tie_stages_appear_only_when_the_spec_declares_ties(tmp_path, capsys):
    tied = _write_inputs(tmp_path / "tied", tie=True)
    untied = _write_inputs(tmp_path / "untied", tie=False)

    for inputs, middle in ((untied, []), (tied, TIE_STAGES)):
        main(["erc", *inputs, "--progress", "--format", "json"])
        stages = _stages(capsys.readouterr().err)
        assert stages == ["run", *UNTIED_STAGES, *middle, "run"]


def test_native_extraction_is_announced_with_the_silence_note(tmp_path, capsys):
    gds, spec = _write_inputs(tmp_path, tie=True)

    main(["erc", gds, spec, "--progress", "--format", "json"])
    err = capsys.readouterr().err

    announced = _lines(err, "l2n_extract_netlist started")
    assert len(announced) == 2
    assert all(line.endswith(f" {SILENCE_NOTE}") for line in announced)
    assert not any(SILENCE_NOTE in line for line in _lines(err, "finished"))


def test_gate_loop_counts_every_candidate_net(tmp_path, capsys):
    """The loop's total is extracted nets, not gates: the gateless ``li1``
    island takes the loop's early ``continue`` and is still counted."""
    gds, spec = _write_inputs(tmp_path, tie=False)

    report = run_erc(gds, spec, progress=True)
    err = capsys.readouterr().err

    assert report["gate_count"] == 2
    (finished,) = _lines(err, "gate_loop finished")
    assert finished.endswith("-- 3/3 nets")


def test_gate_loop_heartbeat_carries_the_net_count(tmp_path, capsys, slow_gate_loop):
    gds, spec = _write_inputs(tmp_path, tie=False)

    run_erc(gds, spec, progress=True)
    err = capsys.readouterr().err

    counts = [
        int(done)
        for done in re.findall(
            r"^klt erc: gate_loop still running \(.*\) -- (\d+)/3 nets$",
            err,
            flags=re.M,
        )
    ]
    assert counts and counts == sorted(counts)


def test_default_off_a_tty_is_heartbeat_only(tmp_path, capsys, slow_gate_loop):
    gds, spec = _write_inputs(tmp_path, tie=False)

    assert main(["erc", gds, spec, "--format", "json"]) == 3
    captured = capsys.readouterr()

    json.loads(captured.out)
    assert re.search(
        r"^klt erc: gate_loop still running \(.*\) -- \d+/3 nets$",
        captured.err,
        flags=re.M,
    )
    assert _stages(captured.err) == []
    assert all("still running" in line for line in captured.err.splitlines())


def test_default_on_a_tty_writes_nothing(tmp_path, capsys, slow_gate_loop, monkeypatch):
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    gds, spec = _write_inputs(tmp_path, tie=False)

    assert main(["erc", gds, spec, "--format", "json"]) == 3
    assert capsys.readouterr().err == ""


def test_no_progress_writes_nothing(tmp_path, capsys, slow_gate_loop):
    gds, spec = _write_inputs(tmp_path, tie=False)

    assert main(["erc", gds, spec, "--no-progress", "--format", "json"]) == 3
    captured = capsys.readouterr()

    assert captured.err == ""
    json.loads(captured.out)


def test_report_is_the_same_under_every_progress_setting(tmp_path, capsys):
    gds, spec = _write_inputs(tmp_path, tie=True)

    plain = run_erc(gds, spec)
    capsys.readouterr()

    for progress in (True, "heartbeat", False):
        report = run_erc(gds, spec, progress=progress)
        capsys.readouterr()

        assert report == plain
    assert "timing" not in plain


@pytest.mark.parametrize("flag", ["--progress", "--no-progress"])
def test_progress_is_a_layout_only_flag(tmp_path, capsys, flag):
    _, spec = _write_inputs(tmp_path, tie=False)

    for mode in (["--validate-spec", spec], ["--pnr-response", "run.json"]):
        assert main(["erc", *mode, flag]) == 1
        assert "--progress" in capsys.readouterr().err

    assert main(["erc", "--validate-spec", spec, "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "valid"
    assert captured.err == ""


def test_check_accepts_the_flag_and_ignores_it(tmp_path, capsys):
    (tmp_path / ".git").mkdir()
    gds, spec = _write_inputs(tmp_path / "inputs", tie=False)
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(run_erc(gds, spec)))
    capsys.readouterr()

    assert main(["erc", "--check", str(saved), "--progress", "--format", "json"]) == 0
    captured = capsys.readouterr()

    assert json.loads(captured.out)["status"] == "match"
    assert captured.err == ""


# --- A stderr nobody reads never changes how the run ends -------------------
#
# Only a process shows these faults: the exit status the interpreter's shutdown
# flush leaves behind, and a write that never returns. pytest's capture has
# neither a reader to lose nor a capacity to exhaust.

posix_pipes = pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")

# `klt erc <argv>` with a 10 ms heartbeat, whose gate loop waits until one of
# its heartbeat lines has been handled, so every run meets the stderr it is
# given without depending on how fast the machine is. A forked process writes
# those lines, so it says so through memory the two share.
_ERC_CHILD = """
    import mmap, sys, time
    import klayout_tools.erc as erc
    import klayout_tools.erc_progress as erc_progress
    from klayout_tools.cli import main
    from klayout_tools.extract_progress import StageTimer

    beaten = mmap.mmap(-1, 1)

    class Timer(StageTimer):
        def __init__(self, **kwargs):
            super().__init__(heartbeat_s=0.01, **kwargs)

        def _emit(self, message):
            super()._emit(message)
            if message.startswith("gate_loop still running"):
                beaten[0] = 1

    accumulate = erc._accumulated_levels

    def after_a_heartbeat(*args, **kwargs):
        deadline = time.monotonic() + 20
        while not beaten[0]:
            assert time.monotonic() < deadline
            time.sleep(0.005)
        return accumulate(*args, **kwargs)

    erc_progress.StageTimer = Timer
    erc._accumulated_levels = after_a_heartbeat
    sys.exit(main(["erc", *sys.argv[1:]]))
"""


@contextlib.contextmanager
def _abandoned_pipe() -> Iterator[int]:
    """The write end of a pipe whose reader has gone."""
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        yield write_end
    finally:
        os.close(write_end)


def _fill(write_end: int) -> int:
    """Fill a pipe, leaving it in blocking mode; returns the bytes it took."""
    filled = 0
    os.set_blocking(write_end, False)
    with contextlib.suppress(BlockingIOError):
        while True:
            filled += os.write(write_end, b"x" * 4096)
    os.set_blocking(write_end, True)
    return filled


@contextlib.contextmanager
def _full_pipe() -> Iterator[int]:
    """The write end of a pipe that is open, full and never read. Nothing the
    block writes may reach it, not even part of a line."""
    read_end, write_end = os.pipe()
    try:
        try:
            filled = _fill(write_end)
            yield write_end
        finally:
            os.close(write_end)
        with open(read_end, "rb", closefd=False) as reader:
            assert reader.read() == b"x" * filled
    finally:
        os.close(read_end)


@posix_pipes
@pytest.mark.parametrize("unread", [_abandoned_pipe, _full_pipe])
@pytest.mark.parametrize("flags", [[], ["--progress"]], ids=["default", "progress"])
def test_an_unread_stderr_keeps_the_report_and_the_exit_code(tmp_path, flags, unread):
    gds, spec = _write_inputs(tmp_path, tie=True)
    cmd = [sys.executable, "-c", textwrap.dedent(_ERC_CHILD)]
    cmd += [gds, spec, *flags, "--format", "json"]

    read = subprocess.run(cmd, capture_output=True, cwd=tmp_path, timeout=60)
    with unread() as stderr:
        ignored = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=stderr, cwd=tmp_path, timeout=60
        )

    assert ignored.returncode == read.returncode == 3
    assert ignored.stdout == read.stdout
    assert json.loads(read.stdout)["gate_count"] == 2
    # The lines the other run could not deliver.
    assert re.search(rb"^klt erc: gate_loop still running", read.stderr, flags=re.M)
    assert (b"gate_loop started" in read.stderr) == bool(flags)


@posix_pipes
def test_lines_resume_once_a_full_stderr_is_read_again():
    read_end, write_end = os.pipe()
    with open(read_end, "rb") as reader, open(write_end, "w") as stream:
        timer = StageTimer(progress=True, stream=stream, label="klt erc")
        filled = _fill(write_end)

        assert not accepts_line(stream)
        timer._emit("dropped")
        assert reader.read(filled) == b"x" * filled

        assert accepts_line(stream)
        timer._emit("delivered")
        assert reader.readline() == b"klt erc: delivered\n"


class _Unwritable(io.StringIO):
    """A stream without a descriptor whose every write fails with ``error``."""

    def __init__(self, error: OSError) -> None:
        super().__init__()
        self._error = error

    def write(self, text: str) -> int:
        raise self._error


@pytest.mark.parametrize("error", [errno.EPIPE, errno.ENOSPC])
def test_a_line_a_broken_stream_refuses_is_dropped(error):
    stream = _Unwritable(OSError(error, os.strerror(error)))

    assert accepts_line(stream)
    print_best_effort("klt erc: run started", stream)


def test_a_line_to_a_closed_stream_object_is_dropped(tmp_path, monkeypatch):
    stream = (tmp_path / "stderr.log").open("w")
    stream.close()

    assert accepts_line(stream)
    monkeypatch.setattr(sys, "stderr", stream)
    print_best_effort("klt erc: run started")
