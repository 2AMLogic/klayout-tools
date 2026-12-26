"""A stderr pipe that is full and never read does not hang the other progress
writers: the ``klt sim`` batch job lines and heartbeat, the ``klt drc``
slow-rule and checkpoint lines, and ``klt signoff --attest 9`` item 9 progress
(issue #10881).

Issue #10747 found the fault in the stage heartbeat that ``klt erc``,
``klt extract`` and ``klt lvs`` share: a progress write to a pipe that is open,
full and not being read waits for whoever reads it, possibly for good -- the
shape a supervisor gives that drains a command's stdout first and reads its
stderr afterwards, or never. These writers had the same write, and so had the
warnings ``--format json`` defers to the moment the report is due. Each now
skips a line stderr cannot take at once, so a run keeps the report and the
exit code it has when stderr is read.

A pipe with some room left is no safer: a line longer than the room would
still wait. So would the ``klt sim`` notice that a request is split into
several batch jobs, and a progress line a full disk refused used to stay
buffered and turn the exit code into ``120`` at shutdown.

Only a process shows a write that never returns, so each command runs in a
fresh interpreter twice: with its stderr read, and with a stderr nobody reads.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.signoff_item9 import OK_ARGV, make_inventory, make_repo
from klayout_tools._broken_pipe import accepts_line, print_best_effort
from test_erc_progress import _abandoned_pipe, _fill, _full_pipe
from test_sim_batch import _batch_request, _write_body, _write_request

TESTS_DIR = Path(__file__).resolve().parent

posix_pipes = pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")


@contextlib.contextmanager
def _partly_full_pipe() -> Iterator[int]:
    """The write end of a never-read pipe with ``_ROOM`` bytes left: it is
    writable, but a longer line does not fit."""
    read_end, write_end = os.pipe()
    try:
        _fill(write_end)
        assert len(os.read(read_end, _ROOM)) == _ROOM
        yield write_end
    finally:
        os.close(write_end)
        os.close(read_end)


@contextlib.contextmanager
def _full_disk() -> Iterator[int]:
    """A descriptor every write to fails with ``ENOSPC``."""
    fd = os.open("/dev/full", os.O_WRONLY)
    try:
        yield fd
    finally:
        os.close(fd)


_ROOM = 4096
full_disk = pytest.param(
    _full_disk,
    id="disk",
    marks=pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full"),
)


def _child_env(**extra: str) -> dict[str, str]:
    """This interpreter's environment, with ``tests/`` importable so a child
    can reuse the fakes the in-process tests run against."""
    env = {**os.environ, **extra}
    env["PYTHONPATH"] = os.pathsep.join(
        [str(TESTS_DIR), *filter(None, [env.get("PYTHONPATH")])]
    )
    return env


def _twice(
    cmd: list[str], cwd: Path, env: dict[str, str] | None, unread
) -> tuple[subprocess.CompletedProcess, subprocess.CompletedProcess]:
    """``(read, ignored)``: ``cmd`` once with its stderr read to the end, and
    once with its stderr on ``unread``, a context manager that yields the
    write end of a pipe nobody reads."""
    read = subprocess.run(cmd, capture_output=True, cwd=cwd, env=env, timeout=60)
    with unread() as stderr:
        ignored = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=stderr, cwd=cwd, env=env, timeout=60
        )
    return read, ignored


# --- `klt sim --backend batch` ---------------------------------------------- #

# The fake fleet of `test_sim_batch` stands in for the real one: one launch,
# two `running` polls, then `done`. The heartbeat interval shrinks to zero so
# every poll beats, and the poll sleep is a no-op.
_SIM_CHILD = """
    import sys
    from klayout_tools import sim_batch as sb
    from klayout_tools.cli import main
    from helpers.subprocess_fakes import fake_completed
    from test_sim_batch import _FakeRunner, _sim_report, _status

    sb.BATCH_HEARTBEAT_INTERVAL_S = 0.0
    runner = _FakeRunner()
    for _ in range(2):
        runner.queue("status.json", fake_completed(_status("running")))
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    sb._run_subprocess = runner
    sb.time.sleep = runner.sleep
    sys.exit(main(["sim", *sys.argv[1:], "--backend", "batch", "--format", "json"]))
"""

_JOB = r"klt-sim-[0-9a-f]+"
_LAUNCHED = rf"^klt sim: batch job {_JOB} launched; re-attach with `klt sim .*`$"
_BEAT = rf"^klt sim: batch job {_JOB} state=running elapsed=\d+s$"
_SIM_LINES = [
    rf"^klt: batch job {_JOB} submitting to s3://\S+/jobs/{_JOB}$",
    rf"^klt sim: batch job {_JOB}: submitted$",
    _LAUNCHED,
    rf"^klt sim: batch job {_JOB}: running$",
    _BEAT,
    rf"^klt sim: batch job {_JOB}: done$",
]


def _same_run(report: dict, other: dict) -> bool:
    """Whether two batch reports describe the same run. Two submissions
    differ in their job id and in the client-observed phase times only."""
    varying = (
        "job_id",
        "client_submitted_at",
        "client_launched_at",
        "client_status_terminal_at",
        "client_collected_at",
    )

    def stable(current: dict) -> dict:
        remote = {
            key: value
            for key, value in current["environment"]["remote"].items()
            if key not in varying
        }
        return {**current, "environment": {**current["environment"], "remote": remote}}

    return stable(report) == stable(other)


@posix_pipes
@pytest.mark.parametrize("unread", [_abandoned_pipe, _full_pipe], ids=["gone", "full"])
def test_klt_sim_batch_keeps_the_report_and_the_exit_code(tmp_path, unread):
    _write_body(tmp_path)
    request = _write_request(tmp_path, _batch_request(tmp_path))
    cmd = [
        sys.executable,
        "-c",
        textwrap.dedent(_SIM_CHILD),
        str(request),
        "--outdir",
        "out",
    ]

    read, ignored = _twice(cmd, tmp_path, _child_env(), unread)

    assert ignored.returncode == read.returncode == 4
    report = json.loads(ignored.stdout)
    assert _same_run(report, json.loads(read.stdout))
    receipt = json.loads((tmp_path / "out" / "batch-receipt.json").read_text())
    assert receipt["job_id"] == report["environment"]["remote"]["job_id"]
    assert receipt["launched_at"] and receipt["state"] == "done"
    assert json.loads(read.stdout)["corners"][0]["corner_id"] == "tt_1.800_27"
    # The lines the other run could not deliver: the launch line, one line
    # per observed state, and a beat per poll.
    progress = [
        line
        for line in read.stderr.decode().splitlines()
        if line.startswith(("klt: batch job", "klt sim: batch job"))
    ]
    assert any(re.fullmatch(_LAUNCHED, line) for line in progress)
    assert len([line for line in progress if re.fullmatch(_BEAT, line)]) == 2
    assert all(
        any(re.fullmatch(pattern, line) for pattern in _SIM_LINES) for line in progress
    )


# Two units and one unit per job: the request is split, which `klt sim`
# announces before it submits anything.
_SPLIT_CHILD = """
    import sys
    import pytest
    from klayout_tools.cli import main
    from test_sim_batch import _split_runner

    _split_runner(pytest.MonkeyPatch())
    sys.exit(main(["sim", *sys.argv[1:], "--backend", "batch", "--format", "json"]))
"""


@posix_pipes
@pytest.mark.parametrize("unread", [_abandoned_pipe, _full_pipe], ids=["gone", "full"])
def test_klt_sim_split_into_two_jobs_keeps_the_report_and_the_exit_code(
    tmp_path, unread
):
    _write_body(tmp_path)
    request = _batch_request(tmp_path, corners={"temperature_c": [27, 85]})
    request["batch"]["max_units_per_job"] = 1
    cmd = [
        sys.executable,
        "-c",
        textwrap.dedent(_SPLIT_CHILD),
        str(_write_request(tmp_path, request)),
        "--outdir",
    ]

    # A run each in its own outdir, so neither sees the other's shard map.
    read = subprocess.run(
        [*cmd, "read"], capture_output=True, cwd=tmp_path, env=_child_env(), timeout=60
    )
    with unread() as stderr:
        ignored = subprocess.run(
            [*cmd, "ignored"],
            stdout=subprocess.PIPE,
            stderr=stderr,
            cwd=tmp_path,
            env=_child_env(),
            timeout=60,
        )

    assert ignored.returncode == read.returncode == 4
    reports = [json.loads(run.stdout) for run in (read, ignored)]
    for report in reports:
        assert [c["corner_id"] for c in report["corners"]] == [
            "tt_1.800_27",
            "tt_1.800_85",
        ]
        assert len(report["environment"]["remote"]["fleet"]) == 2
    assert reports[0]["status"] == reports[1]["status"]
    assert b"splitting 2 units into 2 batch jobs" in read.stderr


# --- `klt drc` --------------------------------------------------------------- #


def _write_narrow_poly_layout(path: Path) -> Path:
    """A sky130 poly shape narrower than the deck allows: `klt drc` exits 3."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    poly = layout.layer(66, 20)
    layout.set_info(poly, kdb.LayerInfo(66, 20, "poly.drawing"))
    top.shapes(poly).insert(kdb.Box(0, 0, 100, 2000))
    layout.write(str(path))
    return path


_DRC_CHILD = """
    import sys
    from klayout_tools import drc_rule_progress
    from klayout_tools.cli import main

    # Every rule counts as slow, so each one reports as it finishes.
    drc_rule_progress.SLOW_RULE_SECONDS = 0.0
    sys.exit(main(["drc", *sys.argv[1:], "--deck", "sky130", "--format", "json"]))
"""


@posix_pipes
@pytest.mark.parametrize("unread", [_abandoned_pipe, _full_pipe], ids=["gone", "full"])
@pytest.mark.parametrize("checkpoint", [None, "unwritable"], ids=["slow-rule", "note"])
def test_klt_drc_keeps_the_report_and_the_exit_code(tmp_path, unread, checkpoint):
    layout = _write_narrow_poly_layout(tmp_path / "narrow.gds")
    cmd = [sys.executable, "-c", textwrap.dedent(_DRC_CHILD), str(layout)]
    env = {}
    if checkpoint is not None:
        missing = tmp_path / "no-such-directory" / "checkpoint.jsonl"
        env = {"KLT_DRC_CHECKPOINT": str(missing)}

    read, ignored = _twice(cmd, tmp_path, _child_env(**env), unread)

    assert ignored.returncode == read.returncode == 3
    assert ignored.stdout == read.stdout != b""
    lines = read.stderr.decode().splitlines()
    slow = [line for line in lines if line.startswith("drc: rule ")]
    assert slow and all(
        re.fullmatch(r"drc: rule \S+ took \d+\.\ds", line) for line in slow
    )
    note = [line for line in lines if line.startswith("drc: checkpoint")]
    assert len(note) == (0 if checkpoint is None else 1)


# --- `klt signoff --attest 9` ------------------------------------------------ #

_ATTEST_CHILD = """
    import sys
    from klayout_tools.cli import main

    argv = ["signoff", "--attest", "9", "--inventory", sys.argv[1], "--format", "json"]
    sys.exit(main(argv))
"""


def _without_durations(stdout: bytes) -> dict:
    """An attest envelope without each command check's ``duration_s``, the one
    value two runs of the same inventory differ in: it is wall time, rounded to
    0.1 s, so even a no-op command reads 0.0 in one run and 0.1 in the next."""
    envelope = json.loads(stdout)
    for check in envelope["attestation"]["checks"]:
        check.pop("duration_s", None)
    return envelope


@posix_pipes
@pytest.mark.parametrize(
    "unread",
    [
        pytest.param(_abandoned_pipe, id="gone"),
        pytest.param(_full_pipe, id="full"),
        full_disk,
    ],
)
def test_klt_signoff_attest_item9_keeps_the_envelope_and_the_exit_code(
    tmp_path, unread
):
    repo = make_repo(tmp_path)
    inventory = make_inventory(
        repo,
        testbenches=[{"path": "tb/a.spice", "cold_start": {"argv": OK_ARGV}}],
        cold_start={"argv": OK_ARGV},
    )
    cmd = [sys.executable, "-c", textwrap.dedent(_ATTEST_CHILD), inventory]

    read, ignored = _twice(cmd, repo, _child_env(), unread)

    assert ignored.returncode == read.returncode == 0
    assert _without_durations(ignored.stdout) == _without_durations(read.stdout)
    assert json.loads(read.stdout)["status"] == "pass"
    lines = [line for line in read.stderr.decode().splitlines() if "item 9" in line]
    assert [re.sub(r" in \d+\.\ds$", " in Ns", line) for line in lines] == [
        "attest item 9: running cold_start ...",
        "attest item 9: cold_start ok in Ns",
        "attest item 9: running cold_start tb/a.spice ...",
        "attest item 9: cold_start tb/a.spice ok in Ns",
    ]


# --- The writers themselves -------------------------------------------------- #

_LONG = "klt: warning: " + "x" * (3 * _ROOM)

_FLUSH_CHILD = """
    import sys
    from klayout_tools import _warn
    from klayout_tools.cli import output

    # What `klt <verb> --format json` does around a run that warns.
    _warn.arm()
    _warn.warn(sys.argv[1])
    output.emit_success({"status": "pass"}, "json", None)
    sys.exit(4)
"""


@posix_pipes
@pytest.mark.parametrize(
    "unread",
    [
        pytest.param(_abandoned_pipe, id="gone"),
        pytest.param(_full_pipe, id="full"),
        pytest.param(_partly_full_pipe, id="partly-full"),
        full_disk,
    ],
)
@pytest.mark.parametrize(
    "warning",
    ["klt: warning: deferred until the report", _LONG],
    ids=["short", "long"],
)
def test_a_deferred_warning_never_holds_the_report_back(tmp_path, unread, warning):
    cmd = [sys.executable, "-c", textwrap.dedent(_FLUSH_CHILD), warning]

    read, ignored = _twice(cmd, tmp_path, _child_env(), unread)

    assert ignored.returncode == read.returncode == 4
    assert ignored.stdout == read.stdout == b'{\n  "status": "pass"\n}\n'
    assert read.stderr == f"{warning}\n".encode()


def _without_procfs(monkeypatch) -> None:
    """Refuse the procfs reopen, as a platform without ``/proc`` does."""
    real_open = os.open

    def refuse(path, *args, **kwargs):
        if str(path).startswith("/proc/self/fd/"):
            raise FileNotFoundError(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", refuse)


@posix_pipes
@pytest.mark.parametrize("procfs", [True, False], ids=["procfs", "no-procfs"])
def test_a_line_is_skipped_while_stderr_is_full_and_resumes_once_read(
    monkeypatch, procfs
):
    if not procfs:
        _without_procfs(monkeypatch)
    read_end, write_end = os.pipe()
    with open(read_end, "rb") as reader, open(write_end, "w") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        filled = _fill(write_end)

        assert not accepts_line(stream)
        print_best_effort("klt sim: skipped")
        assert reader.read(filled) == b"x" * filled

        assert accepts_line(stream)
        print_best_effort("klt sim: delivered")
        assert reader.readline() == b"klt sim: delivered\n"
        # The mode other descriptors share is left as it was.
        assert os.get_blocking(write_end)


@posix_pipes
@pytest.mark.parametrize("procfs", [True, False], ids=["procfs", "no-procfs"])
def test_a_line_too_long_for_the_room_left_is_cut_not_waited_for(monkeypatch, procfs):
    if not procfs:
        _without_procfs(monkeypatch)
    read_end, write_end = os.pipe()
    try:
        with open(write_end, "w", closefd=False) as stream:
            filled = _fill(write_end)
            assert len(os.read(read_end, _ROOM)) == _ROOM
            assert accepts_line(stream)

            print_best_effort(_LONG, stream)

            held = os.read(read_end, filled)
            assert 0 < len(held.lstrip(b"x")) < len(_LONG)
            # What follows a cut line starts on a line of its own.
            print_best_effort("klt sim: next", stream)
            print_best_effort("klt sim: last", stream)
            assert os.read(read_end, filled) == b"\nklt sim: next\nklt sim: last\n"
            assert os.get_blocking(write_end)
    finally:
        os.close(write_end)
        os.close(read_end)


@posix_pipes
def test_a_line_is_skipped_while_a_stderr_socket_is_full():
    reader, writer = socket.socketpair()
    with reader, writer, open(writer.fileno(), "w", closefd=False) as stream:
        writer.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            while True:
                writer.send(b"x" * _ROOM)
        writer.setblocking(True)

        print_best_effort("klt sim: skipped", stream)

        assert os.get_blocking(writer.fileno())
