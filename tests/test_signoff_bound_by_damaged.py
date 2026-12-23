"""``klt signoff --bound-by``: inventories that are hard to recognise (issue #10832).

The fourth ``--bound-by`` test module, beside
``test_signoff_bound_by_scan.py``: an inventory damaged so far that its bytes
no longer say what it was, and one that spells its ``kind`` with a JSON
escape. Both must still be found, or be named as unreadable -- never answered
with a clean "bound by nothing".
"""

from __future__ import annotations

import json

import pytest

from test_signoff_bound_by import (
    KIND,
    _checkout,
    _found,
    _git,
    _inventory,
    _query,
)

BOARD = _inventory(10, hygiene=["board.txt"])

#: The same inventory with one character of its kind written as a JSON escape.
ESCAPED = json.dumps(BOARD).replace(KIND, KIND.replace("-", "\\u002d", 1))


def _unreadable(payload: dict) -> list[str]:
    return [entry["inventory"] for entry in payload["unreadable"]]


@pytest.mark.parametrize("staged", [False, True])
@pytest.mark.parametrize("damage", ["", "{"])
@pytest.mark.parametrize("name", ["inventory.json", "alt.inventory"])
def test_an_inventory_damaged_before_its_kind_is_named(
    tmp_path, monkeypatch, capsys, name, damage, staged
):
    """The index (unstaged damage) or ``HEAD`` (staged damage, as a
    pre-commit hook meets it) still says the file is an inventory."""
    repo = _checkout(tmp_path, monkeypatch, {name: BOARD, "board.txt": "x\n"})
    (repo / name).write_text(damage)
    if staged:
        _git(repo, "add", name)

    exit_code, payload = _query(capsys, "board.txt", name)

    assert exit_code == 0
    assert _unreadable(payload) == [name]


def test_a_staged_inventory_is_evidence_before_the_first_commit(
    tmp_path, monkeypatch, capsys
):
    (tmp_path / "alt.inventory").write_text(json.dumps(BOARD))
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    (tmp_path / "alt.inventory").write_text("{")
    monkeypatch.chdir(tmp_path)

    _, payload = _query(capsys, "board.txt")

    assert _unreadable(payload) == ["alt.inventory"]


def test_a_damaged_file_that_never_was_an_inventory_is_passed_over(
    tmp_path, monkeypatch, capsys
):
    repo = _checkout(
        tmp_path, monkeypatch, {"notes.json": {"x": 1}, "run.py": "print(1)\n"}
    )
    (repo / "notes.json").write_text("{")
    (repo / "run.py").write_text("print(2)\n")
    (repo / "new.json").write_text("{")  # Staged, with no earlier copy.
    _git(repo, "add", "new.json", "run.py")

    _, payload = _query(capsys, "board.txt")

    assert payload["unreadable"] == []


@pytest.mark.parametrize("tree", ["present", "deleted", "sparse"])
def test_an_escaped_spelling_of_the_kind_is_still_an_inventory(
    tmp_path, monkeypatch, capsys, tree
):
    """``--attest`` compares the decoded ``kind``, so the search must too --
    in the working tree and in the index."""
    assert KIND not in ESCAPED and json.loads(ESCAPED)["kind"] == KIND
    repo = _checkout(
        tmp_path, monkeypatch, {"item10.inventory": ESCAPED, "board.txt": "x\n"}
    )
    if tree == "sparse":
        _git(repo, "update-index", "--skip-worktree", "item10.inventory")
    if tree != "present":
        (repo / "item10.inventory").unlink()

    _, payload = _query(capsys, "board.txt", "item10.inventory")

    assert _found(payload, "path", "inventory") == [
        ("board.txt", "item10.inventory"),
        ("item10.inventory", "item10.inventory"),
    ]
    assert payload["unreadable"] == []


def test_a_broken_inventory_with_an_escaped_kind_is_named(
    tmp_path, monkeypatch, capsys
):
    _checkout(tmp_path, monkeypatch, {"t1.inventory": ESCAPED[:-1]})

    _, payload = _query(capsys, "board.txt")

    assert _unreadable(payload) == ["t1.inventory"]
