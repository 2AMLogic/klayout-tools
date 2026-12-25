"""PEX progress and error envelopes with paused readers and alternate encodings."""

from __future__ import annotations

import codecs
import json
import os
import shlex
import subprocess
import sys
import time

import pytest

from klayout_tools import _warn, pex_progress_pipe
from klayout_tools.cli import main, pex_cmd
from klayout_tools.pex_errors import PexError
from klayout_tools.pex_measure_command import STDERR_LOG_NAME
from test_pex import _MEASURE_HARNESS, _write_harness, _write_schematic_dut
from test_pex import resistor_layout as resistor_layout
from test_pex_measure_command_stderr_bytes import (
    _exit_after_stderr_reader_leaves,
    error_envelope,
)

#: The schematic side says it is ready, blocks on stdin until the test has
#: closed klt's stderr reader, then fails without writing another line: klt's
#: own error envelope is the first write to meet the deserted pipe.
_WAITS_FOR_A_CLOSED_READER_AND_FAILS = (
    "import os, sys\n"
    'if os.environ["KLT_PEX_SIDE"] == "schematic":\n'
    '    os.write(2, b"ready\\n")\n'
    "    sys.stdin.readline()\n"
    "    sys.exit(4)\n" + _MEASURE_HARNESS
)

#: Stands in for a relay that a loaded machine is slow to start: it outlasts
#: klt's default grace period before running the real one.
_SLOW_RELAY = (
    "import runpy, time\n"
    f"time.sleep({2 * pex_progress_pipe._GRACE})\n"
    f"runpy.run_path({pex_progress_pipe.__file__!r}, run_name='__main__')\n"
)

#: ``python -m klayout_tools.cli`` with the relay script named by the first
#: argument, and a grace period long enough that only a stuck relay meets it.
_CLI_WITH_PATIENT_RELAY = (
    "import sys\n"
    "from klayout_tools import pex_progress_pipe\n"
    "from klayout_tools.cli import main\n"
    "pex_progress_pipe.__file__ = sys.argv.pop(1)\n"
    "pex_progress_pipe._GRACE = 20\n"
    "sys.exit(main())\n"
)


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
    # Nothing stalls this reader, so no progress may be dropped however long
    # the relay takes to start.
    relay = tmp_path / "slow_relay.py"
    relay.write_text(_SLOW_RELAY, encoding="utf-8")
    proc = subprocess.run(
        [
            *(sys.executable, "-c", _CLI_WITH_PATIENT_RELAY, str(relay)),
            *("pex", resistor_layout),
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


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
def test_closed_stderr_reader_keeps_the_error_exit_code(tmp_path, resistor_layout):
    # Regression test for #10317: the measure command fails after klt's stderr
    # reader has gone away, so the error envelope cannot be delivered. The
    # exit code still is: 1, as with a reader, never the 120 CPython reports
    # when the interpreter's shutdown flush of stderr fails.
    command = shlex.join(_write_harness(tmp_path, _WAITS_FOR_A_CLOSED_READER_AND_FAILS))
    envelope = tmp_path / "envelope.json"
    argv = [
        *(sys.executable, "-m", "klayout_tools.cli", "pex", resistor_layout),
        *("--deck", "sky130", "-o", str(tmp_path / "res.spice")),
        *("--outdir", str(tmp_path / "art"), "--measure-command", command),
        *("--reference-netlist", str(_write_schematic_dut(tmp_path / "dut.spice"))),
        *("--format", "json", "--envelope-out", str(envelope)),
    ]
    stdout_path = tmp_path / "stdout.json"
    with stdout_path.open("wb") as stdout:
        exit_code = _exit_after_stderr_reader_leaves(argv, stdout)

    assert exit_code == 1
    assert stdout_path.read_bytes() == b""
    assert "exited 4" in json.loads(envelope.read_bytes())["error"]["message"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
@pytest.mark.parametrize("warn", [False, True])
def test_pex_errored_row_keeps_its_report_and_exit_code_without_stderr(
    monkeypatch, capsys, warn
):
    error = {"side": "extracted", "stage": "execute", "message": "out of interval"}
    report = {"status": "error", "delta": [{"error": error}]}

    def errored_row(*args, **kwargs):
        if warn:
            _warn.warn("klt: warning: test diagnostic")
        return report

    monkeypatch.setattr(pex_cmd, "run_pex", errored_row)
    argv = ["pex", "x.gds", "--deck", "sky130", "--format", "json"]
    assert main(argv) == 4
    connected = capsys.readouterr()
    assert "1 of 1 delta rows errored" in connected.err
    assert ("klt: warning: test diagnostic" in connected.err) == warn
    assert json.loads(connected.out) == report

    read_end, write_end = os.pipe()
    os.close(read_end)
    with os.fdopen(write_end, "w", buffering=1) as sink, monkeypatch.context() as patch:
        patch.setattr(sys, "stderr", sink)
        assert main(argv) == 4
    assert capsys.readouterr().out == connected.out


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
def test_pex_error_keeps_its_exit_code_after_an_interrupted_relay_lost_its_reader(
    monkeypatch,
):
    # Regression test for #10317: a relay klt had to kill leaves a line
    # separator owed, and `_fail` writes it ahead of the envelope. With the
    # reader gone both writes meet a broken pipe; the command still returns
    # its documented exit code instead of raising out of `main`.
    read_end, write_end = os.pipe()
    sink = open(write_end, "w", encoding="utf-8", buffering=1)
    os.close(read_end)
    monkeypatch.setattr(sys, "stderr", sink)
    # What `ProgressPipe.close` records for a relay it had to kill.
    monkeypatch.setitem(pex_progress_pipe._interrupted, id(sink), sink)

    def fail(*args, **kwargs):
        raise PexError("boom")

    monkeypatch.setattr(pex_cmd, "run_pex", fail)
    try:
        exit_code = main(["pex", "x.gds", "--deck", "sky130", "--format", "json"])
    finally:
        sink.close()

    assert exit_code == 1
