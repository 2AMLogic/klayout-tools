"""``klt signoff --manifest``: an attestation inventory's ``{"glob": ...}``
members are re-expanded while grading (issue #10732).

The ``present`` re-hash of issue #4197 reads only the checks an envelope
recorded, so a git-tracked file a glob gained after the attest was invisible
to the manifest grade: the row stayed ``met`` and only ``klt signoff --attest
N --check`` noticed. The core property under test is that the manifest grade
now sees it too -- on the same basis, the git index -- and that an envelope
with no glob to expand grades exactly as it did, with or without git.

In its own file for the per-file size ratchet; the fixtures are
``test_signoff_attest_glob``'s (a real git repository, since expansion reads
the index).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import signoff_attest_glob as glob_module
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_attest import build_attestation, render_envelope
from test_signoff_attest_glob import _OK, _git, _hash_of, _inv, _present, _tracked_repo

# --------------------------------------------------------------------------- #
# Fixtures: a committed checkout (the grading basis is the git index, so the
# inventory must be tracked to verify at all), an envelope beside it and a
# manifest citing that envelope
# --------------------------------------------------------------------------- #


def _commit(repo: Path, message: str = "more") -> None:
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", message, cwd=repo)


def _hygiene_repo(tmp_path, hygiene: list, schema_version: int = 2) -> tuple[Path, str]:
    """A committed checkout holding an item-10 inventory (the grading basis is
    the git index, so the inventory must be tracked to verify at all)."""
    repo = _tracked_repo(tmp_path)
    (repo / "README.md").write_text("# repo\n")
    inventory = _inv(repo, schema_version=schema_version, hygiene=hygiene)
    _commit(repo, "inventory")
    return repo, inventory


def _sources_repo(tmp_path) -> tuple[Path, str]:
    repo = _tracked_repo(tmp_path)
    (repo / "design").mkdir()
    (repo / "design" / "ota.sch").write_text("v {xschem}\n")
    (repo / "netlist").mkdir()
    (repo / "netlist" / "ota.spice").write_text("* ota\n.end\n")
    derived = {
        "path": "netlist/ota.spice",
        "generator": "klt netlist",
        "check": {"argv": _OK},
    }
    inventory = _inv(
        repo, item=1, sources=[{"glob": "design/*.sch"}], derived=[derived]
    )
    _commit(repo, "design")
    return repo, inventory


def _cite(repo: Path, item: int, inventory: str, envelope: dict | None = None) -> dict:
    """Write the attestation beside the tree and return a manifest citing it,
    pinned to whatever the envelope binds."""
    envelope = envelope if envelope is not None else build_attestation(item, inventory)
    path = repo / "evidence" / f"item{item}.json"
    path.write_text(render_envelope(envelope))
    return {
        "block": "demo",
        "kind": "analog",
        "evidence": {
            str(item): {
                "file": str(path),
                "content_hash": envelope["provenance"]["input"]["content_hash"],
            }
        },
    }


def _graded(manifest: dict, item: int, repo_root: Path | None = None) -> dict:
    report = build_tier_report(
        manifest, repo_root=str(repo_root) if repo_root is not None else None
    )
    return next(row for row in report["items"] if row["id"] == item)


def _unverified(row: dict) -> list[dict]:
    return row["detail"]["artifact_binding"]["members"]


def _added(path: str) -> dict:
    return {
        "path": path,
        "content_hash": None,
        "status": "stale",
        "reason": "unattested_glob_match",
    }


def _copy_without_git(repo: Path, target: Path) -> dict:
    """A `.git`-less copy of ``repo`` and the same manifest re-pointed at it."""
    shutil.copytree(repo, target, ignore=shutil.ignore_patterns(".git"))
    envelope = json.loads((target / "evidence" / "item10.json").read_text())
    return _cite(target, 10, "", envelope)


def test_the_manifest_grade_refuses_a_tracked_file_a_hygiene_glob_gained(tmp_path):
    """The issue's reproduction: only a *tracked* match is a member, and once
    it is one the row is stale and names it."""
    repo, inventory = _hygiene_repo(tmp_path, ["README.md", {"glob": "records/*"}])
    manifest = _cite(repo, 10, inventory)
    assert _graded(manifest, 10)["status"] == "met"

    (repo / "records" / "late.md").write_text("# added after the attest\n")
    assert _graded(manifest, 10)["status"] == "met"

    _git("add", "records/late.md", cwd=repo)
    row = _graded(manifest, 10)
    assert (row["status"], row["reason"]) == ("unmet", "stale_evidence")
    assert _unverified(row) == [_added("records/late.md")]
    assert "klt signoff --attest" in row["detail"]["hint"]


def test_the_manifest_grade_refuses_a_tracked_file_a_sources_glob_gained(tmp_path):
    """Item 1 binds a set, so its inventory is the member `source` names."""
    repo, inventory = _sources_repo(tmp_path)
    manifest = _cite(repo, 1, inventory)
    assert _graded(manifest, 1)["status"] == "met"

    (repo / "design" / "bias.sch").write_text("v {xschem bias}\n")
    (repo / "design" / "amp.sch").write_text("v {xschem amp}\n")
    _git("add", "design", cwd=repo)
    row = _graded(manifest, 1)

    assert (row["status"], row["reason"]) == ("unmet", "stale_evidence")
    assert _unverified(row) == [_added("design/amp.sch"), _added("design/bias.sch")]


def test_the_text_report_names_the_added_file(tmp_path, capsys):
    repo, inventory = _hygiene_repo(tmp_path, [{"glob": "records/*.md"}])
    manifest_path = repo / "manifest.json"
    manifest_path.write_text(json.dumps(_cite(repo, 10, inventory)))
    (repo / "records" / "late.md").write_text("# added after the attest\n")
    _git("add", "records/late.md", cwd=repo)

    main(["signoff", "--manifest", str(manifest_path)])

    text = capsys.readouterr().out
    assert "member records/late.md: stale (unattested_glob_match)" in text


def test_an_edited_member_and_an_added_match_are_both_named(tmp_path):
    """One drifted recorded member and one unrecorded match: both rows, in
    the one member list the re-hash already reports."""
    repo, inventory = _hygiene_repo(tmp_path, [{"glob": "records/*.md"}])
    manifest = _cite(repo, 10, inventory)
    recorded = _hash_of(repo / "records" / "a.md")
    (repo / "records" / "a.md").write_text("# a, edited\n")
    (repo / "records" / "late.md").write_text("# added after the attest\n")
    _git("add", "records", cwd=repo)

    row = _graded(manifest, 10)

    assert (row["status"], row["reason"]) == ("unmet", "stale_evidence")
    assert _unverified(row) == [
        {"path": "records/a.md", "content_hash": recorded, "status": "stale"},
        _added("records/late.md"),
    ]


def test_an_item_9_glob_is_covered_through_the_producers_path_lists(tmp_path):
    """Nothing here names an item: the path lists are the producer's own
    table. ``--attest 9`` refuses a glob on this build, so the envelope is the
    literal-path one and the inventory is re-written to the glob that expands
    to the same two benches."""
    repo = _tracked_repo(tmp_path)
    pins = {
        "pdk": {"name": "sky130A", "revision": "0fe599b2afb6708d281543108caf8310"},
        "tools": {"ngspice": "42"},
    }
    bench = {"cold_start": {"argv": _OK}, "pins": pins}
    literal = ["records/a.md", "records/b.md"]
    envelope = build_attestation(9, _inv(repo, item=9, testbenches=literal, **bench))
    inventory = _inv(repo, item=9, testbenches=[{"glob": "records/*.md"}], **bench)
    envelope["provenance"]["input"]["content_hash"] = _hash_of(inventory)
    _commit(repo, "benches")
    manifest = _cite(repo, 9, inventory, envelope)
    assert _graded(manifest, 9)["status"] == "met"

    (repo / "records" / "late.md").write_text("# a bench nobody inventoried\n")
    _git("add", "records/late.md", cwd=repo)
    row = _graded(manifest, 9)

    assert (row["status"], row["reason"]) == ("unmet", "stale_evidence")
    assert _unverified(row) == [_added("records/late.md")]


@pytest.mark.parametrize(
    ("target", "reason", "added"),
    [
        ("records/z.md", "stale_evidence", [_added("records/z.md")]),
        ("elsewhere.txt", "unverifiable_provenance", []),
    ],
    ids=["still-matching", "moved-out"],
)
def test_a_renamed_member_is_named_under_both_names(tmp_path, target, reason, added):
    """The old name's recorded check no longer finds it (as before, and now
    saying why -- the staged move took it out of the index, #11247); a new
    name the glob still matches is, besides, an added match."""
    repo, inventory = _hygiene_repo(tmp_path, [{"glob": "records/*.md"}])
    manifest = _cite(repo, 10, inventory)
    recorded = _hash_of(repo / "records" / "a.md")
    _git("mv", "records/a.md", target, cwd=repo)

    row = _graded(manifest, 10)

    assert (row["status"], row["reason"]) == ("unmet", reason)
    assert _unverified(row) == [
        {
            "path": "records/a.md",
            "content_hash": recorded,
            "status": "unverifiable",
            "reason": "untracked",
        },
        *added,
    ]


@pytest.mark.parametrize("schema_version", [1, 2])
def test_an_inventory_without_globs_grades_as_before(tmp_path, schema_version):
    """No glob to expand: a new tracked neighbour is not a member, and the
    grade does not depend on git being there to list anything."""
    repo, inventory = _hygiene_repo(
        tmp_path, ["README.md", "records/a.md"], schema_version=schema_version
    )
    manifest = _cite(repo, 10, inventory)
    (repo / "records" / "late.md").write_text("# not inventoried\n")
    _git("add", "records/late.md", cwd=repo)

    row = _graded(manifest, 10)
    over_copy = _graded(
        _copy_without_git(repo, tmp_path / "copy"), 10, tmp_path / "copy"
    )

    assert row["status"] == "met"
    assert "detail" not in row or not row["detail"]
    assert over_copy["status"] == "met"


def test_a_hand_written_envelope_with_no_inventory_grades_as_before(tmp_path):
    """Its bound file is not an inventory and need not be JSON; nothing is
    read as one, in a checkout or over a `.git`-less copy."""
    repo, _ = _hygiene_repo(tmp_path, ["README.md"])
    envelope = {
        "schema_version": 1,
        "kind": "generic",
        "status": "pass",
        "t1_item": 10,
        "provenance": {
            "input": {
                "path": {"path": "README.md", "scope": "repo"},
                "content_hash": _hash_of(repo / "README.md"),
            }
        },
    }
    manifest = _cite(repo, 10, "", envelope)

    in_checkout = _graded(manifest, 10)
    over_copy = _graded(
        _copy_without_git(repo, tmp_path / "copy"), 10, tmp_path / "copy"
    )

    assert in_checkout["status"] == "met"
    assert over_copy["status"] == "met"


def _plain_copy(repo: Path, tmp_path: Path) -> tuple[dict, Path | None]:
    target = tmp_path / "copy"
    return _copy_without_git(repo, target), target


def _nested_copy(repo: Path, tmp_path: Path) -> tuple[dict, Path | None]:
    """Inside another repository, where `git ls-files` exits 0 and lists
    nothing -- which must not read as "the glob gained nothing"."""
    outer = tmp_path / "outer"
    outer.mkdir()
    _git("init", "-q", cwd=outer)
    target = outer / "vendor" / "copy"
    return _copy_without_git(repo, target), target


def _vendored_copy(repo: Path, tmp_path: Path) -> tuple[dict, Path | None]:
    """Committed into another repository: that index does list the copy's
    files, and it is still not the index the globs were attested against."""
    manifest, target = _nested_copy(repo, tmp_path)
    _git("config", "user.email", "t@example.com", cwd=tmp_path / "outer")
    _git("config", "user.name", "t", cwd=tmp_path / "outer")
    _commit(tmp_path / "outer", "vendor the copy")
    return manifest, target


def _broken_git_copy(repo: Path, tmp_path: Path) -> tuple[dict, Path | None]:
    """A `.git` entry with no repository behind it: discovered as the root,
    but git cannot list its files."""
    target = tmp_path / "copy"
    manifest = _copy_without_git(repo, target)
    (target / ".git").mkdir()
    return manifest, None


@pytest.mark.parametrize(
    "copy", [_plain_copy, _nested_copy, _vendored_copy, _broken_git_copy]
)
def test_a_glob_inventory_where_git_cannot_list_files_is_unverifiable(tmp_path, copy):
    """Expansion reads the git index and never the filesystem, so without an
    index of its own the copy cannot show the glob gained nothing."""
    repo, inventory = _hygiene_repo(tmp_path, ["README.md", {"glob": "records/*.md"}])
    in_checkout = _cite(repo, 10, inventory)
    assert _graded(in_checkout, 10)["status"] == "met"

    manifest, repo_root = copy(repo, tmp_path)
    row = _graded(manifest, 10, repo_root)

    assert (row["status"], row["reason"]) == ("unmet", "unverifiable_provenance")
    assert _unverified(row) == [
        {
            "path": "attest/item10.json",
            "content_hash": _hash_of(inventory),
            "status": "unverifiable",
            "reason": "glob_unlistable",
        }
    ]
    assert "git" in row["detail"]["hint"]


def _unbound_source(envelope: dict, repo: Path) -> None:
    envelope["source"] = "attest/elsewhere.json"


def _not_an_inventory(envelope: dict, repo: Path) -> None:
    envelope["provenance"]["input"] = {
        "path": {"path": "README.md", "scope": "repo"},
        "content_hash": _hash_of(repo / "README.md"),
    }


def _undeclared_binding(envelope: dict, repo: Path) -> None:
    envelope["provenance"]["input"]["path"] = "attest/item10.json"


@pytest.mark.parametrize(
    ("item", "forge", "named"),
    [
        (1, _unbound_source, "attest/elsewhere.json"),
        (10, _not_an_inventory, "README.md"),
        (10, _undeclared_binding, "attest/item10.json"),
    ],
)
def test_an_inventory_that_cannot_be_read_is_unverifiable(tmp_path, item, forge, named):
    """An envelope that records a glob-capable inventory but binds nothing
    readable as one is refused, never passed as "no globs found"."""
    repo, inventory = (
        _sources_repo(tmp_path)
        if item == 1
        else _hygiene_repo(tmp_path, ["README.md", {"glob": "records/*.md"}])
    )
    envelope = build_attestation(item, inventory)
    forge(envelope, repo)

    row = _graded(_cite(repo, item, inventory, envelope), item, repo)

    assert (row["status"], row["reason"]) == ("unmet", "unverifiable_provenance")
    unreadable = [m for m in _unverified(row) if m.get("reason")]
    assert [(m["path"], m["status"], m["reason"]) for m in unreadable] == [
        (named, "unverifiable", "inventory_unreadable")
    ]


def test_a_malformed_glob_in_the_bound_inventory_is_unverifiable(tmp_path):
    """Only a forged envelope reaches this (``--attest`` refuses the entry):
    a pattern that cannot be expanded is not "no match"."""
    repo, inventory = _hygiene_repo(tmp_path, ["README.md", {"glob": "records/*.md"}])
    envelope = build_attestation(10, inventory)
    Path(inventory).write_text(
        Path(inventory).read_text().replace("records/*.md", "/records/*.md")
    )
    _commit(repo, "forged")
    envelope["provenance"]["input"]["content_hash"] = _hash_of(inventory)

    row = _graded(_cite(repo, 10, inventory, envelope), 10)

    assert (row["status"], row["reason"]) == ("unmet", "unverifiable_provenance")
    assert [m["reason"] for m in _unverified(row)] == ["inventory_unreadable"]


def _another_role(envelope: dict) -> None:
    for check in _present(envelope):
        check["role"] = "testbench_dependency"


def _no_checks(envelope: dict) -> None:
    del envelope["attestation"]["checks"]


@pytest.mark.parametrize("forge", [_another_role, _no_checks])
def test_a_match_is_accounted_for_only_by_a_check_of_the_globs_role(tmp_path, forge):
    """A re-attest gives a file one ``present`` check per role it holds, so
    a path recorded under another role -- or not at all -- is unattested."""
    repo, inventory = _hygiene_repo(tmp_path, [{"glob": "records/*.md"}])
    envelope = build_attestation(10, inventory)
    forge(envelope)

    row = _graded(_cite(repo, 10, inventory, envelope), 10)

    assert (row["status"], row["reason"]) == ("unmet", "stale_evidence")
    unattested = [m for m in _unverified(row) if m.get("reason")]
    assert unattested == [_added("records/a.md"), _added("records/b.md")]


def test_a_bound_json_document_with_no_path_list_has_nothing_to_expand(tmp_path):
    """The bound file parses but is no inventory of globs: nothing to
    re-expand, so the grade is the one it had, git or no git."""
    repo, inventory = _hygiene_repo(tmp_path, ["README.md"])
    (repo / "checklist.json").write_text(json.dumps({"hygiene": "reviewed"}))
    _commit(repo, "checklist")
    envelope = build_attestation(10, inventory)
    envelope["provenance"]["input"] = {
        "path": {"path": "checklist.json", "scope": "repo"},
        "content_hash": _hash_of(repo / "checklist.json"),
    }
    manifest = _cite(repo, 10, inventory, envelope)

    over_copy = _graded(
        _copy_without_git(repo, tmp_path / "copy"), 10, tmp_path / "copy"
    )

    assert _graded(manifest, 10)["status"] == "met"
    assert over_copy["status"] == "met"


def test_an_inventory_resolved_with_no_repo_root_cannot_list_its_globs(tmp_path):
    """The resolver can hand back an inventory no root accounts for (bytes
    fetched from an artifact store, cited from outside any checkout): there
    is then no index to expand its globs from, and no detail to fill is
    fine."""
    repo, inventory = _hygiene_repo(tmp_path, [{"glob": "records/*.md"}])
    outside = tmp_path / "outside"
    outside.mkdir()
    resolution = {
        "envelope": build_attestation(10, inventory),
        "spec": {},
        "content_hash": _hash_of(inventory),
        "local_file": str(outside / "item10.json"),
    }

    rows = glob_module.unattested_members(
        resolution, None, lambda *_args: [inventory], None
    )

    assert [(row["status"], row["reason"]) for row in rows] == [
        ("unverifiable", "glob_unlistable")
    ]
