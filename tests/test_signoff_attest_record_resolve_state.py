"""Resolve against the same merge and checkout that the audit actually ran in."""

from __future__ import annotations

import gzip
import json
import shutil
import sys
from pathlib import Path

import pytest

from helpers.signoff_record_git import commit_all, git, merge_conflicting
from klayout_tools import signoff_publish
from klayout_tools.cli import main
from test_signoff_attest_ledger import _record_run
from test_signoff_attest_record_format import _check
from test_signoff_attest_record_resolve import (
    _GLOB,
    _LITERAL,
    _artifacts,
    _both,
    _bytes,
    _envelope,
    _merge,
    _merged,
    _resolve,
    _same_member,
    _settled,
)
from test_signoff_attest_record_resolve_parents import _argv


def _ci_command(argv: list[str]):
    def edit(repo: Path) -> None:
        inventory = repo / "attest/item10.json"
        doc = json.loads(inventory.read_bytes())
        doc["checks"][0]["argv"] = argv
        inventory.write_text(json.dumps(doc, indent=2))

    return edit


def test_aborting_a_merge_during_a_declared_check_keeps_the_restored_pair(
    tmp_path, monkeypatch, capsys
):
    edit = _ci_command(
        [
            sys.executable,
            "-c",
            "import os, subprocess\n"
            "if os.environ.get('ABORT_TEST_MERGE'):\n"
            "    subprocess.run(['git', 'merge', '--abort'], check=True)",
        ]
    )
    repo, inventory, _ = _same_member(tmp_path, monkeypatch, left=edit, right=edit)
    records, envelope = _artifacts(repo)
    restored = tuple(
        git(repo, "show", f"HEAD:{p.relative_to(repo)}").stdout.encode()
        for p in (records, envelope)
    )

    with monkeypatch.context() as during:
        during.setenv("ABORT_TEST_MERGE", "1")
        code, _, err = _resolve(repo, inventory, capsys)

    assert not (repo / ".git/MERGE_HEAD").exists()
    assert code == 1
    assert "merge changed" in err["error"]["message"]
    assert _bytes(repo) == restored
    assert _check(10, inventory, envelope, capsys)[0] == 0


@pytest.mark.parametrize(
    "replacement",
    [None, "other", "right"],
    ids=["aborted", "new-parents", "same-parents"],
)
def test_merge_identity_is_checked_again_at_publication(
    tmp_path, monkeypatch, capsys, replacement
):
    repo, inventory = _merge(
        tmp_path, monkeypatch, _LITERAL, _settled("left"), _settled("right")
    )
    assert git(repo, "checkout", "-qb", "other", "right").returncode == 0
    assert (
        git(repo, "commit", "--allow-empty", "-qm", "another merge parent").returncode
        == 0
    )
    assert git(repo, "checkout", "-q", "left").returncode == 0
    merge_conflicting(repo, "right")
    original = signoff_publish.lock_publication_directories
    restored = []

    def abort_before_lock(files, artifacts):
        assert git(repo, "merge", "--abort").returncode == 0
        if replacement:
            merge_conflicting(repo, replacement)
        restored.extend(_bytes(repo))
        original(files, artifacts)

    monkeypatch.setattr(
        signoff_publish, "lock_publication_directories", abort_before_lock
    )

    code, _, err = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 1
    assert "merge changed" in err["error"]["message"]
    assert _bytes(repo) == tuple(restored)


def test_a_concurrent_git_writer_keeps_its_index_lock(tmp_path, monkeypatch, capsys):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    lock = repo / ".git/index.lock"
    lock.write_bytes(b"another git process")
    before = _bytes(repo)

    code, _, err = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 1
    assert "Git index is locked" in err["error"]["message"]
    assert _bytes(repo) == before
    assert lock.read_bytes() == b"another git process"


def test_staging_a_glob_match_during_a_check_requires_a_retry(
    tmp_path, monkeypatch, capsys
):
    edit = _ci_command(
        [
            sys.executable,
            "-c",
            "import os, subprocess\n"
            "if os.environ.get('STAGE_EXTRA'):\n"
            "    subprocess.run(['git', 'add', 'covered/extra.md'], check=True)",
        ]
    )
    repo, inventory, _ = _merged(
        tmp_path,
        monkeypatch,
        _GLOB,
        _both(_settled("left"), edit),
        _both(_settled("right"), edit),
    )
    extra = "covered/extra.md"
    (repo / extra).write_text("new member\n")
    before = _bytes(repo)
    with monkeypatch.context() as during:
        during.setenv("STAGE_EXTRA", "1")
        code, _, err = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 1
    assert "index changed" in err["error"]["message"]
    assert _bytes(repo) == before
    code, _, err = _resolve(repo, inventory, capsys, "covered/a.md")
    assert code == 0, err
    assert extra in _envelope(repo)["attestation"]["covered"]
    assert _check(10, inventory, _artifacts(repo)[1], capsys)[0] == 0


def test_index_is_rechecked_under_the_publication_lock(tmp_path, monkeypatch, capsys):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    before = _bytes(repo)
    original = signoff_publish._stage_changes

    def change_index(files, artifacts):
        staged = original(files, artifacts)
        assert git(repo, "rm", "--cached", "--", "LICENSE").returncode == 0
        return staged

    monkeypatch.setattr(signoff_publish, "_stage_changes", change_index)
    code, _, err = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 1
    assert "index changed" in err["error"]["message"]
    assert _bytes(repo) == before
    assert not (repo / ".git/index.lock").exists()


def test_publication_holds_the_index_until_the_pair_is_replaced(
    tmp_path, monkeypatch, capsys
):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    records, envelope = _artifacts(repo)
    replace = signoff_publish.os.replace
    attempts = []

    def try_abort(source, destination):
        if destination in (records, envelope):
            attempts.append(git(repo, "merge", "--abort"))
        return replace(source, destination)

    monkeypatch.setattr(signoff_publish.os, "replace", try_abort)
    code, _, err = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 0, err
    assert attempts and all(
        p.returncode != 0 and "index.lock" in p.stderr for p in attempts
    )
    assert _check(10, inventory, envelope, capsys)[0] == 0
    assert git(repo, "merge", "--abort").returncode == 0
    assert _check(10, inventory, envelope, capsys)[0] == 0


def test_declared_git_check_uses_checkout_index_only_during_resolution(
    tmp_path, monkeypatch, capsys
):
    edit = _ci_command(["git", "ls-files", "--error-unmatch", "--", "LICENSE"])
    repo, inventory, _ = _same_member(tmp_path, monkeypatch, left=edit, right=edit)
    alternate = tmp_path / "saved-index"
    shutil.copyfile(repo / ".git/index", alternate)
    assert git(repo, "rm", "--cached", "--", "LICENSE").returncode == 0
    before = _bytes(repo)
    monkeypatch.setenv("GIT_INDEX_FILE", str(alternate))

    code, result, _ = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 3
    assert result["status"] == "fail"
    assert _bytes(repo) == before
    _, ordinary = _check(10, inventory, _artifacts(repo)[1], capsys)
    assert ordinary["fresh_status"] == "pass"


def test_resolution_cannot_replay_or_replace_an_alternate_index_result(
    tmp_path, monkeypatch, capsys
):
    argv = ["git", "ls-files", "--error-unmatch", "--", "LICENSE"]
    edit = _ci_command(argv)
    repo, inventory, _ = _same_member(tmp_path, monkeypatch, left=edit, right=edit)
    alternate = tmp_path / "saved-index"
    shutil.copyfile(repo / ".git/index", alternate)
    assert git(repo, "rm", "--cached", "--", "LICENSE").returncode == 0
    before = _bytes(repo)
    monkeypatch.setenv("GIT_INDEX_FILE", str(alternate))
    monkeypatch.setenv("KLT_SIGNOFF_ATTEST_LEDGER", str(tmp_path / "ledger"))
    capsys.readouterr()
    assert _record_run(repo, argv) == 0
    assert json.loads(capsys.readouterr().out)["recorded"]

    code, result, _ = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 3
    assert result["status"] == "fail"
    assert _bytes(repo) == before
    _, ordinary = _check(10, inventory, _artifacts(repo)[1], capsys)
    assert ordinary["fresh_status"] == "pass"
    [command] = [
        check
        for check in ordinary["fresh"]["attestation"]["checks"]
        if check["check"] == "command"
    ]
    assert command["ledger_sourced"]


@pytest.mark.parametrize("new_output", [False, True], ids=["same-path", "moved"])
def test_compressed_parent_envelope_contributes_to_the_merge(
    tmp_path, monkeypatch, capsys, new_output
):
    repo, inventory = _merge(
        tmp_path, monkeypatch, _LITERAL, _settled("left"), _settled("right")
    )
    records, envelope = _artifacts(repo)
    envelope.write_bytes(gzip.compress(envelope.read_bytes()))
    commit_all(repo, "compress the envelope")
    capsys.readouterr()
    assert _check(10, inventory, envelope, capsys)[0] == 0
    assert merge_conflicting(repo, "right") == ["attest/item10.records"]
    if new_output:
        envelope = envelope.with_name("moved.json")
    argv = _argv(repo, inventory, records, envelope)

    assert main([*argv, "--accept-member", "covered/a.md"]) == 0, (
        capsys.readouterr().err
    )
    capsys.readouterr()
    assert _check(10, inventory, envelope, capsys)[0] == 0


def test_a_damaged_compressed_parent_refuses_without_writing(
    tmp_path, monkeypatch, capsys
):
    repo, inventory = _merge(
        tmp_path, monkeypatch, _LITERAL, _settled("left"), _settled("right")
    )
    _, envelope = _artifacts(repo)
    envelope.write_bytes(gzip.compress(envelope.read_bytes())[:-6])
    commit_all(repo, "truncated envelope")
    merge_conflicting(repo, "right")
    before = _bytes(repo)

    code, _, err = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 1
    assert "not a record-format envelope" in err["error"]["message"]
    assert _bytes(repo) == before


@pytest.mark.parametrize(
    "stale", ["member", "judgment", "binding", "damaged-gzip", "missing-envelope"]
)
def test_outside_a_merge_only_a_current_pair_is_a_no_op(
    tmp_path, monkeypatch, capsys, stale
):
    repo, inventory = _merge(
        tmp_path, monkeypatch, _LITERAL, _settled("left"), _settled("right")
    )
    records, envelope = _artifacts(repo)
    if stale == "member":
        (repo / "covered/c.md").write_text("new contents\n")
    elif stale == "missing-envelope":
        envelope.unlink()
    elif stale == "damaged-gzip":
        envelope.write_bytes(gzip.compress(envelope.read_bytes())[:-6])
    else:
        doc = json.loads(envelope.read_bytes())
        if stale == "binding":
            doc["provenance"]["input"]["paths"] = []
        else:
            doc["attestation"]["checks"][0]["argv"] = ["git", "--version"]
        envelope.write_bytes(gzip.compress(json.dumps(doc).encode()))

    code, result, err = _resolve(repo, inventory, capsys)

    assert code == 0, err
    assert result["resolve"] == {"merge": None}
    assert records.exists()
    assert _check(10, inventory, envelope, capsys)[0] == 0
