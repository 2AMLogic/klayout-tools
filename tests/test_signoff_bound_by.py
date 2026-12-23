"""``klt signoff --bound-by``: which tracked inventories bind a file (issue #10832).

The reverse of the binding ``--attest`` records, asked *before* a file is
edited. This module covers the lookup itself: which inventory fields bind a
working-tree file, and how a match is reported. The checkout the lookup
reads is covered by ``test_signoff_bound_by_scan.py`` and the CLI mode's
refusals, errors and text rendering by ``test_signoff_bound_by_cli.py``
(three modules for the per-file size ratchet; the shared fixtures and
helpers live here, imported by the other two).

The fixtures are real git checkouts (the scan is ``git ls-files``). Nothing
here attests: the mode is read-only, which the CLI module pins.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff_base import SignoffError
from klayout_tools.signoff_bound_by import bound_by

KIND = "t1-attestation-inventory"
COMMIT = "aaaa1111bbbb2222cccc3333dddd4444eeee5555"
SHA = "0123456789abcdef" * 4
REV = "aaaa1111bbbb2222\n"

#: The issue's reproduction: one helper two inventories list, and the artifact
#: derived from it.
HELPER = """#!/bin/sh
# Shared helper: prints the pinned revision of an upstream source tree.
# Callers read the single line this prints; nothing else in this file
# is an input to them.
DEP_REV=aaaa1111bbbb2222

rev() {
  echo "$DEP_REV"
}

rev
"""
ITEM10 = {
    "schema_version": 1,
    "kind": KIND,
    "t1_item": 10,
    "description": "two-member repro",
    "hygiene": ["helper.sh", "other.txt"],
    "checks": [{"name": "noop", "argv": ["true"], "timeout_s": 30}],
}
ITEM1 = {
    "schema_version": 1,
    "kind": KIND,
    "t1_item": 1,
    "description": "two-member repro",
    "sources": ["helper.sh", "other.txt"],
    "derived": [
        {
            "path": "rev.txt",
            "generator": "helper.sh",
            "check": {
                "argv": ["sh", "-c", "sh helper.sh | cmp - rev.txt"],
                "timeout_s": 30,
            },
        }
    ],
}
#: The issue's tree: both inventories attest cleanly, so the envelopes exist.
REPRO = {
    "helper.sh": HELPER,
    "other.txt": "unrelated\n",
    "rev.txt": REV,
    "inv.json": ITEM10,
    "inv1.json": ITEM1,
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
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
    )


def _checkout(tmp_path, monkeypatch, files: dict[str, object]) -> Path:
    """A real checkout with ``files`` (repo-relative path -> text or document)
    committed, entered as the cwd."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, content in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            content if isinstance(content, str) else json.dumps(content, indent=1)
        )
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "baseline")
    monkeypatch.chdir(repo)
    return repo


def _inventory(item: int, **fields) -> dict:
    return {"schema_version": 2, "kind": KIND, "t1_item": item, **fields}


def _query(capsys, *paths: str, format: str = "json"):
    """``(exit code, parsed JSON payload or text)`` of one ``--bound-by`` run."""
    exit_code = main(["signoff", "--bound-by", *paths, "--format", format])
    out = capsys.readouterr().out
    return exit_code, json.loads(out) if format == "json" else out


def _found(payload: dict, *keys: str) -> list:
    """The ``(key, ...)`` of every record, in order -- the compact shape most
    tests compare. An absent key reads as ``None``, so an optional field such
    as ``select`` can be compared across records."""
    return [tuple(record.get(key) for key in keys) for record in payload["bound_by"]]


# --------------------------------------------------------------------------- #
# The reproduction from the issue
# --------------------------------------------------------------------------- #


def test_two_inventories_binding_one_file_are_both_named(tmp_path, monkeypatch, capsys):
    """AC: the issue's two-inventory reproduction -- both bindings, each with
    its item, list and mode -- in one call, before anything is edited."""
    _checkout(tmp_path, monkeypatch, REPRO)

    assert _query(capsys, "helper.sh") == (
        0,
        {
            "schema_version": 1,
            "mode": "bound-by",
            "paths": ["helper.sh"],
            "bound_by": [
                {
                    "path": "helper.sh",
                    "inventory": "inv.json",
                    "t1_item": 10,
                    "lists": ["hygiene"],
                    "mode": "content",
                },
                {
                    "path": "helper.sh",
                    "inventory": "inv1.json",
                    "t1_item": 1,
                    "lists": ["sources"],
                    "mode": "content",
                },
            ],
            "unbound": [],
            "not_tracked": [],
            "unreadable": [],
        },
    )


# --------------------------------------------------------------------------- #
# One case per binding field
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("item", "fields", "path", "lists"),
    [
        (1, {"sources": ["helper.sh"]}, "helper.sh", ["sources"]),
        (
            1,
            {"derived": [{"path": "rev.txt", "generator": "helper.sh"}]},
            "rev.txt",
            ["derived[].path"],
        ),
        (2, {"inputs": ["helper.sh"]}, "helper.sh", ["inputs"]),
        (8, {"report": "report.md"}, "report.md", ["report"]),
        (
            8,
            {"citations": {"fmax": ["evidence/sim.json"], "area": ["layout.json"]}},
            "layout.json",
            ["citations"],
        ),
        (
            8,
            {"external_records": ["evidence/vendor.json"]},
            "evidence/vendor.json",
            ["external_records"],
        ),
        (9, {"testbenches": ["tb/a.spice"]}, "tb/a.spice", ["testbenches"]),
        (
            9,
            {"testbenches": [{"path": "tb/a.spice", "sources": ["models.spice"]}]},
            "models.spice",
            ["testbenches[].sources"],
        ),
        (
            9,
            {"testbenches": [{"path": "tb/a.spice", "depends_on": ["helper.sh"]}]},
            "helper.sh",
            ["testbenches[].depends_on"],
        ),
        (10, {"hygiene": ["helper.sh"]}, "helper.sh", ["hygiene"]),
    ],
)
def test_every_binding_field_is_found(
    tmp_path, monkeypatch, capsys, item, fields, path, lists
):
    """AC: every tracked inventory that binds the path is listed with its item,
    list and mode -- one case per field of the binding table."""
    _checkout(tmp_path, monkeypatch, {"inv.json": _inventory(item, **fields)})

    exit_code, payload = _query(capsys, path)

    assert exit_code == 0
    assert _found(payload, "inventory", "t1_item", "lists", "mode") == [
        ("inv.json", item, lists, "content")
    ]


def test_one_file_named_by_several_lists_of_one_inventory(
    tmp_path, monkeypatch, capsys
):
    """AC: one record per ``(path, inventory)`` pair, so the lists are
    collected rather than a second record being emitted."""
    _checkout(
        tmp_path,
        monkeypatch,
        {
            "item8.json": _inventory(
                8,
                citations={"fmax": ["evidence/vendor.json"]},
                external_records=["evidence/vendor.json"],
            ),
            "item9.json": _inventory(
                9,
                testbenches=[
                    {"path": "tb/a.spice"},
                    {"path": "tb/b.spice", "depends_on": ["tb/a.spice"]},
                ],
            ),
        },
    )

    _, payload = _query(capsys, "evidence/vendor.json", "tb/a.spice")

    assert _found(payload, "path", "inventory", "t1_item", "lists", "mode") == [
        (
            "evidence/vendor.json",
            "item8.json",
            8,
            ["citations", "external_records"],
            "content",
        ),
        (
            "tb/a.spice",
            "item9.json",
            9,
            ["testbenches", "testbenches[].depends_on"],
            "content",
        ),
    ]


def test_what_does_not_bind_a_working_file_is_not_reported(
    tmp_path, monkeypatch, capsys
):
    """A pinned Git source, a file named only in a command ``argv`` and an
    item-9 ``pins`` ``{"from", "key"}`` reference all leave the checkout's
    copy unbound; the files beside them show the inventories were read."""
    _checkout(
        tmp_path,
        monkeypatch,
        {
            "config/toolchain.json": {"tools": {"ngspice": "42"}},
            "item1.json": _inventory(
                1,
                sources=[
                    {
                        "repo": "deps/x",
                        "commit": COMMIT,
                        "path": "helper.sh",
                        "sha256": SHA,
                    },
                    "other.txt",
                ],
            ),
            "item9.json": _inventory(
                9,
                testbenches=["tb/a.spice"],
                pins={
                    "tools": {
                        "ngspice": {
                            "from": "config/toolchain.json",
                            "key": "tools.ngspice",
                        }
                    }
                },
            ),
            "item10.json": _inventory(
                10,
                hygiene=["other.txt"],
                checks=[{"name": "uses-helper", "argv": ["sh", "helper.sh"]}],
            ),
        },
    )

    exit_code, payload = _query(
        capsys, "helper.sh", "config/toolchain.json", "other.txt"
    )

    assert exit_code == 0
    assert payload["unbound"] == ["helper.sh", "config/toolchain.json"]
    assert _found(payload, "path", "inventory", "lists") == [
        ("other.txt", "item1.json", ["sources"]),
        ("other.txt", "item10.json", ["hygiene"]),
    ]


@pytest.mark.parametrize("item", [1, 2, 8, 9, 10])
def test_the_inventory_itself_is_bound(tmp_path, monkeypatch, capsys, item):
    """Attestation hashes the inventory's own bytes, so editing it drifts the
    envelope whatever its lists name."""
    _checkout(tmp_path, monkeypatch, {"inv.json": _inventory(item)})

    _, payload = _query(capsys, "inv.json")

    assert _found(payload, "path", "inventory", "t1_item", "lists", "mode") == [
        ("inv.json", "inv.json", item, ["inventory"], "content")
    ]


def test_an_inventory_listing_itself_yields_one_content_record(
    tmp_path, monkeypatch, capsys
):
    """The raw bytes are hashed even where an entry asks only for presence."""
    _checkout(
        tmp_path,
        monkeypatch,
        {
            "inv.json": _inventory(
                10, hygiene=[{"path": "inv.json", "attest": "presence"}]
            )
        },
    )

    _, payload = _query(capsys, "inv.json")

    assert _found(payload, "lists", "mode") == [(["hygiene", "inventory"], "content")]


# --------------------------------------------------------------------------- #
# Modes
# --------------------------------------------------------------------------- #


def test_presence_and_yaml_entries_report_their_mode_and_select(
    tmp_path, monkeypatch, capsys
):
    """AC: the entry's mode where one applies -- ``presence``, and ``yaml``
    with its ``select`` (absent for a whole-document entry)."""
    _checkout(
        tmp_path,
        monkeypatch,
        {
            "inv.json": _inventory(
                10,
                hygiene=[
                    {"path": "a.yml", "attest": "presence"},
                    {"path": "b.yml", "attest": "yaml", "select": "jobs.signoff"},
                    {"path": "c.yml", "attest": "content"},
                    {"path": "d.yml", "attest": "yaml"},
                    "e.txt",
                ],
            )
        },
    )

    _, payload = _query(capsys, "a.yml", "b.yml", "c.yml", "d.yml", "e.txt")

    assert _found(payload, "path", "mode", "select") == [
        ("a.yml", "presence", None),
        ("b.yml", "yaml", "jobs.signoff"),
        ("c.yml", "content", None),
        ("d.yml", "yaml", None),
        ("e.txt", "content", None),
    ]
    assert list(payload["bound_by"][1]) == [
        "path",
        "inventory",
        "t1_item",
        "lists",
        "mode",
        "select",
    ]
    assert "select" not in payload["bound_by"][3]


def test_a_mode_declared_where_none_applies_reads_as_content(
    tmp_path, monkeypatch, capsys
):
    """Only an item 10 ``hygiene`` entry takes ``attest``; item 1 re-hashes
    ``sources`` whatever the entry says, and an unknown value is refused
    there -- both read as the mode that treats an edit as drift."""
    _checkout(
        tmp_path,
        monkeypatch,
        {
            "inv.json": _inventory(1, sources=[{"path": "a.v", "attest": "presence"}]),
            "inv10.json": _inventory(10, hygiene=[{"path": "b.v", "attest": "bogus"}]),
        },
    )

    _, payload = _query(capsys, "a.v", "b.v")

    assert _found(payload, "path", "mode") == [("a.v", "content"), ("b.v", "content")]


# --------------------------------------------------------------------------- #
# The library function, without git
# --------------------------------------------------------------------------- #


def test_bound_by_scans_the_tracked_paths_it_is_given(tmp_path):
    (tmp_path / "inv.json").write_text(json.dumps(ITEM10))
    (tmp_path / "notes.json").write_text("not json {")

    result = bound_by(
        ["helper.sh"], root=str(tmp_path), tracked=["inv.json", "notes.json"]
    )

    assert _found(result, "path", "inventory", "t1_item", "lists", "mode") == [
        ("helper.sh", "inv.json", 10, ["hygiene"], "content")
    ]
    assert result["unbound"] == []
    assert result["unreadable"] == []


def test_bound_by_takes_the_checkout_from_the_cwd(tmp_path, monkeypatch):
    _checkout(tmp_path, monkeypatch, {"inv.json": ITEM10})

    assert bound_by(["helper.sh"])["bound_by"][0]["inventory"] == "inv.json"

    monkeypatch.chdir(tmp_path)
    with pytest.raises(SignoffError, match="not inside a git repository"):
        bound_by(["helper.sh"])
