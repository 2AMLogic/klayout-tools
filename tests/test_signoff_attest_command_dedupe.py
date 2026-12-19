"""Test adjacent command reuse in signoff attestation builds."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from klayout_tools import signoff_attest as attest_module
from klayout_tools import signoff_attest_command as command_module
from klayout_tools.cli import main
from klayout_tools.signoff_attest import build_attestation, render_envelope
from klayout_tools.signoff_attest_command import attach_durations
from klayout_tools.signoff_attest_stream import build_stream_attestation
from klayout_tools.signoff_base import _COMMAND_EVIDENCE_TIMEOUT_S
from test_signoff_attest_item2 import _inv as _stream_inv
from test_signoff_attest_item2 import _stream

_PINS = {
    "pdk": {"name": "sky130A", "revision": "0fe599b2afb6708d281543108caf8310912f54af"},
    "tools": {"ngspice": "42"},
}


def _repo(tmp_path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "tb").mkdir()
    (repo / "attest").mkdir()
    (repo / "evidence").mkdir()
    (repo / "tb" / "shared.py").write_text("# the one shared implementation\n")
    return repo


def _inv(repo: Path, cold_start: list[dict]) -> str:
    inventory = {
        "schema_version": 1,
        "kind": "t1-attestation-inventory",
        "t1_item": 9,
        "pins": _PINS,
        "testbenches": [{"path": "tb/shared.py", "cold_start": cold_start}],
    }
    path = repo / "attest" / "item9.json"
    path.write_text(json.dumps(inventory))
    return str(path)


def _launch(repo: Path, tag: str, body: str = "", exit_code: int = 0) -> list[str]:
    """An argv that appends ``tag`` to the launch trace, runs ``body``, then
    exits with ``exit_code``. The trace is the launch count, kept outside
    the envelope."""
    trace = str(repo / "trace.txt")
    source = (
        f"import sys; open({trace!r}, 'a').write({tag + chr(10)!r}); "
        f"{body}sys.exit({exit_code})"
    )
    return [sys.executable, "-c", source]


def _trace(repo: Path) -> list[str]:
    path = repo / "trace.txt"
    return path.read_text().splitlines() if path.exists() else []


def _clear_trace(repo: Path) -> None:
    (repo / "trace.txt").unlink(missing_ok=True)


def _commands(result: dict) -> list[dict]:
    return [c for c in result["attestation"]["checks"] if c["check"] == "command"]


def _attest(inventory: str, *extra) -> int:
    return main(
        [
            "signoff",
            "--attest",
            "9",
            "--inventory",
            inventory,
            *extra,
            "--format",
            "json",
        ]
    )


def _pair(argv: list[str]) -> list[dict]:
    return [{"name": "ac", "argv": argv}, {"name": "tran", "argv": argv}]


def test_adjacent_identical_cold_starts_launch_once_in_mint_and_check(tmp_path, capsys):
    repo = _repo(tmp_path)
    inventory = _inv(repo, _pair(_launch(repo, "x")))
    out = repo / "evidence" / "item9.json"

    assert _attest(inventory, "-o", str(out)) == 0

    assert _trace(repo) == ["x"]  # one launch served both named checks
    minted = _commands(json.loads(capsys.readouterr().out))
    assert [(c["name"], c["exit_status"], c["passed"]) for c in minted] == [
        ("ac", 0, True),
        ("tran", 0, True),
    ]
    written = out.read_text()
    assert "duration_s" not in written and "output_tail" not in written

    _clear_trace(repo)
    assert _attest(inventory, "--check", str(out)) == 0

    live = json.loads(capsys.readouterr().out)
    assert (live["status"], live["fresh_status"]) == ("match", "pass")
    assert _trace(repo) == ["x"]
    rerun = _commands(live["fresh"])
    assert [c["name"] for c in rerun] == ["ac", "tran"]
    assert all(isinstance(c["duration_s"], float) for c in rerun)  # the one launch


def test_envelope_bytes_are_the_same_with_and_without_reuse(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    inventory = _inv(repo, _pair(_launch(repo, "x")))

    shared = render_envelope(build_attestation(9, inventory))
    assert _trace(repo) == ["x"]

    _clear_trace(repo)
    monkeypatch.setattr(
        attest_module, "new_command_runner", lambda: command_module._run_command
    )
    separate = render_envelope(build_attestation(9, inventory))
    assert _trace(repo) == ["x", "x"]  # the primitive launched each declaration
    assert shared == separate


@pytest.mark.parametrize(
    "differs",
    [
        pytest.param(lambda same, other: {"argv": other}, id="argv"),
        pytest.param(lambda same, other: {"cwd": "tb"}, id="cwd"),
        pytest.param(lambda same, other: {"timeout_s": 60}, id="timeout"),
        pytest.param(lambda same, other: {"takes_candidate": True}, id="candidate"),
    ],
)
def test_a_different_argv_cwd_timeout_or_candidate_flag_executes_again(
    tmp_path, differs
):
    repo = _repo(tmp_path)
    same = _launch(repo, "x")
    other = _launch(repo, "y")
    tran = {"name": "tran", "argv": same, **differs(same, other)}
    envelope = build_attestation(9, _inv(repo, [{"name": "ac", "argv": same}, tran]))

    # A different cwd, timeout or candidate flag is a different command (#8413:
    # only the flagged launch is handed the candidate envelope).
    assert len(_trace(repo)) == 2
    assert [c["passed"] for c in _commands(envelope)] == [True, True]


def test_an_explicit_default_timeout_matches_an_omitted_one(tmp_path):
    repo = _repo(tmp_path)
    cold_start = [
        {"name": "ac", "argv": _launch(repo, "x")},
        {
            "name": "tran",
            "argv": _launch(repo, "x"),
            "timeout_s": _COMMAND_EVIDENCE_TIMEOUT_S,
        },
    ]

    build_attestation(9, _inv(repo, cold_start))

    assert _trace(repo) == ["x"]


def test_failed_adjacent_pair_launches_once_and_check_exits_3(tmp_path, capsys):
    repo = _repo(tmp_path)
    boom = _launch(repo, "boom", "print('BOOM-7'); ", exit_code=7)
    inventory = _inv(repo, _pair(boom))
    refused = repo / "evidence" / "refused.json"
    assert _attest(inventory, "-o", str(refused)) == 3
    assert not refused.exists()  # a failing mint writes nothing
    capsys.readouterr()
    out = repo / "evidence" / "item9.json"
    out.write_text(render_envelope(build_attestation(9, inventory)))
    _clear_trace(repo)

    assert _attest(inventory, "--check", str(out)) == 3

    live = json.loads(capsys.readouterr().out)
    assert (live["status"], live["fresh_status"]) == ("match", "fail")
    assert _trace(repo) == ["boom"]
    failed = _commands(live["fresh"])
    assert [(c["name"], c["exit_status"], c["output_tail"]) for c in failed] == [
        ("ac", 7, "BOOM-7"),
        ("tran", 7, "BOOM-7"),
    ]
    assert all(c["duration_s"] >= 0 for c in failed)


_MEASURE = """\
import sys
deck = dict(line.split() for line in open(%r) if line.strip())
volts = float(deck["R2"]) / (float(deck["R1"]) + float(deck["R2"]))
with open(%r, "a") as trace:
    trace.write("measure %%.6f\\n" %% volts)
sys.exit(0 if abs(volts - 0.5) < 1e-6 else 1)
"""
_GENERATE = """\
corner = dict(line.strip().split("=") for line in open(%r) if "=" in line)
with open(%r, "w") as deck:
    deck.write("R1 %%s\\nR2 %%s\\n" %% (corner["R1"], corner["R2"]))
with open(%r, "a") as trace:
    trace.write("generate R2=%%s\\n" %% corner["R2"])
"""


def _divider(repo: Path, generator_cwd: str) -> str:
    """``a_measure``, ``b_select_corner``, ``c_measure`` over one bench: the
    measurement reads a divider deck, the generator rewrites it from a corner
    file, and the two measurements share argv, cwd and timeout. The deck is
    outside every inventoried path, so rewriting it cannot touch the
    envelope."""
    (repo / "tools").mkdir()
    (repo / "work").mkdir()
    trace = str(repo / "trace.txt")
    deck = str(repo / "work" / "deck.txt")
    corner = str(repo / "work" / "corner.txt")
    (repo / "tools" / "measure.py").write_text(_MEASURE % (deck, trace))
    (repo / "tools" / "select_corner.py").write_text(_GENERATE % (corner, deck, trace))
    measure = [sys.executable, "tools/measure.py"]
    return _inv(
        repo,
        [
            {"name": "a_measure", "argv": measure},
            {
                "name": "b_select_corner",
                "argv": [sys.executable, str(repo / "tools" / "select_corner.py")],
                "cwd": generator_cwd,
            },
            {"name": "c_measure", "argv": measure},
        ],
    )


def _arm(repo: Path, lower_r: int) -> None:
    """Start from the 1 kohm deck; the generator will select ``lower_r``."""
    (repo / "work" / "corner.txt").write_text(f"R1=1000\nR2={lower_r}\n")
    (repo / "work" / "deck.txt").write_text("R1 1000\nR2 1000\n")


@pytest.mark.parametrize("generator_cwd", [".", "tb"])
@pytest.mark.parametrize(
    "lower_r, last_volts, code, fresh_status",
    [(1000, "0.500000", 0, "pass"), (900, "0.473684", 3, "fail")],
    ids=["1kohm", "900ohm"],
)
def test_generator_between_identical_measurements_ends_reuse(
    tmp_path, capsys, lower_r, last_volts, code, fresh_status, generator_cwd
):
    repo = _repo(tmp_path)
    inventory = _divider(repo, generator_cwd)
    out = repo / "evidence" / "item9.json"
    _arm(repo, 1000)
    assert _attest(inventory, "-o", str(out)) == 0  # minted with the 1 kohm deck
    capsys.readouterr()
    _arm(repo, lower_r)
    _clear_trace(repo)

    assert _attest(inventory, "--check", str(out)) == code

    live = json.loads(capsys.readouterr().out)
    assert live["fresh_status"] == fresh_status
    # measurement, generator, measurement -- the last one saw the new deck
    assert _trace(repo) == [
        "measure 0.500000",
        f"generate R2={lower_r}",
        f"measure {last_volts}",
    ]
    last = next(c for c in _commands(live["fresh"]) if c["name"] == "c_measure")
    assert last["passed"] is (fresh_status == "pass")


def test_each_build_in_the_same_process_executes_its_first_command_again(tmp_path):
    repo = _repo(tmp_path)
    inventory = _inv(repo, _pair(_launch(repo, "x")))

    first = build_attestation(9, inventory)
    second = build_attestation(9, inventory)

    assert _trace(repo) == ["x", "x"]
    assert render_envelope(first) == render_envelope(second)


def test_interleaved_builds_each_own_their_previous_launch(tmp_path):
    repo = _repo(tmp_path)
    spec = {"cwd": ".", "argv": _launch(repo, "x")}
    first = command_module.new_command_runner()
    second = command_module.new_command_runner()
    for run in (first, second, first, second):
        assert run(str(repo), spec) == (0, None)
    assert _trace(repo) == ["x", "x"]


def test_inventory_without_duplicates_is_unchanged(tmp_path, capsys):
    repo = _repo(tmp_path)
    ac = _launch(repo, "ac")
    tran = _launch(repo, "tran")
    inventory = _inv(repo, [{"name": "ac", "argv": ac}, {"name": "tran", "argv": tran}])
    out = repo / "evidence" / "item9.json"

    assert _attest(inventory, "-o", str(out)) == 0
    capsys.readouterr()
    _clear_trace(repo)
    assert _attest(inventory, "--check", str(out)) == 0
    live = json.loads(capsys.readouterr().out)

    assert (live["status"], live["fresh_status"]) == ("match", "pass")
    assert _trace(repo) == ["ac", "tran"]
    assert _commands(json.loads(out.read_text())) == [
        {
            "check": "command",
            "role": "cold_start",
            "testbench": "tb/shared.py",
            "name": "ac",
            "argv": ac,
            "cwd": ".",
            "exit_status": 0,
            "passed": True,
        },
        {
            "check": "command",
            "role": "cold_start",
            "testbench": "tb/shared.py",
            "name": "tran",
            "argv": tran,
            "cwd": ".",
            "exit_status": 0,
            "passed": True,
        },
    ]


def test_skipped_local_only_neither_runs_nor_feeds_the_next_check(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    trace = str(repo / "trace.txt")
    argv = [
        sys.executable,
        "-c",
        f"import os, sys; open({trace!r}, 'a').write('x\\n'); "
        "sys.exit(int(os.environ.get('DEDUPE_EXIT', '0')))",
    ]
    inventory = _inv(
        repo,
        [
            {"name": "ac", "argv": argv, "local_only": True},
            {"name": "tran", "argv": argv},
        ],
    )
    out = repo / "evidence" / "item9.json"
    assert _attest(inventory, "-o", str(out)) == 0  # minted: ac ran, tran reused it
    capsys.readouterr()
    _clear_trace(repo)
    monkeypatch.setenv("DEDUPE_EXIT", "7")

    assert _attest(inventory, "--check", str(out)) == 3

    live = json.loads(capsys.readouterr().out)
    assert live["fresh_status"] == "fail"
    assert _trace(repo) == ["x"]  # ac skipped; tran executed and saw the failure
    assert [c["name"] for c in live["skipped_checks"]] == ["ac"]
    assert all("duration_s" not in c for c in live["skipped_checks"])
    tran = next(c for c in _commands(live["fresh"]) if c["name"] == "tran")
    assert (tran["exit_status"], tran["passed"]) == (7, False)


def test_carried_local_only_between_identical_commands_does_not_end_reuse(
    tmp_path, capsys
):
    """A command that did not run changed nothing: it supplies no result to
    the next check, and does not end the run of identical executed commands
    either."""
    repo = _repo(tmp_path)
    inventory = _inv(
        repo,
        [
            {"name": "ac", "argv": _launch(repo, "x")},
            {"name": "mid", "argv": _launch(repo, "y"), "local_only": True},
            {"name": "tran", "argv": _launch(repo, "x")},
        ],
    )
    out = repo / "evidence" / "item9.json"
    assert _attest(inventory, "-o", str(out)) == 0
    assert _trace(repo) == ["x", "y", "x"]  # generate mode runs the local-only one
    capsys.readouterr()
    _clear_trace(repo)

    assert _attest(inventory, "--check", str(out)) == 0

    live = json.loads(capsys.readouterr().out)
    assert (live["status"], live["fresh_status"]) == ("match", "pass")
    assert [c["name"] for c in live["skipped_checks"]] == ["mid"]
    assert _trace(repo) == ["x"]


def test_adjacent_timeout_and_launch_failure_are_shared(tmp_path):
    repo = _repo(tmp_path)
    sleep = _launch(repo, "sleep", "import time; time.sleep(5); ")
    inventory = _inv(
        repo,
        [
            {"name": "ac", "argv": sleep, "timeout_s": 0.5},
            {"name": "tran", "argv": sleep, "timeout_s": 0.5},
        ],
    )
    envelope = build_attestation(9, inventory)
    attach_durations(envelope)
    timed_out = _commands(envelope)
    assert _trace(repo) == ["sleep"]
    assert [(c["exit_status"], c["error"]) for c in timed_out] == [
        (None, "timeout")
    ] * 2
    assert all(c["duration_s"] >= 0.5 for c in timed_out)

    _clear_trace(repo)
    missing = ["no-such-binary-8480"]
    inventory = _inv(
        repo,
        [
            {"name": "ac", "argv": missing},
            {"name": "tran", "argv": missing},
            {"name": "zz_after", "argv": _launch(repo, "after")},
        ],
    )
    checks = _commands(build_attestation(9, inventory))
    assert [(c["exit_status"], c["error"]) for c in checks[:2]] == [
        (None, "launch_failed")
    ] * 2
    assert _trace(repo) == ["after"]  # the next, different command still ran


def test_adjacent_identical_audit_checks_share_one_launch(tmp_path):
    repo = _repo(tmp_path)
    (repo / "hygiene").mkdir()
    (repo / "hygiene" / "lint.txt").write_text("clean\n")
    path = repo / "inventory10.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "t1-attestation-inventory",
                "t1_item": 10,
                "hygiene": ["hygiene/lint.txt"],
                "checks": [
                    {"name": "unit", "argv": _launch(repo, "unit")},
                    {"name": "unit_again", "argv": _launch(repo, "unit")},
                    {"name": "lint", "argv": _launch(repo, "lint")},
                ],
            }
        )
    )

    checks = _commands(build_attestation(10, str(path)))

    assert [c["name"] for c in checks] == ["unit", "unit_again", "lint"]
    assert _trace(repo) == ["unit", "lint"]


def test_stream_inventory_checks_share_one_launch_per_build(tmp_path):
    repo, stream = _stream(tmp_path)
    inventory = _stream_inv(
        repo,
        [
            {"name": "unit", "argv": _launch(repo, "unit")},
            {"name": "again", "argv": _launch(repo, "unit")},
        ],
    )

    assert (
        build_stream_attestation(stream, inventory_path=inventory)["status"] == "pass"
    )
    assert _trace(repo) == ["unit"]

    build_stream_attestation(stream, inventory_path=inventory)

    assert _trace(repo) == ["unit", "unit"]  # the second build ran it again
