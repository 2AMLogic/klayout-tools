"""``--resolve`` holds the members the branches attested against the pair it
re-derives (issue #5946): coverage the resolution removes or re-rules on its
own is never lost silently, and ``changed_on_one_side`` describes only what
the written pair holds."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import init_repo, merge_conflicting, stage
from klayout_tools import signoff_attest_resolve_members as members
from klayout_tools.cli import main
from klayout_tools.signoff_records import render_records
from test_signoff import _OK, _attest_repo, _inventory, _write_inventory
from test_signoff_attest_record_format import _attest, _check, _lines, _records_path
from test_signoff_attest_record_grading import _graded, _verdict
from test_signoff_attest_record_resolve import (
    _GLOB,
    _LITERAL,
    _adds,
    _artifacts,
    _both,
    _bytes,
    _commit,
    _merge,
    _merged,
    _resolve,
    _write,
)

_B = "covered/b.md"
_INVENTORY = "attest/item10.json"


def _renews(name: str, side: str):
    return lambda repo: _write(repo, f"covered/{name}.md", f"{side} {name}\n")


def _settle(repo: Path, hygiene: list) -> None:
    """Resolve the conflicted inventory to ``hygiene`` with both branches'
    audits beside ``ci-run``."""
    checks = [{"name": name, "argv": _OK} for name in ("ci-run", "left", "right")]
    _write_inventory(
        repo,
        10,
        _inventory(10, schema_version=2, hygiene=hygiene, checks=checks),
    )
    stage(repo, "attest/item10.json")


def _remove(repo: Path, path: str) -> None:
    result = _git(repo, "rm", "-qf", "--", path)
    assert result.returncode == 0, result.stderr


def _two_branches(tmp_path, monkeypatch, hygiene, left=None, right=None):
    repo, inventory, _ = _merged(
        tmp_path,
        monkeypatch,
        hygiene,
        _both(left or _renews("b", "left"), _adds("left")),
        _both(right or _renews("c", "right"), _adds("right")),
    )
    return repo, inventory


def _one_side(block: dict) -> dict[str, tuple[str, str]]:
    return {
        e["path"]: (e["side"], e["change"])
        for e in block["members"]["changed_on_one_side"]
    }


def _covered(repo: Path) -> set[str]:
    return {line["path"] for line in _lines(repo, 10)}


@pytest.mark.parametrize(
    ("path", "left", "attested_on"),
    [
        (_B, None, "both sides"),
        ("covered/a.md", None, "both sides"),
        ("covered/0-new.md", _renews("0-new", "left"), "ours"),
    ],
    ids=["renewed", "untouched", "added"],
)
def test_a_member_only_the_resolution_drops_needs_acceptance(
    tmp_path, capsys, monkeypatch, path, left, attested_on
):
    repo, inventory = _two_branches(tmp_path, monkeypatch, _GLOB, left=left)
    _settle(repo, _GLOB)
    _remove(repo, path)
    before = _bytes(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    message = err["error"]["message"]
    assert f"dropped '{path}' (attested on {attested_on})" in message
    assert f"--accept-member {path}" in message
    block = err["error"]["resolve"]
    [entry] = block["members"]["missing"]
    assert (entry["path"], entry["accepted"]) == (path, False)
    assert path not in _one_side(block)
    assert _bytes(repo) == before

    code, out, err = _resolve(repo, inventory, capsys, path)

    assert code == 0, err
    [entry] = out["resolve"]["members"]["missing"]
    assert (entry["path"], entry["accepted"]) == (path, True)
    assert path not in _one_side(out["resolve"])
    assert path not in _covered(repo)
    assert _check(10, inventory, _artifacts(repo)[1], capsys)[:1] == (0,)


def test_a_member_the_resolved_inventory_no_longer_names_needs_acceptance(
    tmp_path, capsys, monkeypatch
):
    repo, inventory = _two_branches(tmp_path, monkeypatch, _LITERAL)
    _settle(repo, ["covered/a.md", "covered/c.md"])
    before = _bytes(repo)

    code, _, err = _resolve(repo, inventory, capsys)

    assert code == 1
    assert f"dropped '{_B}'" in err["error"]["message"]
    assert _bytes(repo) == before

    code, text, _ = _resolve(repo, inventory, capsys, _B, fmt="text")

    assert code == 0
    assert f"  member dropped by the resolution, removal accepted: {_B}" in text
    assert f"member renewed on ours: {_B}" not in text


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        ("missing records", "declares missing records file"),
        ("missing envelope", "has no matching envelope"),
        ("missing line", "do not match attestation.covered"),
        ("surplus line", "do not match attestation.covered"),
        ("wrong binding", "conflicting audit ownership"),
    ],
)
def test_an_incomplete_parent_pair_cannot_authorize_member_removal(
    tmp_path, capsys, monkeypatch, damage, message
):
    repo, inventory = _merge(
        tmp_path, monkeypatch, _GLOB, _adds("left"), _adds("right")
    )
    records, envelope = _artifacts(repo)
    if damage == "missing records":
        records.unlink()
    elif damage == "missing envelope":
        envelope.unlink()
    elif damage == "wrong binding":
        alternate = records.with_name("other.records")
        alternate.write_bytes(records.read_bytes())
        doc = json.loads(envelope.read_text())
        doc["provenance"]["input"]["records"]["path"] = alternate.relative_to(
            repo
        ).as_posix()
        envelope.write_text(json.dumps(doc))
    else:
        lines = _lines(repo, 10)
        if damage == "missing line":
            lines = [line for line in lines if line["path"] != _B]
        else:
            lines.append(
                {"path": "covered/extra.md", "role": "hygiene", "attest": "presence"}
            )
        records.write_text(render_records(lines, _INVENTORY))
    _commit(repo, damage)
    merge_conflicting(repo, "right")
    assert _git(repo, "cat-file", "-e", f"HEAD:{_B}").returncode == 0
    assert _git(repo, "cat-file", "-e", f"MERGE_HEAD:{_B}").returncode == 0
    _settle(repo, _GLOB)
    _remove(repo, _B)
    before = tuple(
        path.read_bytes() if path.exists() else None for path in (records, envelope)
    )

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    assert message in err["error"]["message"]
    assert "ours" in err["error"]["message"]
    for path, original in zip((records, envelope), before, strict=True):
        assert (path.read_bytes() if path.exists() else None) == original


def test_a_member_the_resolution_re_rules_needs_acceptance(
    tmp_path, capsys, monkeypatch
):
    repo, inventory = _two_branches(tmp_path, monkeypatch, _LITERAL)
    presence = {"path": _B, "attest": "presence"}
    _settle(repo, ["covered/a.md", "covered/c.md", presence])
    before = _bytes(repo)

    code, _, err = _resolve(repo, inventory, capsys)

    assert code == 1
    assert f"how '{_B}' (differs in attest" in err["error"]["message"]
    [altered] = err["error"]["resolve"]["members"]["altered"]
    assert (altered["path"], altered["accepted"]) == (_B, False)
    assert _bytes(repo) == before

    code, out, err = _resolve(repo, inventory, capsys, _B)

    assert code == 0, err
    [altered] = out["resolve"]["members"]["altered"]
    assert altered["accepted"] is True
    assert _B not in _one_side(out["resolve"])


def test_another_role_is_a_re_ruling_and_another_digest_is_not():
    line = {"path": "a.md", "role": ["hygiene", "testbench"], "sha256": "1" * 64}
    repinned = {**line, "sha256": "2" * 64}
    demoted = {**line, "role": "hygiene"}
    key = ("a.md",)
    attested = {key: line}

    kept = members._classify(attested, attested, attested, {key: repinned})
    reruled = members._classify(attested, attested, attested, {key: demoted})

    assert (kept["altered"], kept["same_on_both"]) == ([], 1)
    assert reruled["altered"] == [
        {"path": "a.md", "attested": line, "resolved": demoted}
    ]
    assert reruled["same_on_both"] == 0


def test_a_removal_the_resolution_undid_is_not_reported_as_standing(
    tmp_path, capsys, monkeypatch
):
    repo, inventory = _two_branches(
        tmp_path, monkeypatch, _GLOB, left=lambda repo: (repo / _B).unlink()
    )
    assert _git(repo, "checkout", "right", "--", _B).returncode == 0
    _settle(repo, _GLOB)

    code, out, err = _resolve(repo, inventory, capsys)

    assert code == 0, err
    assert _B in _covered(repo)
    assert _B not in _one_side(out["resolve"])


@pytest.mark.parametrize("deleted_on", ["ours", "theirs"])
def test_restoring_a_deleted_member_with_a_different_rule_needs_acceptance(
    tmp_path, capsys, monkeypatch, deleted_on
):
    def remove(repo):
        (repo / _B).unlink()

    repo, inventory = _two_branches(
        tmp_path,
        monkeypatch,
        _GLOB,
        left=remove if deleted_on == "ours" else _renews("a", "left"),
        right=remove if deleted_on == "theirs" else _renews("c", "right"),
    )
    survivor = "right" if deleted_on == "ours" else "left"
    assert _git(repo, "checkout", survivor, "--", _B).returncode == 0
    _settle(repo, ["covered/a.md", "covered/c.md", {"path": _B, "attest": "presence"}])
    before = _bytes(repo)

    code, _, err = _resolve(repo, inventory, capsys)

    assert code == 1
    [altered] = err["error"]["resolve"]["members"]["altered"]
    assert altered["path"] == _B
    assert "sha256" in altered["attested"]
    assert altered["resolved"]["attest"] == "presence"
    assert not altered["accepted"]
    assert _bytes(repo) == before

    code, out, err = _resolve(repo, inventory, capsys, _B)

    assert code == 0, err
    assert out["resolve"]["members"]["altered"][0]["accepted"]
    assert _check(10, inventory, _artifacts(repo)[1], capsys)[0] == 0


def test_changed_on_one_branch_removed_on_the_other_accepts_the_removal(
    tmp_path, capsys, monkeypatch
):
    repo, inventory = _two_branches(
        tmp_path,
        monkeypatch,
        _GLOB,
        right=_both(lambda repo: (repo / _B).unlink(), _renews("c", "right")),
    )
    _remove(repo, _B)
    _settle(repo, _GLOB)

    code, text, errors = _resolve(repo, inventory, capsys, _B, fmt="text")

    assert code == 0, errors
    assert f"  member changed on both sides, removal accepted: {_B}" in text
    assert _B not in _covered(repo)


def test_a_local_file_spelling_a_git_locator_needs_two_decisions(
    tmp_path, monkeypatch, capsys
):
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    _commit(repo, "upstream source")
    assert _git(repo, "clone", "-q", ".", "vendor").returncode == 0
    source = {
        "repo": "vendor",
        "commit": _git(repo, "rev-parse", "HEAD").stdout.strip(),
        "path": "LICENSE",
        "sha256": hashlib.sha256((repo / "LICENSE").read_bytes()).hexdigest(),
    }
    label = f"vendor@{source['commit']}:LICENSE"
    _write(repo, label, "base\n")
    inventory = _write_inventory(repo, 1, schema_version=2, sources=[label, source])
    _commit(repo, "inventory")
    assert _attest(repo, 1, inventory, capsys)[0] == 0
    _commit(repo, "base attestation")
    for side in ("left", "right"):
        assert _git(repo, "checkout", "-qb", side, "main").returncode == 0
        _write(repo, label, f"{side}\n")
        assert _attest(repo, 1, inventory, capsys)[0] == 0
        _commit(repo, side)
    merge_conflicting(repo, "left")
    _write(repo, label, "merged\n")
    _write_inventory(repo, 1, schema_version=2, sources=[label])
    stage(repo, label, "attest/item1.json")
    records = _records_path(repo, 1)
    envelope = repo / "evidence/item1.json"
    before = records.read_bytes(), envelope.read_bytes()
    argv = [
        "signoff",
        "--attest",
        "1",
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
    assert main([*argv, "--accept-member", label]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "ambiguous" in error["message"]
    assert (records.read_bytes(), envelope.read_bytes()) == before
    local = f"./{label}"
    pinned = f"git://{label}"
    decisions = error["resolve"]["members"]
    assert decisions["changed_on_both_sides"][0]["selector"] == local
    assert decisions["missing"][0]["selector"] == pinned
    for accepted in (local, pinned):
        assert main([*argv, "--accept-member", accepted]) == 1
        entries = json.loads(capsys.readouterr().err)["error"]["resolve"]["members"]
        assert entries["changed_on_both_sides"][0]["accepted"] == (accepted == local)
        assert entries["missing"][0]["accepted"] == (accepted == pinned)
        assert (records.read_bytes(), envelope.read_bytes()) == before

    assert main([*argv, "--accept-member", local, "--accept-member", pinned]) == 0
    capsys.readouterr()
    assert _check(1, inventory, envelope, capsys)[0] == 0
    stage(repo, "attest/item1.records", "evidence/item1.json")
    assert _verdict(_graded(repo, envelope, 1)) == ("met", None)


def test_explicit_git_selectors_preserve_locator_field_boundaries():
    commit = "a" * 40
    first = {
        "scope": "git",
        "repo": "vendor",
        "commit": commit,
        "path": f"x@{commit}:y",
    }
    second = {
        "scope": "git",
        "repo": f"vendor@{commit}:x",
        "commit": commit,
        "path": "y",
    }
    assert members.member_label(first) == members.member_label(second)
    assert members._selector(first) == f"git://vendor@{commit}:x%40{commit}%3Ay"
    assert members._selector(second) == f"git://vendor%40{commit}%3Ax@{commit}:y"
