"""A `--measure-command` harness's stderr is passed through and kept (issue #10124)."""

# ruff: noqa: F401, F811

from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import sys
import threading
import time

import pytest

from klayout_tools import pex_measure_stderr
from klayout_tools.cli import main
from klayout_tools.pex_errors import PexError
from klayout_tools.pex_measure_command import STDERR_LOG_NAME, run_measure_command
from test_pex import (
    _MEASURE_HARNESS,
    _write_harness,
    _write_schematic_dut,
    resistor_layout,
)

_SIDES = ("schematic", "extracted", "device-only")

#: The one valid measurement document every harness here prints.
_DOCUMENT = """\
doc = {"corners": [{"corner_id": "tt",
                    "measurements": [{"name": "a", "value": 1.0}]}]}
"""
_PRINT = "print(json.dumps(doc))\n"
_PIDS = """\
with open(os.path.join(os.environ["KLT_PEX_ARTIFACTS_DIR"], "pid"), "w") as handle:
    handle.write(str(os.getpid()))
"""


def _command(body: str) -> list[str]:
    """``body`` as a measure command, run by this interpreter."""
    return [sys.executable, "-c", body]


def _measure(tmp_path, body: str, *, side: str = "extracted", timeout_s: float = 60.0):
    """Run ``body`` for ``side``; its artifacts directory is ``<tmp>/measure``."""
    return run_measure_command(
        _command(body),
        side=side,
        netlist_path="dut.spice",
        artifacts_dir=str(tmp_path / "measure"),
        timeout_s=timeout_s,
    )


def _log(tmp_path) -> str:
    return (tmp_path / "measure" / STDERR_LOG_NAME).read_text(encoding="utf-8")


def _log_bytes(tmp_path) -> bytes:
    try:
        return (tmp_path / "measure" / STDERR_LOG_NAME).read_bytes()
    except FileNotFoundError:
        return b""


#: Writes a report of its netlist edits and a progress line per request, then
#: the measurement document.
_PROGRESSES = (
    "import json, os, sys\n"
    + _DOCUMENT
    + 'side = os.environ["KLT_PEX_SIDE"]\n'
    + 'sys.stderr.write("editing %s netlist: C1 dropped\\n" % side)\n'
    + 'sys.stderr.write("request 1\\n")\n'
    + 'sys.stderr.write("request 2\\n")\n'
    + _PRINT
)


@pytest.mark.parametrize("side", _SIDES)
def test_measure_command_stderr_is_forwarded_and_kept_on_success(
    tmp_path, capsys, side
):
    report, exit_status = _measure(tmp_path, _PROGRESSES, side=side)

    assert exit_status == 0
    assert report["measurement_names"] == ["a"]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"[{side}] editing {side} netlist: C1 dropped\n"
        f"[{side}] request 1\n"
        f"[{side}] request 2\n"
    )
    assert _log(tmp_path) == (
        f"editing {side} netlist: C1 dropped\nrequest 1\nrequest 2\n"
    )


def test_measure_command_stderr_is_forwarded_while_the_command_runs(tmp_path, capsys):
    """The long-run case: the line is on klt's stderr while the command is
    still waiting on its grid, not only once it exits."""
    go, exited = tmp_path / "go", tmp_path / "exited"
    body = (
        "import json, os, sys, time\n"
        + _DOCUMENT
        + 'sys.stderr.write("request 1 running\\n")\n'
        "sys.stderr.flush()\n"
        "for _ in range(400):\n"
        f"    if os.path.exists({str(go)!r}):\n"
        "        break\n"
        "    time.sleep(0.05)\n"
        "else:\n"
        "    sys.exit(3)\n"
        f"open({str(exited)!r}, 'w').close()\n" + _PRINT
    )
    results = []

    def measure():
        try:
            results.append(_measure(tmp_path, body, side="schematic"))
        except Exception as exc:
            results.append(exc)

    worker = threading.Thread(target=measure, daemon=True)
    worker.start()
    seen = ""
    try:
        for _ in range(400):
            seen += capsys.readouterr().err
            if "[schematic] request 1 running" in seen:
                break
            time.sleep(0.05)
        assert "[schematic] request 1 running" in seen, seen
        assert not exited.exists(), "the line only arrived once the command exited"
    finally:
        go.touch()
    worker.join(timeout=30)

    assert not worker.is_alive()
    assert len(results) == 1 and not isinstance(results[0], BaseException), results
    assert results[0][1] == 0
    assert _log(tmp_path) == "request 1 running\n"


#: Reports an edit, then dies.
_FAILS = (
    "import os, sys\n"
    + 'sys.stderr.write("editing %s netlist\\n" % os.environ["KLT_PEX_SIDE"])\n'
    + 'sys.stderr.write("ngspice refused the deck\\n")\n'
    + "sys.exit(2)\n"
)


def test_measure_command_failure_keeps_the_stderr_tail_and_the_log(tmp_path, capsys):
    with pytest.raises(PexError) as caught:
        _measure(tmp_path, _FAILS)

    message = str(caught.value)
    assert "exited 2" in message
    assert (
        "stderr tail:\nediting extracted netlist\nngspice refused the deck" in message
    )
    assert _log(tmp_path) == "editing extracted netlist\nngspice refused the deck\n"
    assert capsys.readouterr().err == (
        "[extracted] editing extracted netlist\n[extracted] ngspice refused the deck\n"
    )


#: Narrates, then prints something that is not a measurement document.
_NOT_JSON = (
    "import sys\n"
    + 'sys.stderr.write("halfway through the grid\\n")\n'
    + 'print("not a measurement document")\n'
)


def test_measure_command_invalid_stdout_still_reports_the_stderr_tail(tmp_path, capsys):
    with pytest.raises(PexError, match="stdout is not valid JSON") as caught:
        _measure(tmp_path, _NOT_JSON)

    assert "stderr tail:\nhalfway through the grid" in str(caught.value)
    assert _log(tmp_path) == "halfway through the grid\n"
    assert "[extracted] halfway through the grid" in capsys.readouterr().err


#: Twelve 8 KB lines: the last ten together overflow what klt keeps of a
#: command's stderr in memory, so only the log has them whole (issue #10150).
_TWELVE_LONG_LINES = [f"line-{i:02d} " + "y" * 8000 for i in range(12)]

_LONG_LINES = (
    "import os, sys\n"
    f"for line in {_TWELVE_LONG_LINES!r}:\n"
    "    os.write(2, (line + chr(10)).encode())\n"
    "%s\n"
)


@pytest.mark.parametrize(
    "ending, match",
    [
        ("sys.exit(3)", "exited 3"),
        ("print('not a measurement document')", "stdout is not valid JSON"),
    ],
    ids=["nonzero-exit", "invalid-json"],
)
def test_measure_command_error_tail_is_whole_however_long_the_lines(
    tmp_path, ending, match
):
    with pytest.raises(PexError, match=match) as caught:
        _measure(tmp_path, _LONG_LINES % ending)

    message = str(caught.value)
    _, marker, tail = message.partition(" -- stderr tail:\n")
    assert marker, message[:200]
    assert tail == "\n".join(_TWELVE_LONG_LINES[2:])
    assert _log(tmp_path) == "".join(line + "\n" for line in _TWELVE_LONG_LINES)


#: Records its pid, says something, then never returns.
_HANGS = (
    "import os, sys, time\n"
    + _PIDS
    + 'sys.stderr.write("request 3 submitted\\n")\n'
    + "sys.stderr.flush()\n"
    + "time.sleep(60)\n"
)


@pytest.mark.skipif(
    sys.platform == "win32", reason="signal-0 liveness probe is POSIX only"
)
def test_measure_command_timeout_kills_the_command_and_keeps_what_it_said(
    tmp_path, capsys, monkeypatch
):
    """The cap expires only once the command is ready (its pid recorded and
    its line kept), so the test does not race a wall-clock cap."""
    real_wait = subprocess.Popen.wait
    measure = tmp_path / "measure"
    expired = []

    def wait(self, *args, **kwargs):
        if expired or "timeout" not in kwargs:
            return real_wait(self, *args, **kwargs)
        expired.append(True)
        for _ in range(400):
            if (measure / "pid").exists() and _log_bytes(tmp_path):
                break
            time.sleep(0.05)
        raise subprocess.TimeoutExpired(self.args, kwargs["timeout"])

    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    with pytest.raises(PexError, match="did not finish within 600s"):
        _measure(tmp_path, _HANGS, timeout_s=600)

    pid = int((measure / "pid").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert _log(tmp_path) == "request 3 submitted\n"
    assert "[extracted] request 3 submitted" in capsys.readouterr().err


@pytest.mark.skipif(
    sys.platform == "win32", reason="signal-0 liveness probe is POSIX only"
)
def test_measure_command_interrupt_kills_the_command(tmp_path, monkeypatch):
    """As with `subprocess.run`: Ctrl-C while waiting kills the harness rather
    than leaving it running behind the interrupted run."""
    real_wait = subprocess.Popen.wait
    pidfile = tmp_path / "measure" / "pid"
    interrupted = []

    def wait(self, *args, **kwargs):
        if not interrupted:
            interrupted.append(True)
            for _ in range(400):
                if pidfile.exists():
                    break
                time.sleep(0.05)
            raise KeyboardInterrupt
        return real_wait(self, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    with pytest.raises(KeyboardInterrupt):
        _measure(tmp_path, _HANGS)

    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


#: Ends its stderr without a newline.
_NO_NEWLINE = (
    "import json, sys\n"
    + _DOCUMENT
    + 'sys.stderr.write("all done, no newline")\n'
    + _PRINT
)


def test_measure_command_stderr_without_a_final_newline(tmp_path, capsys):
    report, exit_status = _measure(tmp_path, _NO_NEWLINE)

    assert exit_status == 0
    assert report["measurement_names"] == ["a"]
    assert capsys.readouterr().err == "[extracted] all done, no newline\n"
    assert _log(tmp_path) == "all done, no newline"


#: Feeds both pipes well past the pipe buffer: a piece of a large stdout
#: document and a long stderr line at a time.
_CHATTY_CHUNK = 4096
_CHATTY = (
    "import json, sys\n"
    'doc = {"padding": "x" * 200000, "corners": '
    '[{"corner_id": "tt", "measurements": [{"name": "a", "value": 1.0}]}]}\n'
    "doc = json.dumps(doc)\n"
    f"for start in range(0, len(doc), {_CHATTY_CHUNK}):\n"
    f"    sys.stdout.write(doc[start:start + {_CHATTY_CHUNK}])\n"
    "    sys.stdout.flush()\n"
    '    sys.stderr.write("progress %d %s\\n" % (start, "y" * 2000))\n'
    "    sys.stderr.flush()\n"
)


def test_measure_command_chatty_stderr_and_large_stdout_do_not_deadlock(
    tmp_path, capsys
):
    report, exit_status = _measure(tmp_path, _CHATTY)

    document_length = len(
        json.dumps(
            {
                "padding": "x" * 200000,
                "corners": [
                    {"corner_id": "tt", "measurements": [{"name": "a", "value": 1.0}]}
                ],
            }
        )
    )
    starts = [str(start) for start in range(0, document_length, _CHATTY_CHUNK)]
    assert len(starts) > 16, "the document must overflow the pipe buffer"
    assert exit_status == 0
    assert report["measurement_names"] == ["a"]
    assert [line.split()[1] for line in _log(tmp_path).splitlines()] == starts
    forwarded = capsys.readouterr().err.splitlines()
    assert [line.split()[2] for line in forwarded] == starts
    assert all(line.startswith("[extracted] progress ") for line in forwarded)


def test_cli_pex_measure_command_passes_stderr_through_and_saves_it_per_side(
    tmp_path, resistor_layout, capsys
):
    command = " ".join(
        shlex.quote(part)
        for part in _write_harness(
            tmp_path,
            "import sys\nsys.stderr.write('edit: C1 dropped\\n')\n" + _MEASURE_HARNESS,
        )
    )
    reference = _write_schematic_dut(tmp_path / "dut.spice")

    exit_code = main(
        [
            "pex",
            resistor_layout,
            "--deck",
            "sky130",
            "-o",
            str(tmp_path / "res.spice"),
            "--outdir",
            str(tmp_path / "art"),
            "--measure-command",
            command,
            "--reference-netlist",
            str(reference),
            "--format",
            "json",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert json.loads(captured.out)["status"] == "pass"
    assert captured.err.count("[schematic] edit: C1 dropped\n") == 1
    assert captured.err.count("[extracted] edit: C1 dropped\n") == 1
    for side in ("schematic", "extracted"):
        log = tmp_path / "art" / "measure" / side / STDERR_LOG_NAME
        assert log.read_text(encoding="utf-8") == "edit: C1 dropped\n"


#: Runs the argv it is given, then prints the peak resident set size, in bytes,
#: of the children it waited for: klt, and through klt the harness.
_RSS_OF_CHILDREN = """\
import resource, subprocess, sys
code = subprocess.run(
    sys.argv[1:], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
).returncode
peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
print(peak if sys.platform == "darwin" else peak * 1024)
sys.exit(code)
"""


def _pex_under_harness(
    tmp_path, resistor_layout, name: str, lines: int, *, terminated: bool
) -> list[str]:
    """Run a measurement that writes a fixed number of 1 KiB stderr chunks."""
    ending = b"\n" if terminated else b"x"
    script = tmp_path / f"{name}.py"
    script.write_text(
        "import json, sys\n"
        f"line = b'x' * 1023 + {ending!r}\n"
        f"for _ in range({lines}):\n"
        "    sys.stderr.buffer.write(line)\n" + _DOCUMENT + _PRINT
    )
    return [
        *(sys.executable, "-m", "klayout_tools.cli", "pex", resistor_layout),
        *("--deck", "sky130", "-o", str(tmp_path / f"{name}.spice")),
        *(
            "--outdir",
            str(tmp_path / name),
            "--measure-command",
            shlex.join([sys.executable, str(script)]),
        ),
        *("--reference-netlist", str(_write_schematic_dut(tmp_path / "d.spice"))),
        *("--measure-timeout-s", "120", "--format", "json"),
    ]


def _peak_rss_bytes(argv: list[str]) -> int:
    proc = subprocess.run(
        [sys.executable, "-c", _RSS_OF_CHILDREN, *argv],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stderr[-4000:]
    return int(proc.stdout)


@pytest.mark.skipif(sys.platform == "win32", reason="resource.getrusage is POSIX")
@pytest.mark.parametrize(
    "terminated", [True, False], ids=["short-lines", "unfinished-line"]
)
def test_chatty_command_does_not_grow_klt_memory(tmp_path, resistor_layout, terminated):
    """Compare peak RSS at two known volumes, independent of CI throughput."""
    quiet = _pex_under_harness(
        tmp_path, resistor_layout, "quiet", lines=1, terminated=terminated
    )
    chatty = _pex_under_harness(
        tmp_path, resistor_layout, "chatty", lines=64 * 1024, terminated=terminated
    )
    quiet_rss = _peak_rss_bytes(quiet)
    chatty_rss = _peak_rss_bytes(chatty)

    quiet_log = tmp_path / "quiet" / "measure" / "schematic" / STDERR_LOG_NAME
    assert quiet_log.stat().st_size == 1024
    written = (
        (tmp_path / "chatty" / "measure" / "schematic" / STDERR_LOG_NAME).stat().st_size
    )
    assert written == 64 * 1024 * 1024
    assert chatty_rss - quiet_rss < written / 2, (quiet_rss, chatty_rss, written)


def test_forwarder_bounds_an_unfinished_line_without_losing_bytes(
    tmp_path, monkeypatch
):
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stderr", sink)
    forward = pex_measure_stderr.StderrForwarder("extracted")
    limit = pex_measure_stderr.TAIL_BYTES
    # Put the first byte of a UTF-8 character right at the forwarding bound.
    long_line = b"x" * (limit - 1) + "€".encode() + b"y" * (9 * limit - 2)
    payload = long_line + b"\r\nnext\n"

    class Stream(io.BytesIO):
        def read1(self, size):
            # Assert before the line terminator has even been handed to tee.
            if self.tell() == len(long_line):
                assert sink.getvalue().startswith("[extracted] ")
                assert len(forward._pending) <= limit
            return super().read(size)

    record = pex_measure_stderr.StderrRecord(str(tmp_path / STDERR_LOG_NAME))
    pex_measure_stderr.tee_stderr(Stream(payload), forward, record)

    lines = sink.getvalue().splitlines()
    prefix = "[extracted] "
    assert all(line.startswith(prefix) for line in lines)
    assert len(lines) == 11
    assert "".join(line[len(prefix) :] for line in lines[:-1]) == long_line.decode()
    assert lines[-1] == prefix + "next"
    assert (tmp_path / STDERR_LOG_NAME).read_bytes() == payload
    assert len(record.retained) <= limit
