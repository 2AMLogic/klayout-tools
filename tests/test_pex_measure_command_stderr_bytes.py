"""The kept stderr is the command's exact bytes, and forwarding it can never
change klt's exit code (issue #10124)."""

# ruff: noqa: F401, F811

from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import sys
import threading

import pytest

from klayout_tools import pex_measure_stderr
from klayout_tools.cli import main
from klayout_tools.pex_measure_command import STDERR_LOG_NAME, run_measure_command
from test_pex import (
    _MEASURE_HARNESS,
    _write_harness,
    _write_schematic_dut,
    resistor_layout,
)

#: What the byte-exact harness writes to fd 2, one ``os.write`` per item: bytes
#: that are not UTF-8, ``\r`` progress, ``\r\n`` (once split across writes), a
#: UTF-8 sequence split across writes, and a final line with no terminator.
_WRITES = (
    b"utf8 ok \xc3\xa9\n",
    b"bad bytes \xff\xfe\x80 here\n",
    b"\rsim progress   0%",
    b"\rsim progress  50%",
    b"\rsim progress 100%\r",
    b"\ncrlf line\r\n",
    b"split utf8 \xe2\x82",
    b"\xac end\n",
    b"lone cr\r",
    b"no newline at all",
)

_BYTES_HARNESS = f"""\
import json, os
for chunk in {_WRITES!r}:
    os.write(2, chunk)
print(json.dumps({{"corners": [{{"corner_id": "tt",
    "measurements": [{{"name": "a", "value": 1.0}}]}}]}}))
"""


def test_measure_command_log_is_the_exact_bytes_written(tmp_path, capsys):
    report, exit_status = run_measure_command(
        [sys.executable, "-c", _BYTES_HARNESS],
        side="extracted",
        netlist_path="dut.spice",
        artifacts_dir=str(tmp_path / "measure"),
        timeout_s=120,
    )

    assert exit_status == 0
    assert report["measurement_names"] == ["a"]
    assert (tmp_path / "measure" / STDERR_LOG_NAME).read_bytes() == b"".join(_WRITES)
    # The forwarded copy is a rendering: one prefixed line per \n, \r\n or \r,
    # with undecodable bytes replaced, so no line can start with "{".
    assert capsys.readouterr().err.splitlines() == [
        "[extracted] utf8 ok \u00e9",
        "[extracted] bad bytes \ufffd\ufffd\ufffd here",
        "[extracted] ",
        "[extracted] sim progress   0%",
        "[extracted] sim progress  50%",
        "[extracted] sim progress 100%",
        "[extracted] crlf line",
        "[extracted] split utf8 \u20ac end",
        "[extracted] lone cr",
        "[extracted] no newline at all",
    ]


#: The schematic side says it is ready, blocks on stdin until the test has
#: closed klt's stderr reader, then keeps writing stderr and succeeds.
_WAITS_FOR_A_CLOSED_READER = (
    "import os, sys\n"
    'if os.environ["KLT_PEX_SIDE"] == "schematic":\n'
    '    os.write(2, b"ready\\n")\n'
    "    sys.stdin.readline()\n"
    "    for i in range(200):\n"
    '        os.write(2, b"after close %d\\n" % i)\n' + _MEASURE_HARNESS
)


def _read_until(stream, marker: bytes, seen: bytearray) -> None:
    while marker not in seen:
        chunk = stream.read1(4096)
        if not chunk:
            return
        seen.extend(chunk)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
def test_closed_stderr_reader_keeps_exit_zero_and_the_full_log(
    tmp_path, resistor_layout
):
    command = shlex.join(_write_harness(tmp_path, _WAITS_FOR_A_CLOSED_READER))
    reference = _write_schematic_dut(tmp_path / "dut.spice")
    argv = [
        *(sys.executable, "-m", "klayout_tools.cli", "pex", resistor_layout),
        *("--deck", "sky130", "-o", str(tmp_path / "res.spice")),
        *("--outdir", str(tmp_path / "art"), "--measure-command", command),
        *("--reference-netlist", str(reference), "--format", "json"),
    ]
    stdout_path = tmp_path / "stdout.json"
    with stdout_path.open("wb") as stdout:
        proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.PIPE
        )
    try:
        seen = bytearray()
        reader = threading.Thread(
            target=_read_until,
            args=(proc.stderr, b"[schematic] ready\n", seen),
            daemon=True,
        )
        reader.start()
        reader.join(timeout=300)
        assert b"[schematic] ready\n" in seen, bytes(seen)
        proc.stderr.close()  # whoever read klt's stderr has gone away
        proc.stdin.write(b"go\n")
        proc.stdin.close()
        assert proc.wait(timeout=300) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=60)

    assert json.loads(stdout_path.read_text())["status"] == "pass"
    log = tmp_path / "art" / "measure" / "schematic" / STDERR_LOG_NAME
    assert log.read_bytes() == b"ready\n" + b"".join(
        b"after close %d\n" % i for i in range(200)
    )


#: Narrates, then fails, so its lines come ahead of klt's error envelope.
_FAILS_LOUDLY = (
    "import sys\n"
    'sys.stderr.write("{ not the envelope\\n")\n'
    'sys.stderr.write("\\r{ nor this\\n")\n'
    "sys.exit(4)\n"
)


def error_envelope(stderr: str) -> dict:
    """The documented way to find the envelope: the trailing JSON object that
    starts at column 0 (docs/json-contract.md, "Error shape")."""
    start = 0 if stderr.startswith("{") else stderr.rindex("\n{") + 1
    return json.loads(stderr[start:])


def test_cli_failed_measure_run_leaves_lines_then_one_trailing_envelope(
    tmp_path, resistor_layout, capsys
):
    command = shlex.join(_write_harness(tmp_path, _FAILS_LOUDLY))
    exit_code = main(
        [
            *("pex", resistor_layout, "--deck", "sky130"),
            *("-o", str(tmp_path / "res.spice"), "--outdir", str(tmp_path / "art")),
            *("--measure-command", command, "--format", "json"),
            *("--reference-netlist", str(_write_schematic_dut(tmp_path / "d.spice"))),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    forwarded, _, _ = captured.err.partition("\n{")
    assert forwarded.splitlines() == [
        "[schematic] { not the envelope",
        "[schematic] ",
        "[schematic] { nor this",
    ]
    assert "exited 4" in error_envelope(captured.err)["error"]["message"]


def _forwarder(monkeypatch, sink) -> pex_measure_stderr._Forwarder:
    monkeypatch.setattr(sys, "stderr", sink)
    return pex_measure_stderr._Forwarder("extracted")


def test_forwarder_pairs_a_crlf_split_across_reads(monkeypatch):
    sink = io.StringIO()
    forward = _forwarder(monkeypatch, sink)
    for chunk in (b"one\r", b"\ntwo\r", b"\n", b"\r", b"three"):
        forward.feed(chunk)
    forward.finish()

    assert sink.getvalue() == (
        "[extracted] one\n[extracted] two\n[extracted] \n[extracted] three\n"
    )


class _Failing(io.StringIO):
    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self.error = error
        self.writes = 0

    def write(self, text: str) -> int:
        self.writes += 1
        raise self.error


@pytest.mark.parametrize("error", [OSError("EIO"), ValueError("closed")])
def test_forwarder_stops_after_a_failed_write(monkeypatch, error):
    sink = _Failing(error)
    forward = _forwarder(monkeypatch, sink)
    forward.feed(b"first\nsecond\n")

    assert sink.writes == 1


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
def test_broken_pipe_points_the_sink_at_the_null_device(monkeypatch):
    read_end, write_end = os.pipe()
    sink = open(write_end, "w", encoding="utf-8")
    try:
        os.close(read_end)
        forward = _forwarder(monkeypatch, sink)
        forward.feed(b"nobody is reading\n")
        forward.feed(b"so this is dropped\n")
        sink.write("buffered after the failure")
        sink.flush()  # would raise BrokenPipeError without the redirect
    finally:
        sink.close()


def test_silence_ignores_a_stream_without_a_descriptor():
    pex_measure_stderr._silence(io.StringIO())


def test_unwritable_log_is_reported_and_draining_continues(tmp_path, monkeypatch):
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stderr", sink)
    chunks: list[bytes] = []
    missing = tmp_path / "missing" / STDERR_LOG_NAME
    pex_measure_stderr.tee_stderr(
        io.BufferedReader(io.BytesIO(b"still forwarded\n")),
        "schematic",
        str(missing),
        chunks,
    )

    assert chunks == [b"still forwarded\n"]
    lines = sink.getvalue().splitlines()
    assert lines[0].startswith("[schematic] klt pex: could not save")
    assert lines[1:] == ["[schematic] still forwarded"]


def test_a_failed_log_write_is_dropped(tmp_path):
    log = open(tmp_path / STDERR_LOG_NAME, "wb")
    log.close()

    assert pex_measure_stderr._write_log(log, b"x") is None
    assert pex_measure_stderr._write_log(None, b"x") is None
