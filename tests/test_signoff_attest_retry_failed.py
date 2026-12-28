"""``klt signoff --attest ... --retry-failed`` (issue #11132): resume an
attestation from the ledger -- run again what failed, carry what passed.

The ledger's own reuse rules are ``test_signoff_attest_ledger.py`` and
``..._fail_closed.py``. Every command here traces its launches *outside* the
checkout, so one cold start's launch never changes the tree another's record
is bound to.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from klayout_tools import signoff_attest, signoff_attest_ledger
from klayout_tools.cli import main
from klayout_tools.signoff_attest_ledger import LEDGER_ENV
from test_signoff_attest_ledger import (
    _PINS,
    _attest,
    _commands,
    _git,
    _inside,
    _inv,
    _ledger,
    _repo,
)

_BUILD = "1.2.3"


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    """No inherited ledger, and one identifiable klt build -- the checkout
    running this suite may well be dirty, which carries nothing."""
    monkeypatch.delenv(LEDGER_ENV, raising=False)
    _build(monkeypatch, _BUILD)


def _build(monkeypatch, version: str) -> None:
    """The klt build the ledger records and compares."""
    monkeypatch.setattr(signoff_attest_ledger, "build_version", lambda: version)


def _cmd(tmp_path, tag: str) -> list[str]:
    """Traces ``tag``; exits ``5`` while ``tmp_path/fail-<tag>`` exists."""
    source = (
        "import os, sys; "
        f"open({str(tmp_path / 'launches.txt')!r}, 'a').write({tag + chr(10)!r}); "
        f"sys.exit(5 if os.path.exists({str(tmp_path / f'fail-{tag}')!r}) else 0)"
    )
    return [sys.executable, "-c", source]


def _launches(tmp_path) -> list[str]:
    path = tmp_path / "launches.txt"
    tags = path.read_text().split() if path.exists() else []
    path.unlink(missing_ok=True)
    return tags


def _fail(tmp_path, tag: str, on: bool = True) -> None:
    flag = tmp_path / f"fail-{tag}"
    flag.write_text("") if on else flag.unlink()


def _two(tmp_path, repo: Path, **a_extra) -> str:
    """An inventory with cold starts ``a`` and ``b``."""
    return _inv(
        repo,
        [
            {"name": "a", "argv": _cmd(tmp_path, "a"), **a_extra},
            {"name": "b", "argv": _cmd(tmp_path, "b")},
        ],
    )


def _retry(inventory: str, capsys, *extra) -> tuple[int, dict, str]:
    code = _attest(inventory, "--retry-failed", *extra)
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


def _by_name(result: dict) -> dict[str, dict]:
    return {c["name"]: c for c in _commands(result)}


def _entry_for(ledger: Path, tag: str) -> Path:
    [path] = [
        p
        for p in ledger.iterdir()
        if repr(tag + "\n") in json.loads(p.read_text())["argv"][2]
    ]
    return path


@pytest.mark.parametrize("records", [False, True], ids=["classic", "records"])
def test_only_the_failed_cold_start_runs_again_until_it_passes(
    tmp_path, capsys, monkeypatch, records
):
    repo = _repo(tmp_path)
    inventory = _two(tmp_path, repo)
    out = repo / "evidence" / "item9.json"
    ledger = _ledger(tmp_path, monkeypatch)
    _fail(tmp_path, "b")

    args = ["-o", str(out)]
    records_path = repo / "evidence" / "item9.records"
    if records:
        args.extend(["--records", str(records_path)])

    # The same command line serves the first attempt and every later one.
    code, first, _ = _retry(inventory, capsys, *args)
    assert (code, _launches(tmp_path), out.exists()) == (3, ["a", "b"], False)
    assert all("carried" not in c for c in _commands(first))
    recorded_at = json.loads(_entry_for(ledger, "a").read_text())["recorded_at"]

    code, second, _ = _retry(inventory, capsys, *args)
    assert (code, _launches(tmp_path), out.exists()) == (3, ["b"], False)
    assert _by_name(second)["a"]["carried"] == {"recorded_at": recorded_at}

    _fail(tmp_path, "b", on=False)
    code, third, err = _retry(inventory, capsys, *args)

    assert (code, _launches(tmp_path)) == (0, ["b"])
    if records:
        assert json.loads(out.read_text())["attestation"]["record_format"] == 2
        assert records_path.is_file()
    written = _by_name(json.loads(out.read_text()))
    assert written["a"]["carried"] == {"recorded_at": recorded_at}
    assert written["a"]["ledger_sourced"] is True
    assert "carried" not in written["b"] and "ledger_sourced" not in written["b"]
    live = _by_name(third)
    assert live["a"]["reused"]["recorded_at"] == recorded_at
    assert all("launched_again" not in c for c in live.values())
    assert "launching again" not in err

    # A direct --check of the resumed envelope sees no drift from the marks.
    monkeypatch.delenv(LEDGER_ENV)
    if records:
        # The pair --records just wrote is unstaged, and --check names that
        # before it passes the file (issue #11578): stage it, as a user must.
        assert _attest(inventory, "--check", str(out)) == 3
        unstaged = json.loads(capsys.readouterr().out)
        assert [entry["committed"] for entry in unstaged["drift"]] == ["untracked"]
        _launches(tmp_path)
        _git(repo, "add", str(records_path))
    assert _attest(inventory, "--check", str(out)) == 0
    checked = json.loads(capsys.readouterr().out)
    assert (checked["status"], checked["drift"]) == ("match", [])
    assert _launches(tmp_path) == ["a", "b"]


def test_without_the_flag_a_recorded_failure_is_still_replayed(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    inventory = _two(tmp_path, repo)
    _ledger(tmp_path, monkeypatch)
    _fail(tmp_path, "b")
    assert _attest(inventory) == 3
    assert _launches(tmp_path) == ["a", "b"]
    _fail(tmp_path, "b", on=False)
    capsys.readouterr()

    assert _attest(inventory) == 3

    replayed = _by_name(json.loads(capsys.readouterr().out))
    assert _launches(tmp_path) == []
    assert replayed["b"]["exit_status"] == 5
    assert all("carried" not in c for c in replayed.values())


def test_a_first_attempt_with_the_flag_mints_the_same_bytes(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    inventory = _two(tmp_path, repo)
    plain, resumable = tmp_path / "plain.json", tmp_path / "resumable.json"
    assert _attest(inventory, "-o", str(plain)) == 0
    _ledger(tmp_path, monkeypatch)

    assert _attest(inventory, "--retry-failed", "-o", str(resumable)) == 0

    assert resumable.read_bytes() == plain.read_bytes()


@pytest.mark.parametrize("error", ["timeout", "launch_failed"])
def test_a_command_that_never_finished_runs_again(tmp_path, capsys, monkeypatch, error):
    repo = _repo(tmp_path)
    tool, ready = tmp_path / "tool", tmp_path / "ready"
    script = (
        f"#!{sys.executable}\nimport os, time\n"
        f"os.path.exists({str(ready)!r}) or time.sleep(60)\n"
    )

    def install() -> None:
        tool.write_text(script)
        tool.chmod(0o755)

    if error == "timeout":
        install()
    inventory = _inv(repo, [{"name": "a", "argv": [str(tool)], "timeout_s": 5}])
    _ledger(tmp_path, monkeypatch)
    code, first, _ = _retry(inventory, capsys)
    assert (code, _by_name(first)["a"]["error"]) == (3, error)
    ready.write_text("")
    if error == "launch_failed":
        install()

    code, second, _ = _retry(inventory, capsys)

    check = _by_name(second)["a"]
    assert (code, check["exit_status"]) == (0, 0)
    assert "duration_s" in check and "reused" not in check


@pytest.mark.parametrize(
    "recorded, running, reason",
    [
        ("1.2.3", "1.2.4", "klt_build_differs"),
        (None, "1.2.3", "klt_build_unrecorded"),
        ("1.2.4.dev1+gabc.dirty", "1.2.4.dev1+gabc.dirty", "klt_build_unidentified"),
        ("1.2.3.dev0+unknown", "1.2.3.dev0+unknown", "klt_build_unidentified"),
    ],
)
def test_a_pass_from_another_or_unknown_klt_build_is_not_carried(
    tmp_path, capsys, monkeypatch, recorded, running, reason
):
    repo = _repo(tmp_path)
    inventory = _inv(repo, [{"name": "a", "argv": _cmd(tmp_path, "a")}])
    ledger = _ledger(tmp_path, monkeypatch)
    _build(monkeypatch, recorded or running)
    assert _attest(inventory) == 0
    path = _entry_for(ledger, "a")
    entry = json.loads(path.read_text())
    if recorded is None:
        del entry["klt_version"]
        path.write_text(json.dumps(entry))
    _build(monkeypatch, running)
    _launches(tmp_path)
    capsys.readouterr()

    code, result, err = _retry(inventory, capsys)

    check = _by_name(result)["a"]
    assert (code, _launches(tmp_path)) == (0, ["a"])
    assert check["launched_again"] == {
        "reason": reason,
        "recorded_at": entry["recorded_at"],
    }
    assert "carried" not in check and "ledger_sourced" not in check
    assert f"launching again, earlier pass not carried ({reason})" in err


def _rewrite_bound_file(repo: Path) -> None:
    (repo / "tb" / "shared.py").write_text("# rewritten since the record\n")


def _move_head(repo: Path) -> None:
    _git(repo, "commit", "-q", "--allow-empty", "-m", "moved")


@pytest.mark.parametrize(
    "change, reason",
    [(_rewrite_bound_file, "tree_changed"), (_move_head, "head_changed")],
)
def test_a_changed_checkout_launches_and_says_why(
    tmp_path, capsys, monkeypatch, change, reason
):
    repo = _repo(tmp_path)
    inventory = _two(tmp_path, repo)
    _ledger(tmp_path, monkeypatch)
    assert _attest(inventory) == 0
    _launches(tmp_path)
    capsys.readouterr()
    change(repo)

    code, result, _ = _retry(inventory, capsys)

    assert (code, _launches(tmp_path)) == (0, ["a", "b"])
    for check in _commands(result):
        assert check["launched_again"]["reason"] == reason
        assert "carried" not in check


def test_a_newer_failure_is_not_reported_as_a_passed_over_pass(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    inventory = _inv(repo, [{"name": "a", "argv": _cmd(tmp_path, "a")}])
    _ledger(tmp_path, monkeypatch)
    assert _attest(inventory) == 0  # passed at the first HEAD
    _move_head(repo)
    _fail(tmp_path, "a")
    assert _attest(inventory) == 3  # failed at this one
    _launches(tmp_path)
    capsys.readouterr()
    _rewrite_bound_file(repo)

    code, result, err = _retry(inventory, capsys)

    assert (code, _launches(tmp_path)) == (3, ["a"])
    assert "launched_again" not in _by_name(result)["a"]
    assert "launching again" not in err


def _rewrite_unseen(inventory: str, old: str, new: str) -> None:
    """Edit the inventory keeping its size and mtime, so the tree fingerprint
    cannot be what refuses a record."""
    path = Path(inventory)
    stat, text = path.stat(), path.read_text()
    path.write_text(text.replace(old, new))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert path.stat().st_size == stat.st_size and path.read_text() != text


@pytest.mark.parametrize(
    "old, new, launched, reason",
    [
        ('"timeout_s": 60', '"timeout_s": 61', "a", "timeout_changed"),
        # Another argv: nothing recorded was passed over. The tag as the
        # inventory spells it, inside a JSON string.
        (json.dumps(repr("a\n"))[1:-1], json.dumps(repr("c\n"))[1:-1], "c", None),
    ],
)
def test_a_changed_budget_or_argv_alone_launches_that_command(
    tmp_path, capsys, monkeypatch, old, new, launched, reason
):
    repo = _repo(tmp_path)
    inventory = _two(tmp_path, repo, timeout_s=60)
    _ledger(tmp_path, monkeypatch)
    assert _attest(inventory) == 0
    _launches(tmp_path)
    capsys.readouterr()
    _rewrite_unseen(inventory, old, new)

    code, result, _ = _retry(inventory, capsys)

    assert (code, _launches(tmp_path)) == (0, [launched])
    checks = _by_name(result)
    assert "carried" in checks["b"] and "carried" not in checks["a"]
    assert checks["a"].get("launched_again", {}).get("reason") == reason


def test_pin_checks_are_resolved_fresh_on_the_resumed_run(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    inventory = _two(tmp_path, repo)
    document = json.loads(Path(inventory).read_text())
    document["pins"] = {**_PINS, "tools": {"klt": "7.0.0"}}
    Path(inventory).write_text(json.dumps(document))
    monkeypatch.setattr(signoff_attest, "build_version", lambda: "7.0.0")
    _ledger(tmp_path, monkeypatch)
    _fail(tmp_path, "b")
    assert _retry(inventory, capsys)[0] == 3
    _fail(tmp_path, "b", on=False)
    _launches(tmp_path)
    monkeypatch.setattr(signoff_attest, "build_version", lambda: "8.0.0")

    code, result, _ = _retry(inventory, capsys)

    assert (code, _launches(tmp_path)) == (3, ["b"])  # `a` carried, pin not
    [pin] = [
        c
        for c in result["attestation"]["checks"]
        if c["check"] == "pin" and c["role"] == "tool_version"
    ]
    assert (pin["passed"], pin["running"]) == (False, "8.0.0")


def test_a_failure_from_this_invocation_is_not_retried_within_it(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    inventory = _inv(
        repo,
        [
            {"name": "1", "argv": _cmd(tmp_path, "b")},
            {"name": "2", "argv": _cmd(tmp_path, "a")},
            {"name": "3", "argv": _cmd(tmp_path, "b")},
        ],
    )
    _ledger(tmp_path, monkeypatch)
    _fail(tmp_path, "b")

    code, result, _ = _retry(inventory, capsys)

    assert (code, _launches(tmp_path)) == (3, ["b", "a"])
    repeated = _by_name(result)["3"]
    assert repeated["exit_status"] == 5
    assert "carried" not in repeated


def test_text_output_marks_carried_and_repeated_checks(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    inventory = _two(tmp_path, repo)
    ledger = _ledger(tmp_path, monkeypatch)
    assert _attest(inventory) == 0
    path = _entry_for(ledger, "b")
    path.write_text(json.dumps({**json.loads(path.read_text()), "klt_version": "0"}))
    capsys.readouterr()

    assert (
        main(
            ["signoff", "--attest", "9", "--inventory", inventory]
            + ["--retry-failed", "--format", "text"]
        )
        == 0
    )

    text = capsys.readouterr().out
    assert text.count("[carried, recorded ") == 1
    assert "[launched again, earlier pass not carried: klt_build_differs]" in text


@pytest.mark.parametrize(
    "extra, ledger_set, message",
    [
        (["--check", "evidence/item9.json"], True, "cannot be combined with --check"),
        ([], False, f"requires ${LEDGER_ENV}"),
    ],
)
def test_the_flag_is_refused(tmp_path, capsys, monkeypatch, extra, ledger_set, message):
    repo = _repo(tmp_path)
    inventory = _two(tmp_path, repo)
    if ledger_set:
        _ledger(tmp_path, monkeypatch)

    assert _attest(inventory, "--retry-failed", *extra) == 1

    assert message in capsys.readouterr().err
    assert _launches(tmp_path) == []


@pytest.mark.parametrize(
    "argv",
    [
        ["--manifest", "m.json"],
        ["--record-run", "--", "true"],
        ["--bound-by", "tb/shared.py"],
        ["--diff-reports", "a.json", "b.json"],
        ["--repin", "--manifest", "m.json"],
    ],
)
def test_the_flag_is_refused_without_attest(tmp_path, capsys, argv):
    with _inside(_repo(tmp_path)):
        code = main(["signoff", "--retry-failed", *argv])

    assert code != 0
    assert "--retry-failed" in capsys.readouterr().err
