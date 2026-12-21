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
import time

import pytest

from klayout_tools import pex_measure_command, pex_measure_stderr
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


# A descendant that holds stderr open after the harness itself has exited.
# Its final write is gated by the test, so it necessarily arrives after the
# timeout and the CLI's error envelope.
_DESCENDANT = """\
import os, time
from pathlib import Path
release = Path(os.environ["KLT_PEX_ARTIFACTS_DIR"]) / "release"
deadline = time.monotonic() + 60
while not release.exists() and time.monotonic() < deadline:
    os.write(2, b"burst " + b"x" * 190 + b"\\n")
os.write(2, b"after timeout\\n")
"""


@pytest.mark.parametrize("interrupt", [False, True], ids=["timeout", "interrupt"])
def test_cli_stops_forwarding_even_if_reader_outlives_command(
    tmp_path, resistor_layout, capsys, monkeypatch, interrupt
):
    harness = _write_harness(
        tmp_path,
        "import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {_DESCENDANT!r}], "
        "stdout=subprocess.DEVNULL)\n",
    )
    art = tmp_path / "art"
    measure = art / "measure" / "schematic"
    log = measure / STDERR_LOG_NAME
    release = measure / "release"
    real_wait = subprocess.Popen.wait
    real_tee = pex_measure_command.tee_stderr
    done = threading.Event()

    def wait(proc, *args, **kwargs):
        if proc.args[:2] != harness or "timeout" not in kwargs:
            return real_wait(proc, *args, **kwargs)
        # Let the harness exit and wait until its descendant is writing. The
        # short deadline can then expire in the reader join, not during startup.
        result = real_wait(proc, timeout=60)
        for _ in range(1200):
            if log.exists() and log.stat().st_size:
                break
            time.sleep(0.05)
        assert log.exists() and log.stat().st_size
        if interrupt:
            raise KeyboardInterrupt
        return result

    def tee(*args):
        try:
            real_tee(*args)
        finally:
            done.set()

    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    monkeypatch.setattr(pex_measure_command, "tee_stderr", tee)
    argv = [
        *("pex", resistor_layout, "--deck", "sky130"),
        *("-o", str(tmp_path / "res.spice"), "--outdir", str(art)),
        *("--measure-command", shlex.join(harness), "--format", "json"),
        *("--measure-timeout-s", "0.1"),
        *("--reference-netlist", str(_write_schematic_dut(tmp_path / "d.spice"))),
    ]
    try:
        if interrupt:
            with pytest.raises(KeyboardInterrupt):
                main(argv)
        else:
            assert main(argv) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "[schematic] burst " in captured.err
        if not interrupt:
            assert (
                "did not finish within"
                in error_envelope(captured.err)["error"]["message"]
            )
        assert not done.is_set(), "the descendant should still hold stderr open"
    finally:
        release.touch()
        assert done.wait(60), "the descendant did not close stderr"

    assert log.read_bytes().endswith(b"after timeout\n")
    assert capsys.readouterr().err == ""


def test_cli_chatty_command_timeout_exits_one_with_a_trailing_envelope(
    tmp_path, resistor_layout
):
    harness = _write_harness(
        tmp_path,
        'import os\nwhile True:\n    os.write(2, b"burst " + b"x" * 190 + b"\\n")\n',
    )
    proc = subprocess.run(
        [
            *(sys.executable, "-m", "klayout_tools.cli", "pex", resistor_layout),
            *("--deck", "sky130", "-o", str(tmp_path / "res.spice")),
            *(
                "--outdir",
                str(tmp_path / "art"),
                "--measure-command",
                shlex.join(harness),
            ),
            *("--reference-netlist", str(_write_schematic_dut(tmp_path / "d.spice"))),
            *("--measure-timeout-s", "2", "--format", "json"),
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 1, proc.stderr[-4000:]
    assert proc.stdout == ""
    assert "[schematic] burst " in proc.stderr
    assert "did not finish within 2s" in error_envelope(proc.stderr)["error"]["message"]


def _forwarder(monkeypatch, sink) -> pex_measure_stderr.StderrForwarder:
    monkeypatch.setattr(sys, "stderr", sink)
    return pex_measure_stderr.StderrForwarder("extracted")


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
    record = pex_measure_stderr.StderrRecord(
        str(tmp_path / "missing" / STDERR_LOG_NAME)
    )
    pex_measure_stderr.tee_stderr(
        io.BufferedReader(io.BytesIO(b"still forwarded\n")),
        pex_measure_stderr.StderrForwarder("schematic"),
        record,
    )

    assert record.retained == b"still forwarded\n"
    assert record.last_lines(10) == ["still forwarded"]
    lines = sink.getvalue().splitlines()
    assert lines[0].startswith("[schematic] klt pex: could not save")
    assert lines[1:] == ["[schematic] still forwarded"]


def test_a_failed_log_write_is_dropped(tmp_path):
    log = open(tmp_path / STDERR_LOG_NAME, "wb")
    log.close()

    assert pex_measure_stderr._write_log(log, b"x") is None
    assert pex_measure_stderr._write_log(None, b"x") is None


def _record(tmp_path, monkeypatch, **kwargs) -> pex_measure_stderr.StderrRecord:
    """A record whose forwarded lines go to a string sink, its log open."""
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stderr", sink)
    record = pex_measure_stderr.StderrRecord(str(tmp_path / STDERR_LOG_NAME), **kwargs)
    record.open(pex_measure_stderr.StderrForwarder("schematic"))
    return record


def test_record_keeps_only_the_end_in_memory_and_the_whole_log(tmp_path, monkeypatch):
    """Far more stderr than the in-memory bound: what stays in memory is
    bounded by it, and the log holds every byte (issue #10150)."""
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    limit = 4096
    lines = [f"line {i:04d} " + "z" * 200 for i in range(1000)]
    payload = "".join(line + "\n" for line in lines).encode()
    record = pex_measure_stderr.StderrRecord(
        str(tmp_path / STDERR_LOG_NAME), limit=limit
    )
    pex_measure_stderr.tee_stderr(
        io.BufferedReader(io.BytesIO(payload)),
        pex_measure_stderr.StderrForwarder("schematic"),
        record,
    )

    assert len(payload) > 50 * limit
    assert 0 < len(record.retained) <= limit
    assert payload.endswith(record.retained)
    assert (tmp_path / STDERR_LOG_NAME).read_bytes() == payload
    assert record.last_lines(10) == lines[-10:]


#: Twelve lines that together overflow a small bound, so the last ten cannot
#: all have come from memory.
_TWELVE_LINES = [f"line {i:02d} " + "y" * 500 for i in range(12)]


def test_record_reads_a_tail_too_long_for_its_bound_back_from_the_log(
    tmp_path, monkeypatch
):
    record = _record(tmp_path, monkeypatch, limit=1024)
    for line in _TWELVE_LINES:
        record.write((line + "\n").encode())
    record.close()

    assert len(b"".join((line + "\n").encode() for line in _TWELVE_LINES)) > 4 * 1024
    assert len(record.retained) <= 1024
    assert record.last_lines(10) == _TWELVE_LINES[-10:]


def test_record_falls_back_to_what_it_retained_once_the_log_fails(
    tmp_path, monkeypatch
):
    """With no complete log to read, the tail is what was retained, without
    the line the bound cut through."""
    monkeypatch.setattr(pex_measure_stderr, "_write_log", lambda log, chunk: None)
    record = _record(tmp_path, monkeypatch, limit=20)
    for line in (b"first line\n", b"second line\n", b"last line\n"):
        record.write(line)
    record.close()

    assert record.retained == b"cond line\nlast line\n"
    assert record.last_lines(10) == ["last line"]


@pytest.mark.parametrize(
    ("separator", "kept"),
    [
        (b"\n", 0),
        (b"\r\n", 0),
        (b"\r", 0),
        (b"\x0b", 0),
        (b"\xc2\x85", 0),
        (b"\xe2\x80\xa8", 0),
        (b"\r\n", 1),
        (b"\xc2\x85", 1),
        (b"\xe2\x80\xa8", 1),
        (b"\xe2\x80\xa8", 2),
    ],
)
@pytest.mark.parametrize("chunk_size", [1, 100])
def test_record_fallback_keeps_a_complete_line_at_the_bound(
    tmp_path, monkeypatch, separator, kept, chunk_size
):
    monkeypatch.setattr(pex_measure_stderr, "_write_log", lambda log, chunk: None)
    suffix = b"".join(f"{i}\n".encode() for i in range(10))
    retained = separator[len(separator) - kept :] + suffix
    record = _record(tmp_path, monkeypatch, limit=len(retained))
    payload = b"old" + separator + suffix
    for start in range(0, len(payload), chunk_size):
        record.write(payload[start : start + chunk_size])
    record.close()

    assert record.retained == retained
    assert record.last_lines(10) == [str(i) for i in range(10)]


def test_record_log_readback_discards_a_cut_utf8_line(tmp_path, monkeypatch):
    record = _record(tmp_path, monkeypatch, limit=len(b"\x82\xac\nsecond\n"))
    record.write("first €\nsecond\n".encode())
    record.close()

    assert record.last_lines(2) == ["first €", "second"]
