"""``klt signoff --bound-by``: inventories that are hard to recognise (issue #10832).

The fourth ``--bound-by`` test module, beside
``test_signoff_bound_by_scan.py``: an inventory damaged so far that its bytes
no longer say what it was, and one that spells its ``kind`` with a JSON
escape, one git's index state hides from a search, and one that spells a member
in another case or Unicode form. Each must still be found, or be named as
unreadable -- never answered with a clean "bound by nothing".
"""

from __future__ import annotations

import json
import subprocess

import pytest

from klayout_tools import signoff_bound_by_tree
from klayout_tools.cli import main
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


# --------------------------------------------------------------------------- #
# Index states that hide a file from ``git grep``
# --------------------------------------------------------------------------- #

INDEX_FLAGS = ["--skip-worktree", "--assume-unchanged"]


@pytest.mark.parametrize("flag", INDEX_FLAGS)
def test_a_flagged_inventory_not_named_json_is_still_found(
    tmp_path, monkeypatch, capsys, flag
):
    repo = _checkout(tmp_path, monkeypatch, {"t1.inventory": BOARD, "board.txt": "x\n"})
    _git(repo, "update-index", flag, "t1.inventory")

    _, payload = _query(capsys, "board.txt")

    assert _found(payload, "path", "inventory") == [("board.txt", "t1.inventory")]


@pytest.mark.parametrize("flag", INDEX_FLAGS)
def test_a_flagged_working_copy_is_read_even_if_no_git_copy_names_the_kind(
    tmp_path, monkeypatch, capsys, flag
):
    repo = _checkout(
        tmp_path, monkeypatch, {"t1.inventory": "todo\n", "board.txt": "x\n"}
    )
    _git(repo, "update-index", flag, "t1.inventory")
    (repo / "t1.inventory").write_text(json.dumps(BOARD))

    _, payload = _query(capsys, "board.txt")

    assert _found(payload, "path", "inventory") == [("board.txt", "t1.inventory")]


@pytest.mark.parametrize("flag", INDEX_FLAGS)
@pytest.mark.parametrize("name", ["t1.json", "t1.inventory"])
def test_a_flagged_inventory_that_was_emptied_is_named(
    tmp_path, monkeypatch, capsys, name, flag
):
    repo = _checkout(tmp_path, monkeypatch, {name: BOARD, "board.txt": "x\n"})
    _git(repo, "update-index", flag, name)
    (repo / name).write_text("")

    _, payload = _query(capsys, "board.txt")

    assert _unreadable(payload) == [name]


def test_an_inventory_damaged_staged_then_deleted_is_named(
    tmp_path, monkeypatch, capsys
):
    repo = _checkout(tmp_path, monkeypatch, {"t1.inventory": BOARD})
    (repo / "t1.inventory").write_text("{")
    _git(repo, "add", "t1.inventory")
    (repo / "t1.inventory").unlink()

    _, payload = _query(capsys, "board.txt")

    assert _unreadable(payload) == ["t1.inventory"]


def _conflict(repo, name: str, base: object, ours: str, theirs: str) -> None:
    """Leave ``name`` unmerged: two branches rewrite it differently."""
    main = subprocess.check_output(
        ["git", "-C", str(repo), "symbolic-ref", "--short", "HEAD"], text=True
    ).strip()
    _git(repo, "checkout", "-q", "-b", "theirs")
    (repo / name).write_text(theirs)
    _git(repo, "commit", "-q", "-am", "theirs")
    _git(repo, "checkout", "-q", main)
    (repo / name).write_text(ours)
    _git(repo, "commit", "-q", "-am", "ours")
    with pytest.raises(subprocess.CalledProcessError):
        _git(repo, "merge", "-q", "theirs")


@pytest.mark.parametrize("damage", [None, "", "{"])
@pytest.mark.parametrize("name", ["a.json", "a.inventory"])
def test_an_unmerged_inventory_absent_or_emptied_is_named(
    tmp_path, monkeypatch, capsys, name, damage
):
    repo = _checkout(tmp_path, monkeypatch, {name: BOARD})
    ours = json.dumps(_inventory(10, hygiene=["ours.txt"]))
    theirs = json.dumps(_inventory(10, hygiene=["theirs.txt"]))
    _conflict(repo, name, BOARD, ours, theirs)
    if damage is None:
        (repo / name).unlink()
    else:
        (repo / name).write_text(damage)

    _, payload = _query(capsys, "board.txt")

    assert _unreadable(payload) == [name]


def test_every_batch_of_staged_damage_is_searched(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(signoff_bound_by_tree, "_PATHS_PER_SEARCH", 1)
    names = ["a.inventory", "b*[1].inventory"]
    repo = _checkout(tmp_path, monkeypatch, dict.fromkeys(names, BOARD))
    for name in names:
        (repo / name).write_text("{")
    _git(repo, "add", "-A")

    _, payload = _query(capsys, "board.txt")

    assert _unreadable(payload) == names


def test_an_unmerged_file_that_is_no_inventory_is_passed_over(
    tmp_path, monkeypatch, capsys
):
    repo = _checkout(tmp_path, monkeypatch, {"notes.txt": "base\n"})
    _conflict(repo, "notes.txt", "base\n", "ours\n", "theirs\n")
    (repo / "notes.txt").unlink()

    _, payload = _query(capsys, "board.txt")

    assert payload["unreadable"] == []


# --------------------------------------------------------------------------- #
# Spellings a case- or Unicode-form-insensitive disk accepts
# --------------------------------------------------------------------------- #

COMPOSED = "caf\u00e9.txt"
DECOMPOSED = "cafe\u0301.txt"


@pytest.mark.parametrize(
    ("tracked", "listed"),
    [("board.txt", "Board.TXT"), (COMPOSED, DECOMPOSED), (DECOMPOSED, COMPOSED)],
)
def test_a_member_listed_under_another_spelling_is_found(
    tmp_path, monkeypatch, capsys, tracked, listed
):
    inventory = _inventory(10, hygiene=[listed])
    _checkout(tmp_path, monkeypatch, {"inv.json": inventory, tracked: "x\n"})

    _, payload = _query(capsys, tracked)

    assert _found(payload, "path", "inventory") == [(tracked, "inv.json")]
    assert payload["bound_by"][0]["spelled_as"] == [listed]
    assert payload["unbound"] == []

    main(["signoff", "--bound-by", tracked])
    assert "(listed as " in capsys.readouterr().out


def test_another_spelling_that_is_its_own_tracked_file_does_not_match(
    tmp_path, monkeypatch, capsys
):
    """Only the file system can hold both, and then they are two files."""
    repo = _checkout(tmp_path, monkeypatch, {"board.txt": "x\n"})
    (repo / "inv.json").write_text(json.dumps(_inventory(10, hygiene=["Board.TXT"])))
    blob = subprocess.check_output(
        ["git", "-C", str(repo), "hash-object", "-w", "board.txt"], text=True
    ).strip()
    _git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},Board.TXT")
    _git(repo, "add", "inv.json")

    _, payload = _query(capsys, "board.txt")

    assert payload["unbound"] == ["board.txt"]


def test_an_exact_listing_leaves_no_remark_on_the_record(tmp_path, monkeypatch, capsys):
    inventory = _inventory(10, hygiene=["board.txt", "BOARD.txt"])
    _checkout(tmp_path, monkeypatch, {"inv.json": inventory, "board.txt": "x\n"})

    _, payload = _query(capsys, "board.txt")

    assert "spelled_as" not in payload["bound_by"][0]


# --------------------------------------------------------------------------- #
# A search that fails
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "failing",
    [
        ("grep", "--cached"),
        ("grep", "HEAD"),
        ("grep", "--no-color"),
        ("ls-files", "-v"),
        ("ls-tree",),
        ("cat-file",),
    ],
)
def test_one_failing_git_command_is_an_error_not_an_empty_answer(
    tmp_path, monkeypatch, capsys, failing
):
    """Every other git command still works, so the scan reaches this one."""
    files = {"t1.inventory": BOARD, "other.txt": "a\n"}
    repo = _checkout(tmp_path, monkeypatch, files)
    (repo / "other.txt").write_text("b\n")
    _git(repo, "add", "other.txt")  # So that ``HEAD`` is searched.
    (repo / "t1.inventory").unlink()  # So that ``cat-file`` is reached.
    real = subprocess.run
    refused = []

    def refuse(command, **options):
        args = command[3:]
        # The working-tree search is the one with neither --cached nor a tree.
        narrower = failing[-1] == "--no-color" and {"--cached", "HEAD"} & set(args)
        if set(failing) <= set(args) and not narrower:
            refused.append(args)
            return subprocess.CompletedProcess(command, 128, b"", b"fatal: broken")
        return real(command, **options)

    monkeypatch.setattr(subprocess, "run", refuse)

    exit_code = main(["signoff", "--bound-by", "board.txt", "--format", "json"])

    assert refused
    assert exit_code == 1
    captured = capsys.readouterr()
    assert "fatal: broken" in captured.out + captured.err
