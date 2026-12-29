"""A native compare failure must leave the CLI alive to diagnose the request."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import textwrap
import time

import pytest

import test_lvs as base
import test_lvs_anonymous_net_retry as anonymous
from klayout_tools.lvs import run_lvs


def _compare_cli(tmp_path, request, *, fail_on, json_mode):
    calls = tmp_path / "compare-pids"
    # Patch only the test CLI and its workers. The file counts calls across
    # processes, including the optional deadline preflight.
    (tmp_path / "sitecustomize.py").write_text(
        textwrap.dedent(f"""
        import os
        from pathlib import Path
        import signal
        import klayout.db as kdb

        original = kdb.NetlistComparer.compare
        def compare(self, *args):
            calls = Path({str(calls)!r})
            with calls.open("a") as stream:
                print(os.getpid(), file=stream)
            if len(calls.read_text().splitlines()) == {fail_on}:
                os.kill(os.getpid(), signal.SIGTERM)
            return original(self, *args)
        kdb.NetlistComparer.compare = compare
    """)
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), *sys.path]))
    command = [sys.executable, "-m", "klayout_tools.cli", "lvs", request]
    if json_mode:
        command.extend(["--format", "json"])
    with subprocess.Popen(
        command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ) as cli:
        stdout, stderr = cli.communicate(timeout=30)
    pids = calls.read_text().splitlines()
    assert str(cli.pid) not in pids
    return cli.returncode, stdout, stderr, pids


@pytest.mark.parametrize(
    ("anchor", "timeout", "fail_on", "json_mode"),
    [
        (True, None, 1, True),
        (False, None, 1, False),
        (True, 30, 1, False),
        (False, 30, 2, True),
    ],
)
def test_signal_at_compare(tmp_path, anchor, timeout, fail_on, json_mode):
    options = {"anchor_top_level_pins": anchor}
    if timeout is not None:
        options["compare_timeout_s"] = timeout
    request = base._inverter_request_with_options(tmp_path, options)
    rc, stdout, stderr, pids = _compare_cli(
        tmp_path, request, fail_on=fail_on, json_mode=json_mode
    )
    assert rc == 1, stderr
    assert stdout == ""
    assert len(pids) == fail_on
    if json_mode:
        error = json.loads(stderr)
        assert error["schema_version"] == 1
        assert error["error"]["command"] == "lvs"
        message = error["error"]["message"]
    else:
        assert stderr.startswith("klt lvs: ")
        message = stderr
    assert "netlist compare" in message
    assert f"top-level pin anchoring {'enabled' if anchor else 'disabled'}" in message
    assert "no LVS verdict was reached" in message


@pytest.mark.parametrize("fail_on", [None, 2, 3], ids=["match", "preflight", "report"])
def test_anonymous_retry_in_supervised_cli(tmp_path, fail_on):
    layout = base._write(
        tmp_path / "layout.spice", anonymous._flat(anonymous._LAYOUT_NUMBERS)
    )
    reference = base._write(
        tmp_path / "ref.spice", anonymous._flat(anonymous._REFERENCE_NUMBERS)
    )
    request = base._write_request(
        tmp_path / "request.json",
        {"layout": {"netlist": layout}, "reference": {"netlist": reference}},
    )
    rc, stdout, stderr, pids = _compare_cli(
        tmp_path, request, fail_on=fail_on, json_mode=True
    )
    # First pass in the report worker, retry preflight in a child, then a
    # second call in the original worker to populate the retry's logger.
    assert len(pids) == (fail_on or 3)
    assert pids[0] != pids[1]
    if len(pids) == 3:
        assert pids[2] == pids[0]
    if fail_on is None:
        assert rc == 0, stderr
        report = json.loads(stdout)
        assert report["status"] == "match"
        assert len(anonymous._entries(report, anonymous._DISCLOSURE)) == 1
    else:
        assert rc == 1, stderr
        assert stdout == ""
        message = json.loads(stderr)["error"]["message"]
        assert "netlist compare (top-level pin anchoring disabled)" in message
        assert "no LVS verdict was reached" in message


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize(("match", "expected_rc"), [(True, 0), (False, 3)])
def test_report_survives_worker_boundary(tmp_path, match, expected_rc):
    request = base._inverter_request(tmp_path, options={"anchor_top_level_pins": True})
    if not match:
        # Use the same top name so this is a topology mismatch.
        (tmp_path / "ref.spice").write_text(
            base._BUF2_REFERENCE_SPICE.replace(".subckt buf2", ".subckt inv")
        )
    expected = run_lvs(request)
    rc, stdout, stderr, pids = _compare_cli(
        tmp_path, request, fail_on=None, json_mode=True
    )
    assert rc == expected_rc, stderr
    assert len(pids) == 1
    report = json.loads(stdout)
    # Wall seconds are each run's own (issue #11432); nothing else differs.
    report.pop("timing"), expected.pop("timing")
    assert report == expected


def test_worker_exit_before_compare_names_preparation(tmp_path, monkeypatch):
    import multiprocessing

    from klayout_tools import lvs_layout_stage
    from klayout_tools.lvs import LvsError

    if "fork" not in multiprocessing.get_all_start_methods():
        pytest.skip("the worker must inherit the test's extraction stub")
    caller = os.getpid()

    def stop(*args, **kwargs):
        assert os.getpid() != caller
        os._exit(19)

    monkeypatch.setattr(lvs_layout_stage, "_resolve_layout_stage", stop)
    with pytest.raises(LvsError, match="during LVS input preparation"):
        run_lvs(base._inverter_request(tmp_path), supervise=True)


def test_json_worker_warning_follows_the_cli_outcome(tmp_path, capfd):
    from klayout_tools.cli import main
    from test_lvs_subckt_call_includes import LAYOUT, TOP_WITH_BAD, UNCONVERTIBLE

    (tmp_path / "bad.spice").write_text(UNCONVERTIBLE)
    request = base._write_request(
        tmp_path / "request.json",
        {
            "layout": {
                "netlist": base._write(tmp_path / "layout.spice", LAYOUT),
                "top": "top",
            },
            "reference": {
                "netlist": base._write(tmp_path / "ref.spice", TOP_WITH_BAD),
                "top": "top",
                "form": "subckt-call",
                "deck": "sky130",
            },
            "options": {"flatten_reference": True},
        },
    )
    argv = ["lvs", request, "--format", "json"]
    assert main(argv) == 3
    captured = capfd.readouterr()
    assert json.loads(captured.out)["status"] == "mismatch"
    assert captured.err.count("klt: warning: reference include") == 1

    assert main([*argv, "--expect-deck-hash", "sha256:" + "0" * 64]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["command"] == "lvs"


@pytest.mark.parametrize(
    ("make_request", "setting"),
    [(base._inverter_request, "disabled"), (base._macro_bus_request, "enabled")],
)
def test_worker_announces_effective_default_before_native_call(
    tmp_path, monkeypatch, make_request, setting
):
    import multiprocessing

    import klayout.db as kdb

    from klayout_tools.lvs import load_request_arg
    from klayout_tools.lvs_supervisor import _worker_report

    request, request_dir = load_request_arg(make_request(tmp_path))
    reader, writer = multiprocessing.Pipe(duplex=False)
    original = kdb.NetlistComparer.compare

    def check_stage(comparer, *args):
        assert reader.poll(1)
        latest = reader.recv()
        while reader.poll():
            latest = reader.recv()
        assert latest == f"netlist compare (top-level pin anchoring {setting})"
        return original(comparer, *args)

    monkeypatch.setattr(kdb.NetlistComparer, "compare", check_stage)
    with reader, writer:
        report, _ = _worker_report(
            request, request_dir, False, False, False, writer, False
        )
        assert report["status"] == "match"
        assert reader.poll(1)
        assert reader.recv() == "LVS report assembly"


@pytest.mark.skipif(os.name != "posix", reason="signals to a POSIX CLI PID")
@pytest.mark.parametrize("signum", ["SIGTERM", "SIGHUP", "SIGKILL"])
@pytest.mark.parametrize("timeout", [None, 60], ids=["compare", "preflight"])
def test_killing_cli_stops_native_compare(tmp_path, signum, timeout):
    options = {} if timeout is None else {"compare_timeout_s": timeout}
    request = base._inverter_request_with_options(tmp_path, options)
    ready = tmp_path / "comparing"
    # PyDLL holds the GIL for this entire call, like KLayout's native compare.
    # Publish both PIDs before sleeping so the test can clean up a broken run.
    (tmp_path / "sitecustomize.py").write_text(
        textwrap.dedent(f"""
        import ctypes
        import os
        from pathlib import Path
        import klayout.db as kdb

        def compare(*args):
            ready = Path({str(ready)!r})
            staging = ready.with_suffix(".tmp")
            staging.write_text(f"{{os.getpid()}} {{os.getppid()}}")
            staging.rename(ready)
            ctypes.PyDLL(None).sleep(60)
        kdb.NetlistComparer.compare = compare
        """)
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), *sys.path]))
    sig = getattr(signal, signum)
    with subprocess.Popen(
        [sys.executable, "-m", "klayout_tools.cli", "lvs", request],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as cli:
        pids = []
        try:
            deadline = time.monotonic() + 30
            while not ready.exists():
                assert cli.poll() is None, cli.communicate()
                assert time.monotonic() < deadline, "compare never started"
                time.sleep(0.02)
            native_pid, parent_pid = map(int, ready.read_text().split())
            pids = [native_pid, parent_pid] if timeout else [native_pid]
            assert cli.pid not in pids
            cli.send_signal(sig)
            stdout, _ = cli.communicate(timeout=5)  # All inherited pipes reached EOF.
            assert cli.returncode == -sig
            assert stdout == b""
            for pid in pids:
                deadline = time.monotonic() + 5
                while state := subprocess.run(
                    ["ps", "-o", "stat=", "-p", str(pid)],
                    capture_output=True,
                    text=True,
                ).stdout.strip():
                    if state.startswith("Z"):
                        break  # The process has exited and is waiting to be reaped.
                    assert time.monotonic() < deadline, (pid, state)
                    time.sleep(0.02)
            pids.clear()  # The observed processes have already exited.
        finally:
            for pid in pids:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
            if pids or cli.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(cli.pid, signal.SIGKILL)


@pytest.mark.parametrize(
    "local_type", [False, True], ids=["cannot-decode", "cannot-encode"]
)
def test_worker_transfers_python_error_with_its_traceback(local_type):
    import multiprocessing

    from klayout_tools.extract_finfet import FinFETGeometryError
    from klayout_tools.lvs import LvsError
    from klayout_tools.lvs_supervisor import _receive_report, _send_report

    class LocalError(Exception):
        pass

    def fail():
        if local_type:
            raise LocalError("ambiguous gate")
        raise FinFETGeometryError("ambiguous gate", "overlap")

    reader, writer = multiprocessing.Pipe(duplex=False)
    with reader, writer:
        _send_report(fail, writer)
        writer.close()
        failure = _receive_report(reader)
    assert isinstance(failure, LvsError)
    name = "LocalError" if local_type else "FinFETGeometryError"
    assert str(failure) == f"{name}: ambiguous gate"
    assert f"raise {name}" in str(failure.__cause__)
