"""``--resolve`` holds the members the branches attested against the pair it
re-derives (issue #5946): coverage the resolution removes or re-rules on its
own is never lost silently, and ``changed_on_one_side`` describes only what
the written pair holds."""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import stage
from klayout_tools import signoff_attest_resolve_members as members
from test_signoff import _OK, _inventory, _write_inventory
from test_signoff_attest_record_format import _check, _lines
from test_signoff_attest_record_resolve import (
    _GLOB,
    _LITERAL,
    _adds,
    _artifacts,
    _both,
    _bytes,
    _merged,
    _resolve,
    _write,
)

_B = "covered/b.md"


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
