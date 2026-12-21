"""The kept stderr is the command's exact bytes, and forwarding it can never
change klt's exit code (issue #10124)."""

# ruff: noqa: F401, F811

from __future__ import annotations

import codecs
import gzip
import io
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, redirect_stderr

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


class _StderrProxy:
    """A file-like redirect that exposes no encoding metadata."""

    def __init__(self, wrapped):
        self.wrapped = wrapped

    def fileno(self):
        return self.wrapped.fileno()

    def write(self, text):
        return self.wrapped.write(text)

    def flush(self):
        self.wrapped.flush()


@pytest.mark.parametrize("paused_pipe", [False, True])
def test_measure_command_with_stderr_proxy_keeps_the_complete_log(
    tmp_path, paused_pipe
):
    payload = b"x\n" * 524_288
    netlist = tmp_path / "dut.spice"
    netlist.touch()
    body = "import os\nos.write(2, b'x\\n' * 524288)\n" + _MEASURE_HARNESS
    with ExitStack() as stack:
        if paused_pipe:
            read_end, write_end = os.pipe()
            stack.callback(os.close, read_end)
            capture = stack.enter_context(os.fdopen(write_end, "w", encoding="utf-8"))
        else:
            capture = stack.enter_context(
                (tmp_path / "capture.txt").open("w", encoding="utf-8")
            )
        stack.enter_context(redirect_stderr(_StderrProxy(capture)))
        report, exit_status = run_measure_command(
            [sys.executable, "-c", body],
            side="schematic",
            netlist_path=str(netlist),
            artifacts_dir=str(tmp_path / "measure"),
            timeout_s=20,
        )

    assert exit_status == 0
    assert report["measurement_names"]
    assert (tmp_path / "measure" / STDERR_LOG_NAME).read_bytes() == payload


def test_measure_command_respects_wrapped_file_capture(tmp_path):
    path = tmp_path / "capture.gz"
    netlist = tmp_path / "dut.spice"
    netlist.touch()
    body = "import os\nos.write(2, b'running\\n')\n" + _MEASURE_HARNESS
    with gzip.open(path, "wt", encoding="utf-8") as capture, redirect_stderr(capture):
        _, exit_status = run_measure_command(
            [sys.executable, "-c", body],
            side="schematic",
            netlist_path=str(netlist),
            artifacts_dir=str(tmp_path / "measure"),
            timeout_s=20,
        )

    assert exit_status == 0
    assert gzip.decompress(path.read_bytes()) == b"[schematic] running\n"
    assert (tmp_path / "measure" / STDERR_LOG_NAME).read_bytes() == b"running\n"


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


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
@pytest.mark.parametrize("scenario", ["success", "timeout", "timeout_mid_line"])
def test_cli_paused_stderr_reader(tmp_path, resistor_layout, scenario, encoding):
    # Outgrow the pipe before producing the measurement. Keep stdout in a file
    # so only the progress consumer is stalled.
    times_out = scenario.startswith("timeout")
    if scenario == "timeout_mid_line":
        block, count, end = "€".encode(), 350_000, b"\n"
    else:
        block, count, end = b"x" * 254 + b"\xff\r", 4096, b""
    payload = block * count + end
    harness = _write_harness(
        tmp_path,
        "import os, sys, time\nfrom pathlib import Path\n"
        "art = Path(os.environ['KLT_PEX_ARTIFACTS_DIR'])\n"
        "(art / 'pid').write_text(str(os.getpid()))\n"
        f"sys.stderr.buffer.write({block!r} * {count} + {end!r})\n"
        "sys.stderr.flush()\n"
        "sys.stdout.reconfigure(encoding='utf-8')\n"
        + ("time.sleep(120)\n" if times_out else "")
        + _MEASURE_HARNESS,
    )
    art = tmp_path / "art"
    envelope = tmp_path / "envelope.json"
    stdout = tmp_path / "stdout.json"
    argv = [
        *(sys.executable, "-m", "klayout_tools.cli", "pex", resistor_layout),
        *("--deck", "sky130", "-o", str(tmp_path / "res.spice"), "--outdir", str(art)),
        *("--measure-command", shlex.join(harness), "--measure-timeout-s", "2"),
        *("--reference-netlist", str(_write_schematic_dut(tmp_path / "dut.spice"))),
        *("--format", "json", "--envelope-out", str(envelope)),
    ]
    with (
        stdout.open("wb") as output,
        subprocess.Popen(
            argv,
            stdout=output,
            stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONIOENCODING": encoding},
        ) as proc,
    ):
        try:
            if times_out:
                # klt writes this file after timeout cleanup, just before
                # delivering the same envelope to its still-paused stderr.
                deadline = time.monotonic() + 20
                while not envelope.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                assert envelope.exists(), "timeout cleanup stalled on forwarding"
                pid = int((art / "measure" / "schematic" / "pid").read_text())
                if os.name == "posix":
                    with pytest.raises(ProcessLookupError):
                        os.kill(pid, 0)
            else:
                assert proc.wait(timeout=20) == 0
            _, stderr = proc.communicate(timeout=20)
        finally:
            proc.kill()

    progress = stderr.decode(encoding)
    assert progress.startswith("[schematic] ")
    if encoding == "utf-8-sig":
        assert stderr.count(codecs.BOM_UTF8) == 1
    if times_out:
        assert proc.returncode == 1
        assert stdout.read_bytes() == b""
        assert progress.count("\n{") == 1
        error = error_envelope(progress)
        assert error == json.loads(envelope.read_bytes())
        assert "did not finish within 2s" in error["error"]["message"]
    else:
        assert json.loads(stdout.read_bytes())["status"] == "pass"
    for side in ("schematic",) if times_out else ("schematic", "extracted"):
        assert (art / "measure" / side / STDERR_LOG_NAME).read_bytes() == payload


@pytest.mark.parametrize(
    ("encoding", "bom", "bom_count"),
    [
        ("utf-8-sig", codecs.BOM_UTF8, 1),
        ("utf-16", codecs.BOM_UTF16, 0),
        ("utf-32", codecs.BOM_UTF32, 0),
    ],
)
@pytest.mark.parametrize("fail_side", ["schematic", "extracted"])
def test_cli_progress_and_error_share_encoding(
    tmp_path, resistor_layout, fail_side, encoding, bom, bom_count
):
    body = (
        "import os, sys\n"
        "os.write(2, b'progress\\n')\n"
        f"if os.environ['KLT_PEX_SIDE'] == {fail_side!r}:\n"
        "    sys.exit(4)\n"
        "sys.stdout.reconfigure(encoding='utf-8')\n" + _MEASURE_HARNESS
    )
    command = shlex.join(_write_harness(tmp_path, body))
    proc = subprocess.run(
        [
            *(sys.executable, "-m", "klayout_tools.cli", "pex", resistor_layout),
            *("--deck", "sky130", "-o", str(tmp_path / "res.spice")),
            *("--outdir", str(tmp_path / "art"), "--measure-command", command),
            *("--reference-netlist", str(_write_schematic_dut(tmp_path / "dut.spice"))),
            *("--format", "json"),
        ],
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": encoding},
        timeout=60,
    )

    assert proc.returncode == 1
    assert proc.stdout == b""
    stderr = proc.stderr.decode(encoding)
    assert stderr.startswith("[schematic] progress\n")
    if fail_side == "extracted":
        assert "[extracted] progress\n" in stderr
    assert "exited 4" in error_envelope(stderr)["error"]["message"]
    assert proc.stderr.count(bom) == bom_count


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


def test_responsive_pipe_receives_a_long_line_live(monkeypatch):
    read_end, write_end = os.pipe()
    with open(read_end, "rb") as reader, open(write_end, "w", encoding="utf-8") as sink:
        forward = _forwarder(monkeypatch, sink)
        progress = "€" * 32_768
        received = []
        consumer = threading.Thread(target=lambda: received.append(reader.readline()))
        consumer.start()
        try:
            forward.feed(progress.encode() + b"\r")
            consumer.join(timeout=10)
            assert received == [f"[extracted] {progress}{os.linesep}".encode()]
        finally:
            forward.stop()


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
    forward.feed(b"first\n")
    forward.feed(b"second\n")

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
        forward.stop()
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
        pex_measure_stderr.StderrForwarder("schematic"),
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
