"""``klt signoff --record-run -- ARGV``: the ledger's producer (issue #8481).

The wrapper runs one command exactly as ``--attest`` runs a declared check
and records what it observed, so a later ``--attest --check`` in the same CI
job can accept that result on a provably unchanged tree
(``test_signoff_attest_ledger.py`` covers that side). These tests are the
wrapper's own: what it launches, what it reports, what it refuses, and the
other modes refusing its ``--cwd``/``--timeout-s`` (issue #9121).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff_attest_ledger import LEDGER_ENV
from test_signoff_attest_ledger import (
    _attest,
    _clear_trace,
    _commands,
    _entries,
    _git,
    _inside,
    _inv,
    _launch,
    _ledger,
    _repo,
    _trace,
)


@pytest.fixture(autouse=True)
def _no_ledger_by_default(monkeypatch):
    """Keep the suite hermetic on a host that sets the variable."""
    monkeypatch.delenv(LEDGER_ENV, raising=False)


def _run(repo, argv: list[str], *extra: str, fmt: str = "json") -> int:
    """The wrapper, run from inside ``repo`` as CI runs a step."""
    with _inside(repo):
        return main(["signoff", "--record-run", "--format", fmt, *extra, "--", *argv])


def _result(capsys) -> tuple[dict, str]:
    """``(payload, stderr)`` of one ``--format json`` wrapper run."""
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.err


def _entry(ledger, result: dict) -> dict:
    return json.loads(
        (ledger / (result["ledger_entry"]["entry"] + ".json")).read_text()
    )


def test_records_the_launch_its_outcome_and_its_identity(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    ledger = _ledger(tmp_path, monkeypatch)
    argv = _launch(repo, "x")

    assert _run(repo, argv) == 0

    result, _ = _result(capsys)
    assert (result["schema_version"], result["mode"]) == (1, "record-run")
    assert (result["status"], result["exit_status"], result["passed"]) == (
        "pass",
        0,
        True,
    )
    assert (result["argv"], result["cwd"], result["timeout_s"]) == (argv, ".", 1800.0)
    assert (result["recorded"], result["record_error"]) == (True, None)
    assert result["ledger_entry"]["head"] == _git(repo, "rev-parse", "HEAD")
    assert _entries(ledger) == [result["ledger_entry"]["entry"] + ".json"]
    assert (_trace(repo), result["duration_s"] >= 0) == (["x"], True)


def test_a_failing_command_exits_3_with_its_tail_and_records_the_failure(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    ledger = _ledger(tmp_path, monkeypatch)
    boom = _launch(repo, "boom", "print('BOOM-7'); ", exit_code=7)

    assert _run(repo, boom) == 3

    result, _ = _result(capsys)
    assert (result["status"], result["exit_status"], result["recorded"]) == (
        "fail",
        7,
        True,
    )
    assert result["output_tail"] == "BOOM-7"
    entry = _entry(ledger, result)
    assert (entry["kind"], entry["argv"], entry["cwd"], entry["timeout_s"]) == (
        "klt-signoff-attest-ledger-entry",
        boom,
        ".",
        1800.0,
    )
    assert (entry["exit_status"], entry["error"], entry["output_tail"]) == (
        7,
        None,
        "BOOM-7",
    )
    assert len(entry["tree"]) == 64  # sha256 of the stat fingerprint


def test_a_timeout_is_recorded_as_a_timeout(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    ledger = _ledger(tmp_path, monkeypatch)
    slow = [sys.executable, "-c", "import time; time.sleep(30)"]

    assert _run(repo, slow, "--timeout-s", "0.5") == 3

    result, _ = _result(capsys)
    assert (result["exit_status"], result["error"], result["passed"]) == (
        None,
        "timeout",
        False,
    )
    assert (result["timeout_s"], result["recorded"]) == (0.5, True)
    entry = _entry(ledger, result)
    assert (entry["exit_status"], entry["error"], entry["timeout_s"]) == (
        None,
        "timeout",
        0.5,
    )


def test_the_wrapper_always_launches_even_when_a_record_exists(
    tmp_path, capsys, monkeypatch
):
    """A step run through the wrapper may *produce* artifacts; a record for
    the same command must never make the wrapper skip it."""
    repo = _repo(tmp_path)
    ledger = _ledger(tmp_path, monkeypatch)
    argv = _launch(repo, "x")

    assert (_run(repo, argv), _run(repo, argv)) == (0, 0)

    assert _trace(repo) == ["x", "x"]
    assert len(_entries(ledger)) == 1  # same identity: rewritten, not duplicated


def test_cwd_and_timeout_declare_the_identity_the_attestation_matches(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    argv = _launch(repo, "x")
    inventory = _inv(repo, [{"name": "ac", "argv": argv, "cwd": "tb", "timeout_s": 60}])
    out = repo / "evidence" / "item9.json"
    assert _attest(inventory, "-o", str(out)) == 0
    capsys.readouterr()
    _ledger(tmp_path, monkeypatch)
    _clear_trace(repo)
    assert _run(repo, argv, "--cwd", "tb", "--timeout-s", "60") == 0
    capsys.readouterr()

    assert _attest(inventory, "--check", str(out)) == 0

    live = json.loads(capsys.readouterr().out)
    assert _trace(repo) == ["x"]
    assert all("reused" in c for c in _commands(live["fresh"]))


def test_outside_a_git_repository_nothing_runs(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(LEDGER_ENV, str(tmp_path / "ledger"))
    trace = tmp_path / "trace.txt"
    argv = [sys.executable, "-c", f"open({str(trace)!r}, 'w').write('ran')"]

    assert _run(tmp_path, argv) == 1

    assert "git repository" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert not trace.exists()


def test_refuses_without_the_ledger_variable(tmp_path, capsys):
    repo = _repo(tmp_path)
    argv = _launch(repo, "x")

    assert _run(repo, argv) == 1

    assert LEDGER_ENV in json.loads(capsys.readouterr().err)["error"]["message"]
    assert _trace(repo) == []


def test_requires_a_command(tmp_path, capsys, monkeypatch):
    _repo(tmp_path)
    _ledger(tmp_path, monkeypatch)

    assert main(["signoff", "--record-run", "--format", "json"]) == 2

    assert "after '--'" in json.loads(capsys.readouterr().err)["error"]["message"]


_MODE_FLAGS = [
    ["--attest", "9"],
    ["--inventory", "i.json"],
    ["--input", "s.gds"],
    ["--generator", "cmd"],
    ["--regenerated-hash", "sha256:abc"],
    ["--hash-kind", "bytes"],
    ["--check", "x.json"],
    ["-o", "x.json"],
    ["--manifest", "m.json"],
    ["--fleet", "f.json"],
    ["--describe-grader"],
    ["--tiers-doc", "t.md"],
    ["--repo-root", "."],
    ["--allow-generator-exec"],
    ["--generator-approvals", "a.json"],
    ["--skip-local-only"],
    ["--require-build-match"],
    ["--offline"],
]

_EARLIER_REFUSALS = [
    ["--update-tool-pin"],
    ["--require-grading-ruleset", "abc"],
    ["--artifact-manifest", "p.json"],
    ["--repin"],
    ["--repin", "--manifest", "m.json"],
    ["--diff-reports", "a.json", "b.json"],
]


@pytest.mark.parametrize("flags", _MODE_FLAGS, ids=[" ".join(f) for f in _MODE_FLAGS])
def test_refuses_every_other_mode_flag_before_launching(
    tmp_path, capsys, monkeypatch, flags
):
    repo = _repo(tmp_path)
    _ledger(tmp_path, monkeypatch)
    argv = _launch(repo, "x")

    assert _run(repo, argv, *flags) == 2

    assert "record-run" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert _trace(repo) == []


@pytest.mark.parametrize(
    "flags", _EARLIER_REFUSALS, ids=[" ".join(f) for f in _EARLIER_REFUSALS]
)
def test_the_modes_dispatched_before_it_refuse_it_too(tmp_path, monkeypatch, flags):
    repo = _repo(tmp_path)
    _ledger(tmp_path, monkeypatch)

    assert _run(repo, _launch(repo, "x"), *flags) != 0

    assert _trace(repo) == []


@pytest.mark.parametrize("cwd", ["../elsewhere", "/tmp"])
def test_cwd_is_repository_relative(tmp_path, capsys, monkeypatch, cwd):
    repo = _repo(tmp_path)
    _ledger(tmp_path, monkeypatch)
    argv = _launch(repo, "x")

    assert _run(repo, argv, "--cwd", cwd) == 2

    assert "repository" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert _trace(repo) == []


@pytest.mark.parametrize("seconds", ["0", "nan", "21700"])
def test_an_invalid_timeout_is_refused(tmp_path, capsys, monkeypatch, seconds):
    repo = _repo(tmp_path)
    _ledger(tmp_path, monkeypatch)
    argv = _launch(repo, "x")

    assert _run(repo, argv, "--timeout-s", seconds) == 2

    assert "timeout_s" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert _trace(repo) == []


@pytest.mark.parametrize("options", [[], ["--cwd", "."]], ids=["omitted", "explicit"])
def test_an_explicit_default_cwd_declares_the_identity_an_omitted_one_does(
    tmp_path, capsys, monkeypatch, options
):
    """``--cwd .`` is what an omitted ``--cwd`` means, so both name the same
    command: the second run rewrites the first's record, not a second one."""
    repo = _repo(tmp_path)
    ledger = _ledger(tmp_path, monkeypatch)
    argv = _launch(repo, "x")

    assert _run(repo, argv) == 0
    first, _ = _result(capsys)
    assert _run(repo, argv, *options) == 0

    second, _ = _result(capsys)
    assert (second["cwd"], second["timeout_s"]) == (".", 1800.0)
    assert second["ledger_entry"]["entry"] == first["ledger_entry"]["entry"]
    assert _entries(ledger) == [second["ledger_entry"]["entry"] + ".json"]


_STRAY_OPTIONS = [
    ["--cwd", "/nonexistent"],
    ["--cwd", "tb"],
    ["--cwd", "."],
    ["--timeout-s", "0"],
    ["--timeout-s", "7"],
    ["--cwd", ".", "--timeout-s", "0"],
]


@pytest.mark.parametrize(
    "options", _STRAY_OPTIONS, ids=[" ".join(o) for o in _STRAY_OPTIONS]
)
def test_the_options_are_refused_by_every_other_mode(capsys, options):
    """Issue #9121: ``--cwd``/``--timeout-s`` declare ``--record-run``'s one
    command, so another mode refuses them by name instead of dropping them --
    an explicit default (``--cwd .``) and a zero (``--timeout-s 0``) count as
    supplied."""
    assert main(["signoff", "--describe-grader", "--format", "json", *options]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert "--record-run" in message
    assert all(option in message for option in options[::2])


def test_omitting_both_options_still_describes_the_grader(capsys):
    """The success control for the refusals above."""
    assert main(["signoff", "--describe-grader", "--format", "json"]) == 0

    captured = capsys.readouterr()
    assert (captured.err, json.loads(captured.out)["schema_version"]) == ("", 1)


_MISSING_INPUT_MODES = [
    ["--diff-reports", "old.json", "new.json"],
    ["--repin", "--manifest", "m.json"],
    ["--attest", "9", "--inventory", "i.json"],
]


@pytest.mark.parametrize(
    "mode_flags", _MISSING_INPUT_MODES, ids=[flags[0] for flags in _MISSING_INPUT_MODES]
)
def test_the_option_diagnostic_precedes_a_modes_own_input_error(
    tmp_path, capsys, monkeypatch, mode_flags
):
    """``--diff-reports``, ``--repin`` and ``--attest`` each return before
    ``non_attest_problem`` would look at their flags, so the option is
    refused ahead of the missing input the same invocation also names."""
    monkeypatch.chdir(tmp_path)
    for option, value in (("--cwd", "."), ("--timeout-s", "0")):
        assert main(["signoff", *mode_flags, "--format", "json", option, value]) == 2

        captured = capsys.readouterr()
        assert captured.out == ""
        assert option in json.loads(captured.err)["error"]["message"]

    assert main(["signoff", *mode_flags, "--format", "json"]) == 1

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "--record-run" not in message  # the mode's own input error


def test_a_record_that_cannot_be_written_is_reported(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("")
    monkeypatch.setenv(LEDGER_ENV, str(blocked))

    assert _run(repo, _launch(repo, "x")) == 0  # the command's own verdict stands

    result, err = _result(capsys)
    assert (result["recorded"], result["ledger_entry"]) == (False, None)
    assert result["record_error"]  # names why
    assert "could not record" in err  # and says so on stderr


def test_a_ledger_at_the_repository_root_is_refused(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setenv(LEDGER_ENV, str(repo))

    assert _run(repo, _launch(repo, "x")) == 0

    result, _ = _result(capsys)
    assert (result["recorded"], "repository root" in result["record_error"]) == (
        False,
        True,
    )
    assert not list(repo.glob("*.json"))  # nothing was written into the checkout


def test_text_rendering(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    _ledger(tmp_path, monkeypatch)

    assert _run(repo, _launch(repo, "x"), fmt="text") == 0

    passed = capsys.readouterr().out
    assert passed.startswith("record-run: ")
    assert "(exit 0) in " in passed
    assert passed.rstrip().splitlines()[-1].startswith("recorded: ")
    boom = _launch(repo, "boom", "print('BOOM-7'); ", exit_code=7)

    assert _run(repo, boom, fmt="text") == 3

    failed = capsys.readouterr().out
    assert "(exit 7) in " in failed and "    | BOOM-7" in failed


def test_record_run_cleans_up_temporary_shim_directory(tmp_path):
    """Success, failure and timeout must all remove any ``klt-attest-shim-*``
    directory created during the wrapped launch."""
    repo = _repo(tmp_path)
    ledger = tmp_path / "ledger"
    private_tmp = tmp_path / "tmpdir"
    private_tmp.mkdir()
    env = {
        **os.environ,
        LEDGER_ENV: str(ledger),
        "TMPDIR": str(private_tmp),
    }
    cases = [
        (0, [], [sys.executable, "-c", "pass"]),
        (3, [], [sys.executable, "-c", "import sys; sys.exit(7)"]),
        (
            3,
            ["--timeout-s", "0.2"],
            [sys.executable, "-c", "import time; time.sleep(5)"],
        ),
    ]
    for expected_rc, extra, argv in cases:
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "klayout_tools.cli",
                "signoff",
                "--record-run",
                "--format",
                "json",
                *extra,
                "--",
                *argv,
            ],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == expected_rc, proc.stderr
    assert list(private_tmp.glob("klt-attest-shim-*")) == []
