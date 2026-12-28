"""``--resolve`` regressions on what it reconciles *against* (issue #5946): an
artifact a branch moved is still that branch's contribution, an unmerged pair
with no ``MERGE_HEAD`` is not quietly rewritten, the pre-check reads input
fields rather than any string, how an outcome was obtained is not a changed
judgment, and no other mode swallows the flags. The fixtures are in
``test_signoff_attest_record_resolve.py``."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import stage
from klayout_tools import signoff_records_guard as guard
from klayout_tools.cli import main
from klayout_tools.signoff_attest_resolve import _named_by
from test_signoff import _OK
from test_signoff_attest_record_format import RECORDS, _check
from test_signoff_attest_record_resolve import (
    _GLOB,
    _LITERAL,
    _adds,
    _artifacts,
    _bytes,
    _commit,
    _envelope,
    _merge,
    _merged,
    _resolve,
    _same_member,
    _settled,
    _settled_inventory,
    _write,
)

_CI = "command:audit:name=ci-run"
_RIGHT = "command:audit:name=right"
_RECORDS = RECORDS.format(item=10)
_ENVELOPE = "evidence/item10.json"
_INVENTORY = "attest/item10.json"

# --- an artifact a branch moved is still its contribution --------------------- #


def _touch(name: str):
    """An edit that renews one member and leaves every audit as it was."""
    return lambda repo: (repo / "covered" / name).write_text(f"new {name}\n")


def _moved_envelope(tmp_path, monkeypatch, left: list[str], right: list[str]):
    """Both branches add commands; ``left`` also renames the envelope."""
    repo, inventory = _merge(
        tmp_path, monkeypatch, _LITERAL, _adds(*left), _adds(*right)
    )
    assert _git(repo, "mv", _ENVELOPE, "evidence/renamed.json").returncode == 0
    _commit(repo, "move the envelope")
    assert _git(repo, "merge", "--no-edit", "right").returncode != 0
    return repo, inventory


def _argv(repo: Path, inventory: str, records: Path, envelope: Path) -> list[str]:
    return [
        "signoff",
        "--attest",
        "10",
        "--inventory",
        inventory,
        "--records",
        str(records),
        "-o",
        str(envelope),
        "--resolve",
        "--format",
        "json",
    ]


@pytest.mark.parametrize("output", ["evidence/renamed.json", "evidence/new.json"])
def test_a_judgment_survives_an_envelope_rename(tmp_path, capsys, monkeypatch, output):
    repo, inventory = _moved_envelope(tmp_path, monkeypatch, ["left"], ["right"])
    _settled_inventory(repo, "left")  # drops right's audit
    stage(repo, _INVENTORY)
    records = repo / _RECORDS
    before = records.read_bytes()
    capsys.readouterr()

    code = main(_argv(repo, inventory, records, repo / output))

    err = json.loads(capsys.readouterr().err)
    assert code == 1
    assert err["error"]["resolve"]["judgments"]["missing"] == [_RIGHT]
    assert records.read_bytes() == before


def test_two_envelopes_of_one_audit_at_a_parent_are_refused(
    tmp_path, capsys, monkeypatch
):
    repo, inventory = _merge(
        tmp_path, monkeypatch, _LITERAL, _touch("b.md"), _touch("c.md")
    )
    copy = repo / "evidence" / "copy.json"
    copy.write_bytes((repo / _ENVELOPE).read_bytes())
    _commit(repo, "a second envelope of this audit")
    assert _git(repo, "merge", "--no-commit", "--no-ff", "right").returncode == 0
    records = repo / _RECORDS
    before = records.read_bytes()
    capsys.readouterr()

    code = main(_argv(repo, inventory, records, repo / "evidence" / "new.json"))

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert code == 1
    assert "cannot tell which one" in message
    assert "'evidence/copy.json'" in message
    assert records.read_bytes() == before


def test_pins_survive_a_records_rename(tmp_path, capsys, monkeypatch):
    """The member both branches changed is still named when one of them moved
    the records file."""
    repo, inventory = _merge(
        tmp_path,
        monkeypatch,
        _LITERAL,
        _settled("left"),
        _settled("right"),
    )
    records, envelope = _artifacts(repo)
    moved = records.with_name("moved.records")
    assert _git(repo, "mv", _RECORDS, str(moved.relative_to(repo))).returncode == 0
    argv = _argv(repo, inventory, moved, envelope)
    assert main([arg for arg in argv if arg != "--resolve"]) == 0
    _commit(repo, "move the records file")
    capsys.readouterr()
    assert _check(10, inventory, envelope, capsys)[0] == 0
    assert _git(repo, "merge", "--no-edit", "right").returncode != 0
    assert _git(repo, "diff", "--name-only", "--diff-filter=U").stdout.splitlines() == [
        "attest/moved.records"
    ]

    code = main(argv)

    err = json.loads(capsys.readouterr().err)
    assert code == 1
    [entry] = err["error"]["resolve"]["members"]["changed_on_both_sides"]
    assert entry["path"] == "covered/a.md"

    assert main([*argv, "--accept-member", "covered/a.md"]) == 0, (
        capsys.readouterr().err
    )
    stage(repo, "attest/moved.records", _ENVELOPE)
    capsys.readouterr()
    assert _check(10, inventory, envelope, capsys)[0] == 0


# --- no MERGE_HEAD, and a caller's GIT_DIR ------------------------------------ #


def test_an_unmerged_pair_without_merge_head_is_refused(tmp_path, capsys, monkeypatch):
    repo, inventory = _merge(
        tmp_path,
        monkeypatch,
        _LITERAL,
        lambda repo: (repo / "covered/a.md").write_text("left\n"),
        lambda repo: (repo / "covered/a.md").write_text("right\n"),
    )
    assert _git(repo, "merge", "--squash", "right").returncode != 0
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    (repo / "covered/a.md").write_text("both\n")
    stage(repo, "covered/a.md")
    before = _bytes(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    assert "no MERGE_HEAD" in err["error"]["message"]
    assert _RECORDS in err["error"]["message"]
    assert _bytes(repo) == before


def test_a_callers_git_dir_does_not_redirect_the_merge_queries(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    other = tmp_path / "other"
    other.mkdir()
    assert _git(other, "init", "-q").returncode == 0
    before = _bytes(repo)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    [entry] = err["error"]["resolve"]["members"]["changed_on_both_sides"]
    assert entry["path"] == "covered/a.md"
    assert _bytes(repo) == before


def test_resolve_expands_globs_from_the_same_checkout_index_as_conflict_detection(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, _ = _merged(
        tmp_path, monkeypatch, _GLOB, _adds("left"), _adds("right")
    )
    _settled_inventory(repo, "left", "right")
    stage(repo, _INVENTORY)
    alternate = tmp_path / "alternate-index"
    shutil.copyfile(repo / ".git" / "index", alternate)
    added = "covered/added-in-resolution.md"
    _write(repo, added, "added during the merge\n")
    stage(repo, added)
    records, envelope = _artifacts(repo)

    with monkeypatch.context() as caller:
        caller.setenv("GIT_INDEX_FILE", str(alternate))
        code, _, err = _resolve(repo, inventory, capsys)

        assert code == 0, err
        assert added in _envelope(repo)["attestation"]["covered"]
        assert _check(10, inventory, envelope, capsys)[0] == 3

    stage(repo, _RECORDS, _ENVELOPE)
    assert _check(10, inventory, envelope, capsys)[0] == 0
    assert added in records.read_text()


# --- the pre-check reads input fields ----------------------------------------- #


@pytest.mark.parametrize("spelling", ["absolute", "flag", "from-cwd"])
def test_a_command_argument_is_compared_as_a_checkout_path(tmp_path, spelling):
    target = str(tmp_path / "audit.txt")
    spec = {
        "absolute": {"argv": ["wc", "-l", target]},
        "flag": {"argv": ["wc", f"--file={target}"]},
        "from-cwd": {"argv": ["wc", "../audit.txt"], "cwd": "sub"},
    }[spelling]

    named = _named_by({"checks": [spec]}, ["audit.txt"], str(tmp_path))

    assert named == ["audit.txt"]


@pytest.mark.parametrize(
    "inventory",
    [
        {"checks": [{"name": "ci-run", "argv": _OK}]},
        {"kind": "ci-run", "description": "ci-run", "spec_rows": ["ci-run"]},
        {"checks": [{"argv": ["ci-run"]}]},  # looked up on PATH
        {"checks": [{"argv": ["sh", "ci-run"], "cwd": "sub"}]},  # sub/ci-run
        {"pins": {"tools": {"klt": "ci-run"}}},
    ],
)
def test_other_text_does_not_hold_up_resolution(tmp_path, inventory):
    assert _named_by(inventory, ["ci-run"], str(tmp_path)) == []


@pytest.mark.parametrize(
    "inventory",
    [
        {"derived": [{"path": "f", "check": {"argv": ["run"]}}]},
        {"derived": [{"path": "o", "check": {"argv": ["sh", "f"]}}]},
        {"testbenches": [{"path": "t", "depends_on": ["f"]}]},
        {"testbenches": [{"path": "t", "cold_start": [{"argv": ["sh", "f"]}]}]},
        {"cold_start": {"argv": ["sh", "f"]}},
        {"report": "f"},
        {"citations": {"row": ["f"]}},
        {"external_records": ["f"]},
        {"metrics": {"tt": {"gain": {"envelope": "f", "field": "x"}}}},
        {"pins": {"pdk": {"name": {"from": "f", "key": "k"}}}},
        {"pins": {"tools": {"klt": {"from": "f", "key": "k"}}}},
    ],
)
def test_every_input_field_holds_up_resolution(tmp_path, inventory):
    assert _named_by(inventory, ["f"], str(tmp_path)) == ["f"]


# --- how an outcome was obtained is not a changed judgment --------------------- #


def test_a_ledger_sourced_rerun_is_compatible_with_a_rewritten_command(
    tmp_path, capsys, monkeypatch
):
    repo, inventory = _merge(
        tmp_path, monkeypatch, _LITERAL, _touch("b.md"), _adds("right")
    )
    path = repo / _ENVELOPE
    document = json.loads(path.read_text())
    document["attestation"]["checks"][0]["ledger_sourced"] = (
        True  # left: a --record-run result
    )
    path.write_text(json.dumps(document, indent=2))
    _commit(repo, "left re-attested from the ledger")
    assert _git(repo, "checkout", "-q", "right").returncode == 0
    rewritten = json.loads(path.read_text())
    [ci] = [c for c in rewritten["attestation"]["checks"] if c["id"] == _CI]
    ci["argv"] = [*_OK, "new"]
    path.write_text(json.dumps(rewritten, indent=2))
    _commit(repo, "right changed ci-run")
    assert _git(repo, "checkout", "-q", "left").returncode == 0
    _git(repo, "merge", "--no-commit", "--no-ff", "right")  # clean or not
    assert (repo / ".git" / "MERGE_HEAD").exists()
    _settled_inventory(repo, "right", ci_argv=[*_OK, "new"])
    stage(repo, _INVENTORY)

    code, _, err = _resolve(repo, inventory, capsys)

    assert code == 0, err
    [ci] = [c for c in _envelope(repo)["attestation"]["checks"] if c["id"] == _CI]
    assert ci["argv"] == [*_OK, "new"]


# --- the flags belong to --attest --records ------------------------------------ #


@pytest.mark.parametrize(
    "mode",
    [
        ["--repin", "--manifest", "manifest.json"],
        ["--diff-reports", "old.json", "new.json"],
        ["--record-run", "--", "true"],
        ["--bound-by", "README.md"],
    ],
    ids=["repin", "diff-reports", "record-run", "bound-by"],
)
@pytest.mark.parametrize(
    "flags", [["--resolve"], ["--accept-member", "a.md"]], ids=["resolve", "accept"]
)
def test_no_other_mode_swallows_the_flags(capsys, mode, flags):
    code = main(["signoff", "--format", "json", *flags, *mode])

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert code == 1
    assert "--resolve/--accept-member only apply to" in message
    assert mode[0] in message


# --- any conflict-marker-size --------------------------------------------------- #


@pytest.mark.parametrize("width", [3, 7, 12])
def test_an_own_conflict_is_recognized_at_any_marker_width(tmp_path, width):
    header = '{"inventory":"i.json"}'
    records = tmp_path / "r"
    records.write_text(
        f"{'<' * width} HEAD\n{header}\n{'|' * width} base\n{'=' * width}\n"
        f"{header}\n{'>' * width} right\n"
    )

    assert guard.ownership_problem(str(records), "i.json", conflicted=True) is None
    assert guard.ownership_problem(str(records), "i.json") is not None
