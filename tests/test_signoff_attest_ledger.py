"""Cross-process reuse of an attested command's result (issue #8481).

#8480 shares one launch between adjacent identical checks inside one
attestation build. These tests cover the other half: a suite a CI job
already ran earlier in the same job -- through ``klt signoff --record-run
--`` (its own CLI tests live in ``test_signoff_record_run.py``) or through
an earlier ``--attest`` -- is served from the ledger
(``$KLT_SIGNOFF_ATTEST_LEDGER``) instead of launched again, but only when
klt itself observed the result on a provably unchanged tree. Every other
case re-runs, and nothing here ever changes the envelope. The fail-closed
side (a recorded failure, a damaged entry, a skipped ``local_only``
command) is ``test_signoff_attest_ledger_fail_closed.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff_attest_ledger import LEDGER_ENV

_PINS = {
    "pdk": {"name": "sky130A", "revision": "0fe599b2afb6708d281543108caf8310912f54af"},
    "tools": {"ngspice": "42"},
}


@pytest.fixture(autouse=True)
def _no_ledger_by_default(monkeypatch):
    """Keep the suite hermetic on a host that sets the variable."""
    monkeypatch.delenv(LEDGER_ENV, raising=False)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=test",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _repo(tmp_path) -> Path:
    """A real checkout: every ledger record is bound to its ``HEAD``."""
    repo = tmp_path / "repo"
    (repo / "tb").mkdir(parents=True)
    (repo / "attest").mkdir()
    (repo / "evidence").mkdir()
    (repo / "tb" / "shared.py").write_text("# the one shared implementation\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _ledger(tmp_path, monkeypatch) -> Path:
    ledger = tmp_path / "ledger"
    monkeypatch.setenv(LEDGER_ENV, str(ledger))
    return ledger


def _entries(ledger: Path) -> list[str]:
    if not ledger.exists():
        return []
    return sorted(path.name for path in ledger.iterdir())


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
    exits with ``exit_code``. The trace is the launch count."""
    trace = str(repo / "trace.txt")
    source = (
        f"import sys; open({trace!r}, 'a').write({tag + chr(10)!r}); "
        f"{body}sys.exit({exit_code})"
    )
    return [sys.executable, "-c", source]


def _env_launch(repo: Path, tag: str) -> list[str]:
    """Like :func:`_launch`, but exits with ``$LEDGER_EXIT`` (``0`` unset)."""
    trace = str(repo / "trace.txt")
    source = (
        f"import os, sys; open({trace!r}, 'a').write({tag + chr(10)!r}); "
        "sys.exit(int(os.environ.get('LEDGER_EXIT', '0')))"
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


@contextmanager
def _inside(directory: Path) -> Iterator[None]:
    """Run with ``directory`` as the process cwd, as CI runs a step from the
    checkout: the wrapper resolves the checkout from where it is run."""
    previous = os.getcwd()
    os.chdir(directory)
    try:
        yield
    finally:
        os.chdir(previous)


def _record_run(repo: Path, argv: list[str], *extra) -> int:
    """The wrapper, run from inside ``repo``."""
    with _inside(repo):
        return main(
            ["signoff", "--record-run", "--format", "json", *extra, "--", *argv]
        )


def _timed(argv: list[str], seconds: int | float | None) -> list[dict]:
    """``ac``/``tran`` declaring ``timeout_s`` ``seconds`` (omitted when
    ``None``)."""
    spec = {"argv": argv} if seconds is None else {"argv": argv, "timeout_s": seconds}
    return [{"name": "ac", **spec}, {"name": "tran", **spec}]


def _pair(argv: list[str]) -> list[dict]:
    return _timed(argv, None)


def _committed(
    tmp_path, capsys, declarations: Callable[[Path], list[dict]]
) -> tuple[Path, str, Path]:
    """A minted, committed passing envelope -- minted with the ledger
    variable unset, so the mint itself recorded nothing. Returns
    ``(repo, inventory, out)``."""
    repo = _repo(tmp_path)
    inventory = _inv(repo, declarations(repo))
    out = repo / "evidence" / "item9.json"
    assert _attest(inventory, "-o", str(out)) == 0
    capsys.readouterr()
    return repo, inventory, out


def _checked(inventory: str, out: Path, capsys) -> tuple[int, dict]:
    """``--check`` against ``out``; ``(exit code, live result)``."""
    code = _attest(inventory, "--check", str(out))
    return code, json.loads(capsys.readouterr().out)


def _record_then_check(repo, inventory, out, capsys, argv, *extra) -> tuple[int, dict]:
    """Record ``argv`` through the wrapper, then ``--check``."""
    _clear_trace(repo)
    assert _record_run(repo, argv, *extra) == 0
    capsys.readouterr()
    return _checked(inventory, out, capsys)


def test_unset_variable_is_todays_behaviour(tmp_path, capsys):
    repo = _repo(tmp_path)
    inventory = _inv(repo, _pair(_launch(repo, "x")))
    out = repo / "evidence" / "item9.json"

    assert _attest(inventory, "-o", str(out)) == 0

    minted = json.loads(capsys.readouterr().out)
    assert [(c["name"], c["exit_status"]) for c in _commands(minted)] == [
        ("ac", 0),
        ("tran", 0),
    ]
    assert all(
        "reused" not in c and "ledger_sourced" not in c for c in _commands(minted)
    )
    assert "reused" not in out.read_text()
    assert "ledger_sourced" not in out.read_text()
    assert _trace(repo) == ["x"]  # one launch served the adjacent pair (#8480)


def test_a_recorded_run_is_served_to_a_check_in_a_second_process(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, out = _committed(
        tmp_path, capsys, lambda r: _pair(_launch(r, "x"))
    )
    _clear_trace(repo)
    ledger = _ledger(tmp_path, monkeypatch)
    argv = _launch(repo, "x")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "signoff",
            "--record-run",
            "--format",
            "json",
            "--",
            *argv,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
    )

    assert proc.returncode == 0, proc.stderr
    recorded = json.loads(proc.stdout)
    assert (recorded["status"], recorded["recorded"]) == ("pass", True)
    assert recorded["ledger_entry"]["head"] == _git(repo, "rev-parse", "HEAD")
    entry = recorded["ledger_entry"]["entry"] + ".json"
    assert (_entries(ledger), _trace(repo)) == ([entry], ["x"])

    code, live = _checked(inventory, out, capsys)

    assert code == 0
    assert (live["status"], live["fresh_status"]) == ("match", "pass")
    assert _trace(repo) == ["x"]  # the check launched nothing
    for check in _commands(live["fresh"]):
        assert check["ledger_sourced"] is True
        assert check["reused"] == recorded["ledger_entry"]
        assert "duration_s" not in check  # nothing launched, so no wall time
    assert "reused" not in out.read_text()  # live-result only
    assert "ledger_sourced" not in out.read_text()  # committed file untouched
    assert _entries(ledger) == [entry]  # a hit writes nothing


def test_text_output_marks_a_reused_check(tmp_path, capsys, monkeypatch):
    repo, inventory, _ = _committed(tmp_path, capsys, lambda r: _pair(_launch(r, "x")))
    _ledger(tmp_path, monkeypatch)
    assert _record_run(repo, _launch(repo, "x")) == 0
    capsys.readouterr()

    assert (
        main(["signoff", "--attest", "9", "--inventory", inventory, "--format", "text"])
        == 0
    )

    assert capsys.readouterr().out.count("[reused earlier in this job]") == 2


def test_an_earlier_attest_records_its_launches(tmp_path, capsys, monkeypatch):
    repo, inventory, out = _committed(
        tmp_path, capsys, lambda r: _pair(_launch(r, "x"))
    )
    _ledger(tmp_path, monkeypatch)
    _clear_trace(repo)

    assert _attest(inventory, "-o", str(out)) == 0  # same bytes: nothing rewritten
    assert _trace(repo) == ["x"]  # this launch is what got recorded
    capsys.readouterr()

    code, live = _checked(inventory, out, capsys)

    assert code == 0
    assert _trace(repo) == ["x"]  # served from that record: no second launch
    assert all("reused" in c for c in _commands(live["fresh"]))


def test_a_ledger_inside_the_checkout_is_left_out_of_the_fingerprint(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, out = _committed(
        tmp_path, capsys, lambda r: _pair(_launch(r, "x"))
    )
    monkeypatch.setenv(LEDGER_ENV, str(repo / ".klt-ledger"))  # untracked, inside

    code, live = _record_then_check(repo, inventory, out, capsys, _launch(repo, "x"))

    assert (code, _trace(repo)) == (0, ["x"])
    assert all("reused" in c for c in _commands(live["fresh"]))


def test_a_different_head_runs_again(tmp_path, capsys, monkeypatch):
    repo, inventory, out = _committed(
        tmp_path, capsys, lambda r: _pair(_launch(r, "x"))
    )
    _ledger(tmp_path, monkeypatch)
    _clear_trace(repo)
    assert _record_run(repo, _launch(repo, "x")) == 0
    capsys.readouterr()
    _git(repo, "commit", "-q", "--allow-empty", "-m", "same tree, new commit")

    code, live = _checked(inventory, out, capsys)

    assert (code, live["status"]) == (0, "match")
    assert _trace(repo) == ["x", "x"]  # the record named the earlier HEAD
    assert all("reused" not in c for c in _commands(live["fresh"]))


def test_a_different_argv_runs_again(tmp_path, capsys, monkeypatch):
    repo, inventory, out = _committed(
        tmp_path, capsys, lambda r: [{"name": "ac", "argv": _launch(r, "y")}]
    )
    _ledger(tmp_path, monkeypatch)

    code, live = _record_then_check(repo, inventory, out, capsys, _launch(repo, "x"))

    assert code == 0
    assert _trace(repo) == ["x", "y"]  # the record was another command's
    assert all("reused" not in c for c in _commands(live["fresh"]))


def test_a_different_cwd_runs_again(tmp_path, capsys, monkeypatch):
    repo, inventory, out = _committed(
        tmp_path, capsys, lambda r: _pair(_launch(r, "x"))
    )
    _ledger(tmp_path, monkeypatch)

    code, live = _record_then_check(
        repo, inventory, out, capsys, _launch(repo, "x"), "--cwd", "tb"
    )

    assert code == 0
    assert _trace(repo) == ["x", "x"]  # the checks declare the repository root
    assert all("reused" not in c for c in _commands(live["fresh"]))


def test_a_different_timeout_runs_again(tmp_path, capsys, monkeypatch):
    repo, inventory, out = _committed(
        tmp_path, capsys, lambda r: _timed(_launch(r, "x"), 120)
    )
    _ledger(tmp_path, monkeypatch)

    code, live = _record_then_check(
        repo, inventory, out, capsys, _launch(repo, "x"), "--timeout-s", "60"
    )

    assert code == 0
    assert _trace(repo) == ["x", "x"]
    assert all("reused" not in c for c in _commands(live["fresh"]))


@pytest.mark.parametrize(
    "record_extra, declared",
    [
        pytest.param(["--timeout-s", "1800"], None, id="explicit-default"),
        pytest.param(["--timeout-s", "60"], 60, id="same-integer"),
        pytest.param(["--timeout-s", "60.0"], 60, id="float-spelling"),
    ],
)
def test_the_same_timeout_is_reused(
    tmp_path, capsys, monkeypatch, record_extra, declared
):
    repo, inventory, out = _committed(
        tmp_path, capsys, lambda r: _timed(_launch(r, "x"), declared)
    )
    _ledger(tmp_path, monkeypatch)

    code, live = _record_then_check(
        repo, inventory, out, capsys, _launch(repo, "x"), *record_extra
    )

    assert (code, _trace(repo)) == (0, ["x"])
    assert all("reused" in c for c in _commands(live["fresh"]))


@pytest.mark.parametrize("ignored", [False, True], ids=["untracked", "gitignored"])
def test_a_file_touched_between_record_and_use_runs_again(
    tmp_path, capsys, monkeypatch, ignored
):
    repo, inventory, out = _committed(
        tmp_path, capsys, lambda r: _pair(_launch(r, "x"))
    )
    touched = repo / "tb" / "touched.txt"
    if ignored:
        (repo / ".gitignore").write_text("scratch/\n")
        (repo / "scratch").mkdir()
        touched = repo / "scratch" / "touched.txt"
    touched.write_text("before\n")
    _ledger(tmp_path, monkeypatch)
    _clear_trace(repo)
    assert _record_run(repo, _launch(repo, "x")) == 0
    capsys.readouterr()
    if ignored:
        check = subprocess.run(
            ["git", "-C", str(repo), "check-ignore", "-q", "scratch/touched.txt"],
            check=False,
        )
        assert check.returncode == 0  # invisible to git; the fingerprint must not be
    touched.write_text("after -- rewritten since the record was written\n")

    code, live = _checked(inventory, out, capsys)

    assert code == 0
    assert _trace(repo) == ["x", "x"]
    assert all("reused" not in c for c in _commands(live["fresh"]))


def test_ledger_sourced_results_are_marked_in_minted_envelope_without_check_drift(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    external_trace = tmp_path / "launches.txt"
    argv = [sys.executable, "-c", f"open({str(external_trace)!r}, 'a').write('x\\n')"]
    inventory = _inv(
        repo,
        [
            {"name": "ac", "argv": argv, "timeout_s": 5},
            {"name": "tran", "argv": argv, "timeout_s": 10},
        ],
    )
    out = repo / "evidence" / "item9.json"
    _ledger(tmp_path, monkeypatch)
    assert _record_run(repo, argv, "--timeout-s", "10") == 0
    capsys.readouterr()

    assert _attest(inventory, "-o", str(out)) == 0
    live = json.loads(capsys.readouterr().out)
    assert external_trace.read_text().splitlines() == ["x", "x"]  # wrapper + 5s launch
    written = {c["name"]: c for c in _commands(json.loads(out.read_text()))}
    assert "ledger_sourced" not in written["ac"]
    assert written["tran"]["ledger_sourced"] is True
    assert all("reused" not in c and "duration_s" not in c for c in written.values())
    live_by_name = {c["name"]: c for c in _commands(live)}
    assert "duration_s" in live_by_name["ac"] and "reused" not in live_by_name["ac"]
    assert "reused" in live_by_name["tran"] and "duration_s" not in live_by_name["tran"]

    monkeypatch.delenv(LEDGER_ENV)
    code, checked = _checked(inventory, out, capsys)
    assert (code, checked["status"], checked["fresh_status"]) == (0, "match", "pass")
    assert all("ledger_sourced" not in c for c in _commands(checked["fresh"]))
