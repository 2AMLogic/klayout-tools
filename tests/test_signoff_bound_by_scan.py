"""``klt signoff --bound-by``: reading the checkout (issue #10832).

The second of the three ``--bound-by`` test modules: what the lookup makes
of the tree it scans. A glob entry is matched by pattern, so a member that
is deleted or not yet tracked is still found; several paths are answered in
one call; and an inventory the query cannot read is *named*, never dropped
-- the pin remedy's courtesy scan skips those silently, and copying that
here would answer "bound by nothing" for a file that is bound.

The lookup itself is ``test_signoff_bound_by.py``, which also holds the
shared fixtures and helpers; the CLI mode's refusals, errors and text
rendering are ``test_signoff_bound_by_cli.py``.
"""

from __future__ import annotations

import json
import os

import pytest

from klayout_tools.signoff_base import AttestationError
from klayout_tools.signoff_bound_by import queried_path
from test_signoff_bound_by import (
    ITEM1,
    ITEM10,
    KIND,
    REPRO,
    _checkout,
    _found,
    _inventory,
    _query,
)

ITEMS = "attested: [1, 2, 8, 9, 10]"

#: The inventories that declare themselves unreadable in the test below, in
#: ``git ls-files`` order -- everything but the merge-conflicted one, whose
#: JSON error text is Python's to word.
UNREADABLE = [
    {
        "inventory": "future.json",
        "reason": (
            "declares schema_version 99, which this build does not read "
            "(supported: [1, 2])"
        ),
    },
    {
        "inventory": "no-item.json",
        "reason": f"declares no t1_item this build attests (got None; {ITEMS})",
    },
    {"inventory": "no-version.json", "reason": "declares no integer 'schema_version'"},
    {
        "inventory": "other-item.json",
        "reason": f"declares no t1_item this build attests (got 7; {ITEMS})",
    },
]


def _conflicted() -> str:
    """An item-10 inventory a merge left conflict markers in. It still names
    ``helper.sh`` on one side, and still says what kind of file it is."""
    return (
        f'{{"schema_version": 2, "kind": "{KIND}", "t1_item": 10,\n'
        "<<<<<<< ours\n"
        ' "hygiene": ["helper.sh"]\n'
        "=======\n"
        ' "hygiene": ["other.txt"]\n'
        ">>>>>>> theirs\n"
        "}"
    )


def _unreadable_tree() -> dict[str, object]:
    return {
        "conflicted.json": _conflicted(),
        "future.json": {**_inventory(10, hygiene=["helper.sh"]), "schema_version": 99},
        "no-version.json": {"kind": KIND, "t1_item": 10, "hygiene": ["helper.sh"]},
        "other-item.json": _inventory(7, hygiene=["helper.sh"]),
        "no-item.json": {"schema_version": 2, "kind": KIND, "hygiene": []},
        "inv.json": ITEM10,
    }


# --------------------------------------------------------------------------- #
# Globs
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("item", "field"),
    [(1, "sources"), (2, "inputs"), (9, "testbenches"), (10, "hygiene")],
)
def test_a_glob_only_member_is_found_even_when_deleted_or_untracked(
    tmp_path, monkeypatch, capsys, item, field
):
    """AC: a file that is a member only through a ``{"glob": ...}`` entry is
    found -- including one deleted from the working tree and one never yet
    added, both of which ``git diff --name-only`` supplies and both of which
    change the expanded set."""
    repo = _checkout(
        tmp_path,
        monkeypatch,
        {
            "inv.json": _inventory(item, **{field: [{"glob": "records/*.md"}]}),
            "records/kept.md": "kept\n",
            "records/gone.md": "gone\n",
            "docs/outside.md": "outside\n",
        },
    )
    (repo / "records/gone.md").unlink()
    (repo / "records/new.md").write_text("new\n")

    exit_code, payload = _query(
        capsys,
        "records/kept.md",
        "records/gone.md",
        "records/new.md",
        "docs/outside.md",
    )

    assert exit_code == 0
    assert _found(payload, "path", "lists", "mode") == [
        ("records/kept.md", [field], "content"),
        ("records/gone.md", [field], "content"),
        ("records/new.md", [field], "content"),
    ]
    assert payload["unbound"] == ["docs/outside.md"]


def test_a_glob_that_expands_to_nothing_still_answers(tmp_path, monkeypatch, capsys):
    """``--attest`` refuses a zero-match glob; the query does not drop it."""
    _checkout(
        tmp_path,
        monkeypatch,
        {"inv.json": _inventory(10, hygiene=[{"glob": "records/*.md"}])},
    )

    _, payload = _query(capsys, "records/none.md", "notes.md")

    assert _found(payload, "path", "lists") == [("records/none.md", ["hygiene"])]
    assert payload["unbound"] == ["notes.md"]
    assert payload["unreadable"] == []


def test_an_invalid_glob_pattern_names_nothing(tmp_path, monkeypatch, capsys):
    _checkout(
        tmp_path,
        monkeypatch,
        {"inv.json": _inventory(10, hygiene=[{"glob": "../outside/*.md"}, "notes.md"])},
    )

    _, payload = _query(capsys, "outside/x.md", "notes.md")

    assert _found(payload, "path", "lists") == [("notes.md", ["hygiene"])]


# --------------------------------------------------------------------------- #
# Several paths, unbound paths, normalisation
# --------------------------------------------------------------------------- #


def test_several_paths_in_one_call_in_the_order_given(tmp_path, monkeypatch, capsys):
    """AC: several paths in one call; a repeated one is answered once, and
    the records follow the order the paths were given in."""
    _checkout(tmp_path, monkeypatch, REPRO)

    exit_code, payload = _query(
        capsys, "rev.txt", "./other.txt", "helper.sh", "other.txt"
    )

    assert exit_code == 0
    assert payload["paths"] == ["rev.txt", "other.txt", "helper.sh"]
    assert _found(payload, "path", "inventory") == [
        ("rev.txt", "inv1.json"),
        ("other.txt", "inv.json"),
        ("other.txt", "inv1.json"),
        ("helper.sh", "inv.json"),
        ("helper.sh", "inv1.json"),
    ]


def test_a_path_bound_by_nothing_says_so_and_exits_zero(tmp_path, monkeypatch, capsys):
    """AC: an unbound path is named as such in JSON, exit ``0``."""
    _checkout(tmp_path, monkeypatch, {"inv.json": ITEM10})

    assert _query(capsys, "notes.md") == (
        0,
        {
            "schema_version": 1,
            "mode": "bound-by",
            "paths": ["notes.md"],
            "bound_by": [],
            "unbound": ["notes.md"],
            "unreadable": [],
        },
    )


def test_a_checkout_with_no_inventory_binds_nothing(tmp_path, monkeypatch, capsys):
    _checkout(tmp_path, monkeypatch, {"README.md": "no inventories here\n"})

    exit_code, payload = _query(capsys, "README.md")

    assert (exit_code, payload["bound_by"], payload["unreadable"]) == (0, [], [])


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [("a/./b.txt", "a/b.txt"), ("a//b.txt", "a/b.txt"), ("dir/../top.txt", "top.txt")],
)
def test_queried_paths_are_normalised_like_inventory_paths(raw, normalized):
    assert queried_path(raw) == normalized


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "  ",
        "/etc/passwd",
        "\\share\\file",
        "../x",
        "a/../../x",
        ".",
        "a/..",
        None,
        42,
    ],
)
def test_a_queried_path_that_is_not_repository_relative_is_refused(raw):
    with pytest.raises(AttestationError, match="--bound-by"):
        queried_path(raw)


# --------------------------------------------------------------------------- #
# Inventories that cannot be read
# --------------------------------------------------------------------------- #


def test_an_inventory_that_cannot_be_read_is_named_not_skipped(
    tmp_path, monkeypatch, capsys
):
    """AC: an inventory the query cannot read is named in JSON with a reason.
    Each unreadable file here names ``helper.sh``; none is dropped into
    ``bound_by`` on a guess, and none disappears."""
    _checkout(tmp_path, monkeypatch, _unreadable_tree())

    exit_code, payload = _query(capsys, "helper.sh")

    assert exit_code == 0
    assert _found(payload, "path", "inventory") == [("helper.sh", "inv.json")]
    conflicted, *rest = payload["unreadable"]
    assert conflicted["inventory"] == "conflicted.json"
    assert conflicted["reason"].startswith("is not valid JSON: ")
    assert rest == UNREADABLE


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_an_inventory_that_cannot_be_opened_is_named(tmp_path, monkeypatch, capsys):
    repo = _checkout(tmp_path, monkeypatch, {"inv.json": ITEM10, "locked.json": ITEM1})
    (repo / "locked.json").chmod(0)

    exit_code, payload = _query(capsys, "helper.sh")

    assert exit_code == 0
    assert _found(payload, "path", "inventory") == [("helper.sh", "inv.json")]
    assert payload["unreadable"] == [
        {"inventory": "locked.json", "reason": "could not be read: Permission denied"}
    ]


def test_files_that_are_not_inventories_are_passed_over(tmp_path, monkeypatch, capsys):
    """An unparseable ``*.json`` that never mentions the inventory kind, an
    envelope, a manifest and a JSON array are not inventories."""
    _checkout(
        tmp_path,
        monkeypatch,
        {
            "inv.json": ITEM10,
            "notes.json": "not json {",
            "tsconfig.json": "{\n  // a comment\n}\n",
            "manifest.json": {"schema_version": 1, "block": "x"},
            "envelope.json": {"schema_version": 1, "kind": "generic", "status": "pass"},
            "array.json": [1, 2],
            "scalar.json": "42",
        },
    )

    _, payload = _query(capsys, "helper.sh")

    assert _found(payload, "path", "inventory") == [("helper.sh", "inv.json")]
    assert payload["unreadable"] == []


def test_a_symlinked_or_absent_inventory_path_attests_nothing(
    tmp_path, monkeypatch, capsys
):
    """``--attest`` refuses both, so neither binds: the real file behind the
    symlink is scanned under its own path instead."""
    repo = _checkout(
        tmp_path,
        monkeypatch,
        {"inv.json": ITEM10, "old.json": ITEM1, "attest/item10.json": ITEM10},
    )
    (repo / "alias.json").symlink_to("inv.json")
    (repo / "old.json").unlink()

    _, payload = _query(capsys, "helper.sh")

    assert [inventory for _, inventory in _found(payload, "path", "inventory")] == [
        "attest/item10.json",
        "inv.json",
    ]
    assert payload["unreadable"] == []


def test_a_member_that_is_not_a_path_names_nothing(tmp_path, monkeypatch, capsys):
    """The query reads; a member ``--attest`` refuses for its shape is not a
    path, so it binds nothing -- and the rest of the inventory still answers,
    since the inventory itself was read."""
    _checkout(
        tmp_path,
        monkeypatch,
        {
            "inv.json": _inventory(
                10, hygiene=["", 42, {"path": ""}, {"attest": "presence"}, "notes.md"]
            ),
            "inv9.json": _inventory(9, testbenches="tb/a.spice"),
        },
    )

    exit_code, payload = _query(capsys, "notes.md", "tb/a.spice")

    assert exit_code == 0
    assert _found(payload, "path", "inventory") == [("notes.md", "inv.json")]
    assert payload["unbound"] == ["tb/a.spice"]
    assert payload["unreadable"] == []


def test_untracked_and_ignored_json_is_never_scanned(tmp_path, monkeypatch, capsys):
    """Only the git index decides what is an inventory candidate: a file
    never added, or added to ``.gitignore``, binds nothing whatever it says
    -- the same tracked-only rule a glob expands by."""
    repo = _checkout(
        tmp_path, monkeypatch, {"inv.json": ITEM10, ".gitignore": "ignored/\n"}
    )
    (repo / "local.json").write_text(json.dumps(ITEM1))
    (repo / "ignored").mkdir()
    (repo / "ignored/secret.json").write_text(json.dumps(ITEM1))

    assert _found(_query(capsys, "helper.sh")[1], "inventory") == [("inv.json",)]
