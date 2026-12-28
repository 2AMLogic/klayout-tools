"""The ledger fails closed: a recorded failure, a damaged entry, a skipped
``local_only`` command (issue #8481).

Companion to ``test_signoff_attest_ledger.py``, which covers a served
result and the identity that refuses one. Here the ledger holds -- or
pretends to hold -- something that must never turn into a pass: a failure
klt observed earlier, an entry that is no longer a well-formed record, or a
command ``--check`` skips. Each case either fails the check exactly as a
launch would have, or launches the command.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from klayout_tools import signoff_attest_command as attest_command
from klayout_tools.cli import main
from klayout_tools.signoff_attest import build_attestation, render_envelope
from klayout_tools.signoff_attest_ledger import LEDGER_ENV, _outcome
from test_signoff_attest_command_dedupe import _arm, _divider
from test_signoff_attest_ledger import (
    _attest,
    _clear_trace,
    _commands,
    _entries,
    _env_launch,
    _inv,
    _launch,
    _ledger,
    _pair,
    _record_run,
    _repo,
    _timed,
    _trace,
)

_SLOW = [sys.executable, "-c", "import time; time.sleep(30)"]
_MISSING = ["klt-no-such-binary-for-issue-8481"]


def _checked(inventory: str, out, capsys) -> tuple[int, dict]:
    """``--check`` against ``out``; ``(exit code, live result)``."""
    code = _attest(inventory, "--check", str(out))
    return code, json.loads(capsys.readouterr().out)


def _failing_envelope(inventory: str, out) -> None:
    """Commit the envelope a mint of ``inventory`` produces -- a failing one
    -- with the ledger variable unset, so nothing is recorded."""
    out.write_text(render_envelope(build_attestation(9, inventory)))


def _failing_record(tmp_path, capsys, monkeypatch) -> tuple:
    """A committed passing envelope for a command whose *recorded* result is
    a failure: the ledger holds a failure for the exact identity the check
    names, so any reuse would fail the check. Returns ``(repo, inventory,
    out, entry)``."""
    repo = _repo(tmp_path)
    inventory = _inv(repo, _pair(_env_launch(repo, "x")))
    out = repo / "evidence" / "item9.json"
    assert _attest(inventory, "-o", str(out)) == 0
    capsys.readouterr()
    ledger = _ledger(tmp_path, monkeypatch)
    monkeypatch.setenv("LEDGER_EXIT", "7")
    assert _record_run(repo, _env_launch(repo, "x")) == 3
    capsys.readouterr()
    monkeypatch.setenv("LEDGER_EXIT", "0")
    [entry] = list(ledger.iterdir())
    # The ledger fingerprints the trace along with the rest of the checkout.
    return repo, inventory, out, entry


def _rekeyed(text: str, **changes) -> str:
    return json.dumps({**json.loads(text), **changes})


#: Ways a ledger entry can stop being a trustworthy record. Each must fall
#: through to a launch, never to a result read from the broken entry.
_DAMAGES = [
    pytest.param(lambda text: text[: len(text) // 2], id="truncated"),
    pytest.param(lambda text: "", id="empty"),
    pytest.param(lambda text: "not json at all", id="not-json"),
    pytest.param(lambda text: "[]", id="list"),
    pytest.param(lambda text: _rekeyed(text, schema_version=2), id="schema"),
    pytest.param(lambda text: _rekeyed(text, schema_version=True), id="schema-bool"),
    pytest.param(lambda text: _rekeyed(text, kind="other"), id="kind"),
    pytest.param(lambda text: _rekeyed(text, head="0" * 40), id="head"),
    pytest.param(lambda text: _rekeyed(text, argv=["echo", "other"]), id="argv"),
    pytest.param(lambda text: _rekeyed(text, cwd="tb"), id="cwd"),
    pytest.param(lambda text: _rekeyed(text, timeout_s=60), id="timeout"),
    pytest.param(lambda text: _rekeyed(text, timeout_s=10**310), id="timeout-range"),
    pytest.param(lambda text: _rekeyed(text, tree="0" * 64), id="tree"),
    pytest.param(lambda text: _rekeyed(text, exit_status="0"), id="exit-type"),
    pytest.param(
        lambda text: _rekeyed(text, exit_status=None, error=None), id="no-outcome"
    ),
    pytest.param(
        lambda text: _rekeyed(text, exit_status=0, error="timeout"), id="mixed"
    ),
    pytest.param(lambda text: _rekeyed(text, output_tail=7), id="tail-type"),
    pytest.param(
        lambda text: json.dumps(
            {k: v for k, v in json.loads(text).items() if k != "recorded_at"}
        ),
        id="no-time",
    ),
    pytest.param(
        lambda text: json.dumps(
            {k: v for k, v in json.loads(text).items() if k != "error"}
        ),
        id="no-error-key",
    ),
    pytest.param(
        lambda text: json.dumps(
            {
                **{k: v for k, v in json.loads(text).items() if k != "exit_status"},
                "error": "timeout",
            }
        ),
        id="no-exit-status-key",
    ),
]


@pytest.mark.parametrize(
    "lower_r, last_volts, code, fresh_status",
    [(1000, "0.500000", 0, "pass"), (900, "0.473684", 3, "fail")],
    ids=["1kohm", "900ohm"],
)
def test_a_gitignored_rewrite_between_identical_measurements_runs_the_last_one(
    tmp_path, capsys, monkeypatch, lower_r, last_volts, code, fresh_status
):
    """The #8480 regression, across processes: the deck the middle command
    rewrites is invisible to git, and the record ``a_measure`` wrote is for
    the tree *before* that rewrite -- so ``c_measure`` must launch."""
    repo = _repo(tmp_path)
    inventory = _divider(repo, ".")
    (repo / ".gitignore").write_text("work/\n")
    out = repo / "evidence" / "item9.json"
    _arm(repo, 1000)
    assert _attest(inventory, "-o", str(out)) == 0  # minted with the 1 kohm deck
    capsys.readouterr()
    _arm(repo, lower_r)
    _clear_trace(repo)
    _ledger(tmp_path, monkeypatch)
    ignored = subprocess.run(
        ["git", "-C", str(repo), "check-ignore", "-q", "work/deck.txt"], check=False
    )
    assert ignored.returncode == 0

    assert _attest(inventory, "--check", str(out)) == code

    live = json.loads(capsys.readouterr().out)
    assert live["fresh_status"] == fresh_status
    assert _trace(repo) == [
        "measure 0.500000",
        f"generate R2={lower_r}",
        f"measure {last_volts}",
    ]
    last = next(c for c in _commands(live["fresh"]) if c["name"] == "c_measure")
    assert last["passed"] is (fresh_status == "pass")
    assert all("reused" not in c for c in _commands(live["fresh"]))


def test_a_recorded_failure_fails_every_check_that_reuses_it(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    boom = _launch(repo, "boom", "print('BOOM-7'); ", exit_code=7)
    inventory = _inv(repo, _pair(boom))
    out = repo / "evidence" / "item9.json"
    _failing_envelope(inventory, out)
    capsys.readouterr()
    ledger = _ledger(tmp_path, monkeypatch)
    _clear_trace(repo)
    assert _record_run(repo, boom) == 3
    recorded = json.loads(capsys.readouterr().out)["ledger_entry"]

    assert _attest(inventory, "--check", str(out)) == 3

    live = json.loads(capsys.readouterr().out)
    assert (live["status"], live["fresh_status"]) == ("match", "fail")
    assert _trace(repo) == ["boom"]  # the wrapper's launch is the only one
    assert [
        (c["exit_status"], c["output_tail"], c["reused"])
        for c in _commands(live["fresh"])
    ] == [(7, "BOOM-7", recorded)] * 2
    assert all("duration_s" not in c for c in _commands(live["fresh"]))
    assert _entries(ledger) == [recorded["entry"] + ".json"]  # a hit writes nothing


@pytest.mark.parametrize(
    "argv, error, seconds",
    [
        pytest.param(_SLOW, "timeout", 0.5, id="timeout"),
        pytest.param(_MISSING, "launch_failed", None, id="launch-failed"),
    ],
)
def test_a_recorded_timeout_or_launch_failure_is_served_as_that(
    tmp_path, capsys, monkeypatch, argv, error, seconds
):
    repo = _repo(tmp_path)
    inventory = _inv(repo, _timed(argv, seconds))
    out = repo / "evidence" / "item9.json"
    _failing_envelope(inventory, out)  # took the 0.5 s once, ledger unset
    capsys.readouterr()
    ledger = _ledger(tmp_path, monkeypatch)
    extra = [] if seconds is None else ["--timeout-s", str(seconds)]
    assert _record_run(repo, argv, *extra) == 3
    capsys.readouterr()

    assert _attest(inventory, "--check", str(out)) == 3

    live = json.loads(capsys.readouterr().out)
    assert (live["status"], live["fresh_status"]) == ("match", "fail")
    for check in _commands(live["fresh"]):
        assert (check["exit_status"], check["error"], check["passed"]) == (
            None,
            error,
            False,
        )
        assert "reused" in check and "duration_s" not in check
    assert len(_entries(ledger)) == 1  # served, not re-recorded


def test_undamaged_entry_reuses_the_recorded_failure(tmp_path, capsys, monkeypatch):
    repo, inventory, out, _entry = _failing_record(tmp_path, capsys, monkeypatch)
    before = _trace(repo)

    code, live = _checked(inventory, out, capsys)

    assert (code, live["fresh_status"]) == (3, "fail")
    assert _trace(repo) == before
    assert [check["exit_status"] for check in _commands(live["fresh"])] == [7, 7]
    assert all("reused" in check for check in _commands(live["fresh"]))


@pytest.mark.parametrize("damage", _DAMAGES)
def test_a_damaged_entry_means_rerun_never_a_pass(
    tmp_path, capsys, monkeypatch, damage
):
    """The ledger holds a *failure* for this exact command; any damage to the
    entry must fall through to a launch (whose own verdict stands), never to
    a result read from the broken record."""
    repo, inventory, out, entry = _failing_record(tmp_path, capsys, monkeypatch)
    before = _trace(repo)
    entry.write_text(damage(entry.read_text()))

    code, live = _checked(inventory, out, capsys)

    assert (code, live["fresh_status"]) == (0, "pass")
    assert _trace(repo) == [*before, "x"]
    assert all("reused" not in c for c in _commands(live["fresh"]))


def test_an_unreadable_entry_means_rerun(tmp_path, capsys, monkeypatch):
    repo, inventory, out, entry = _failing_record(tmp_path, capsys, monkeypatch)
    before = _trace(repo)
    entry.unlink()
    entry.mkdir()  # nothing can read an entry here

    code, live = _checked(inventory, out, capsys)

    assert (code, _trace(repo)) == (0, [*before, "x"])
    assert all("reused" not in c for c in _commands(live["fresh"]))


def test_a_skipped_local_only_command_neither_reads_nor_writes_the_ledger(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    x = _env_launch(repo, "x")
    y = _launch(repo, "y")
    inventory = _inv(
        repo,
        [{"name": "ac", "argv": x, "local_only": True}, {"name": "tran", "argv": y}],
    )
    out = repo / "evidence" / "item9.json"
    assert _attest(inventory, "-o", str(out)) == 0  # minted: ac ran and passed
    capsys.readouterr()
    ledger = _ledger(tmp_path, monkeypatch)
    monkeypatch.setenv("LEDGER_EXIT", "7")
    assert _record_run(repo, x) == 3  # a recorded failure for the command --check skips
    capsys.readouterr()
    monkeypatch.setenv("LEDGER_EXIT", "0")
    [ac_entry] = list(ledger.iterdir())
    before = ac_entry.read_bytes()
    _clear_trace(repo)

    code, live = _checked(inventory, out, capsys)

    assert code == 0
    assert _trace(repo) == ["y"]  # tran launched; ac never did
    [skipped] = live["skipped_checks"]
    assert (skipped["name"], skipped["passed"], "reused" in skipped) == (
        "ac",
        True,
        False,
    )
    assert ac_entry.read_bytes() == before  # neither read nor rewritten
    assert len(_entries(ledger)) == 2  # only tran's launch was recorded


def test_candidate_audit_stays_outside_the_run_ledger(tmp_path, monkeypatch):
    from unittest.mock import Mock

    consult = Mock(wraps=attest_command.ledger.consult)
    record = Mock(wraps=attest_command.ledger.record)
    monkeypatch.setattr(attest_command.ledger, "consult", consult)
    monkeypatch.setattr(attest_command.ledger, "record", record)
    _ledger(tmp_path, monkeypatch)
    spec = {"argv": [sys.executable, "-c", "pass"], "cwd": ".", "takes_candidate": True}
    assert attest_command._run_command(str(tmp_path), spec) == (0, None)
    consult.assert_not_called()
    record.assert_not_called()


def test_incomplete_outcome_dicts_are_rejected():
    assert _outcome({"exit_status": 7}) is None
    assert _outcome({"error": "timeout"}) is None


@pytest.mark.parametrize("change", ["chmod-exec", "empty-dir"])
def test_permission_change_and_empty_directory_invalidate_cached_result(
    tmp_path, capsys, monkeypatch, change
):
    repo = _repo(tmp_path)
    argv = _launch(repo, "x")
    inventory = _inv(repo, _pair(argv))
    out = repo / "evidence" / "item9.json"
    assert _attest(inventory, "-o", str(out)) == 0
    capsys.readouterr()
    monkeypatch.setenv(LEDGER_ENV, str(repo / "cache" / ".klt-ledger"))
    _clear_trace(repo)
    assert _record_run(repo, argv) == 0
    capsys.readouterr()
    if change == "chmod-exec":
        target = repo / "tb" / "shared.py"
        target.chmod(target.stat().st_mode | 0o111)
    else:
        (repo / "empty_dir").mkdir()

    code, live = _checked(inventory, out, capsys)

    assert (code, live["status"], live["fresh_status"]) == (0, "match", "pass")
    assert _trace(repo) == ["x", "x"]
    assert all(
        "reused" not in c and "ledger_sourced" not in c
        for c in _commands(live["fresh"])
    )


def test_nested_ledger_writes_do_not_invalidate_cached_result(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    external_trace = tmp_path / "launches.txt"
    argv = [sys.executable, "-c", f"open({str(external_trace)!r}, 'a').write('x\\n')"]
    other = [sys.executable, "-c", "pass"]
    inventory = _inv(repo, _pair(argv))
    out = repo / "evidence" / "item9.json"
    assert _attest(inventory, "-o", str(out)) == 0
    capsys.readouterr()
    monkeypatch.setenv(LEDGER_ENV, str(repo / "cache" / ".klt-ledger"))
    external_trace.unlink(missing_ok=True)
    assert _record_run(repo, argv) == 0
    capsys.readouterr()
    # Writing another record inside the nested ledger must not invalidate x.
    assert _record_run(repo, other, "--timeout-s", "10") == 0
    capsys.readouterr()

    code, live = _checked(inventory, out, capsys)

    assert (code, live["status"], live["fresh_status"]) == (0, "match", "pass")
    assert external_trace.read_text().splitlines() == ["x"]
    assert all(
        "reused" in c and c.get("ledger_sourced") is True
        for c in _commands(live["fresh"])
    )


@pytest.mark.parametrize(
    "order",
    [[("ac", 5), ("tran", 10)], [("ac", 10), ("tran", 5)]],
    ids=["launch-then-reuse", "reuse-then-launch"],
)
def test_mixed_reused_and_launched_checks_sharing_argv_keep_distinct_evidence(
    tmp_path, capsys, monkeypatch, order
):
    repo = _repo(tmp_path)
    external_trace = tmp_path / "launches.txt"
    argv = [
        sys.executable,
        "-c",
        f"open({str(external_trace)!r}, 'a').write('run\\n')",
    ]
    inventory = _inv(
        repo,
        [{"name": name, "argv": argv, "timeout_s": secs} for name, secs in order],
    )
    out = repo / "evidence" / "item9.json"
    assert _attest(inventory, "-o", str(out)) == 0
    capsys.readouterr()
    committed_bytes = out.read_bytes()
    _ledger(tmp_path, monkeypatch)
    assert _record_run(repo, argv, "--timeout-s", "10") == 0
    capsys.readouterr()
    before = len(external_trace.read_text().splitlines())

    code, live = _checked(inventory, out, capsys)

    assert (code, live["status"], live["fresh_status"]) == (0, "match", "pass")
    assert len(external_trace.read_text().splitlines()) == before + 1
    assert out.read_bytes() == committed_bytes
    by_timeout = {secs: name for name, secs in order}
    checks = {c["name"]: c for c in _commands(live["fresh"])}
    launched = checks[by_timeout[5]]
    reused = checks[by_timeout[10]]
    assert "duration_s" in launched and "reused" not in launched
    assert "ledger_sourced" not in launched
    assert "reused" in reused and reused["ledger_sourced"] is True
    assert "duration_s" not in reused


def test_nonadjacent_identical_checks_preserve_distinct_reuse_and_launch_evidence(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    external_trace = tmp_path / "launches.txt"
    same = [
        sys.executable,
        "-c",
        f"open({str(external_trace)!r}, 'a').write('same\\n')",
    ]
    mutate = [
        sys.executable,
        "-c",
        f"open({str(repo / 'mutated.txt')!r}, 'a').write('m\\n')",
    ]
    inventory = _inv(
        repo,
        [
            {"name": "a_first", "argv": same, "timeout_s": 10},
            {"name": "b_mutate", "argv": mutate},
            {"name": "c_last", "argv": same, "timeout_s": 10},
        ],
    )
    ledger = _ledger(tmp_path, monkeypatch)
    assert _record_run(repo, same, "--timeout-s", "10") == 0
    capsys.readouterr()

    assert _attest(inventory) == 0
    live = json.loads(capsys.readouterr().out)
    checks = {c["name"]: c for c in _commands(live)}
    assert "reused" in checks["a_first"] and checks["a_first"]["ledger_sourced"] is True
    assert "duration_s" not in checks["a_first"]
    assert "duration_s" in checks["b_mutate"] and "reused" not in checks["b_mutate"]
    assert "duration_s" in checks["c_last"] and "reused" not in checks["c_last"]
    assert "ledger_sourced" not in checks["c_last"]
    assert external_trace.read_text().splitlines() == ["same", "same"]

    # Text rendering preserves the same per-occurrence distinction.
    for path in ledger.iterdir():
        path.unlink()
    assert _record_run(repo, same, "--timeout-s", "10") == 0
    capsys.readouterr()
    assert (
        main(["signoff", "--attest", "9", "--inventory", inventory, "--format", "text"])
        == 0
    )
    lines = {
        line.split(":", 1)[0]: line
        for line in capsys.readouterr().out.splitlines()
        if "cold_start " in line
    }
    assert "[reused earlier in this job]" in lines["[PASS] cold_start a_first"]
    assert ") in " not in lines["[PASS] cold_start a_first"]
    assert "[reused earlier in this job]" not in lines["[PASS] cold_start c_last"]
    assert ") in " in lines["[PASS] cold_start c_last"]
