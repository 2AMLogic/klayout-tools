"""Record-format identity rules (issue #5945): the records reference stays
inside the graded checkout, ``attestation.covered`` keeps a local file apart
from a pinned Git blob, a presence-only document a bench depends on is one
content line, and ``--check`` sees a file's real line endings."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools import signoff_records as rec
from klayout_tools.cli import main
from klayout_tools.signoff_input_set import _uncovered
from test_signoff import _attest_repo, _inventory, _write_inventory
from test_signoff_attest_record_format import (
    _attest,
    _check,
    _committed,
    _lines,
    _records_path,
)
from test_signoff_attest_record_grading import _drop_record, _graded, _verdict
from test_signoff_manifest_glob import _commit, _hygiene_repo


def _minted(tmp_path, capsys, hygiene=("README.md",)):
    repo, inventory = _hygiene_repo(tmp_path, list(hygiene))
    for name in hygiene[1:]:
        (repo / name).write_text(f"{name}\n")
    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    _commit(repo)
    return repo, inventory, envelope


def _repoint(envelope, records_path) -> None:
    doc = json.loads(envelope.read_text())
    doc["provenance"]["input"]["records"]["path"] = records_path
    envelope.write_text(json.dumps(doc))


# --- the records reference -------------------------------------------------- #


@pytest.mark.parametrize(
    "path",
    [
        "/abs/item.records",
        "../item.records",
        "a/../item.records",
        "./item.records",
        "a//b",
    ],
)
def test_a_non_canonical_records_reference_is_refused(tmp_path, capsys, path):
    repo, inventory, envelope = _minted(tmp_path, capsys)
    _repoint(envelope, path)

    with pytest.raises(ValueError, match="canonical repository-relative"):
        rec.declared_records(json.loads(envelope.read_text()))
    argv = ["signoff", "--attest", "10", "--inventory", str(inventory)]
    assert main([*argv, "--check", str(envelope)]) == 1
    assert "canonical repository-relative" in capsys.readouterr().err
    assert _verdict(_graded(repo, envelope, 10)) == (
        "unmet",
        "unverifiable_provenance",
    )


@pytest.mark.parametrize("link", ["file", "directory"])
def test_records_resolving_outside_the_checkout_are_not_read(tmp_path, capsys, link):
    repo, inventory, envelope = _minted(tmp_path, capsys)
    records = _records_path(repo, 10)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / records.name).write_bytes(records.read_bytes())
    if link == "file":
        records.unlink()
        records.symlink_to(outside / records.name)
    else:
        (repo / "linked").symlink_to(outside, target_is_directory=True)
        _repoint(envelope, f"linked/{records.name}")
    _commit(repo)

    argv = ["signoff", "--attest", "10", "--inventory", str(inventory)]
    assert main([*argv, "--check", str(envelope)]) == 1
    capsys.readouterr()
    assert _verdict(_graded(repo, envelope, 10)) == (
        "unmet",
        "unverifiable_provenance",
    )


# --- the coverage list ------------------------------------------------------ #


def _git_line():
    path = {"scope": "git", "repo": "vendor", "commit": "a" * 40, "path": "x.v"}
    return {"path": path, "role": "source", "sha256": "0" * 64}


def test_a_local_name_spelling_a_git_locator_stays_a_separate_member():
    git = _git_line()
    label = f"vendor@{'a' * 40}:x.v"
    local = {"path": label, "role": "source", "sha256": "0" * 64}
    envelope = {"attestation": {"covered": [local["path"], git["path"]]}}

    assert _uncovered(envelope, [local, git]) == []
    for kept, dropped in ((local, git), (git, local)):
        [member] = _uncovered(envelope, [kept])
        assert member["reason"] == "records_incomplete"
        assert member["path"] == dropped["path"]


@pytest.mark.parametrize(
    "covered", [[{"scope": "git"}], [{"scope": "repo", "path": "a"}], [""], [1]]
)
def test_a_malformed_coverage_entry_states_no_coverage(covered):
    [member] = _uncovered({"attestation": {"covered": covered}}, [_git_line()])
    assert member["reason"] == "records_coverage_unstated"


@pytest.mark.parametrize("member", ["design/ota.sch", "netlist/ota.spice"])
def test_classic_and_records_graders_refuse_narrowed_item1(tmp_path, capsys, member):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(
        repo,
        1,
        sources=[{"path": "./design/ota.sch", "attest": "content"}, "design/bias.sch"],
    )
    classic = repo / "evidence" / "classic.json"
    argv = ["signoff", "--attest", "1", "--inventory", inventory]
    assert main([*argv, "-o", str(classic)]) == 0
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0
    assert _verdict(_graded(repo, classic, 1)) == ("met", None)
    assert _verdict(_graded(repo, envelope, 1)) == ("met", None)

    classic_json = json.loads(classic.read_text())
    paths = classic_json["provenance"]["input"]["paths"]
    paths[:] = [entry for entry in paths if entry["path"]["path"] != member]
    checks = classic_json["attestation"]["checks"]
    checks[:] = [
        check
        for check in checks
        if not (check["check"] == "present" and check.get("path") == member)
    ]
    classic.write_text(json.dumps(classic_json))
    _drop_record(repo, envelope, member)

    assert _verdict(_graded(repo, classic, 1)) == ("unmet", "stale_evidence")
    row = _graded(repo, envelope, 1)
    assert _verdict(row) == ("unmet", "unverifiable_provenance")
    [gap] = row["detail"]["artifact_binding"]["members"]
    assert (gap["path"], gap["reason"]) == (member, "records_incomplete")


@pytest.mark.parametrize(
    "sources",
    [[], [None], ["../outside.sch"], [{"glob": "design/*.sch"}]],
    ids=["empty", "null", "outside", "glob-under-schema-1"],
)
def test_item1_records_require_readable_inventory_declarations(
    tmp_path, capsys, sources
):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1)
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0

    _write_inventory(repo, 1, sources=sources)
    body = json.loads(envelope.read_text())
    digest = hashlib.sha256(Path(inventory).read_bytes()).hexdigest()
    body["provenance"]["input"]["content_hash"] = f"sha256:{digest}"
    envelope.write_text(json.dumps(body))

    row = _graded(repo, envelope, 1)
    assert _verdict(row) == ("unmet", "unverifiable_provenance")
    [gap] = row["detail"]["artifact_binding"]["members"]
    assert gap["reason"] == "inventory_unreadable"


# --- presence-only documentation a bench depends on ------------------------- #


@pytest.mark.parametrize("edge", ["depends_on", "sources"])
def test_a_presence_document_a_bench_depends_on_is_one_content_line(
    tmp_path, capsys, edge
):
    repo = _attest_repo(tmp_path)
    benches = [
        {"path": "tb/ota_ac.spice", edge: ["README.md"]},
        "tb/ota_tran.spice",
    ]
    inventory = _write_inventory(
        repo,
        9,
        _inventory(
            9,
            testbenches=benches,
            documentation=[{"path": "README.md", "attest": "presence"}],
        ),
    )
    code, envelope = _attest(repo, 9, inventory, capsys)

    assert code == 0
    [line] = [line for line in _lines(repo, 9) if line["path"] == "README.md"]
    assert "attest" not in line
    assert (
        line["sha256"] == hashlib.sha256((repo / "README.md").read_bytes()).hexdigest()
    )
    assert "documentation" in line["role"] and len(line["role"]) == 2
    assert "README.md" in _committed(envelope)["attestation"]["covered"]
    assert _check(9, inventory, envelope, capsys)[0] == 0
    assert _verdict(_graded(repo, envelope, 9)) == ("met", None)
    (repo / "README.md").write_text("edited\n")
    assert _check(9, inventory, envelope, capsys)[0] == 3
    assert _verdict(_graded(repo, envelope, 9)) == ("unmet", "stale_evidence")


def test_two_content_rules_for_one_member_are_refused():
    checks = [
        {"check": "present", "role": role, "path": "a", "passed": True,
         "content_hash": f"sha256:{digit * 64}"}
        for role, digit in (("source", "0"), ("testbench_dependency", "1"))
    ]  # fmt: skip
    with pytest.raises(rec.AttestationError, match="two different record lines"):
        rec.lines_from_checks(checks)


# --- line endings ----------------------------------------------------------- #


@pytest.mark.parametrize(("ending", "expected"), [(b"\n", 0), (b"\r\n", 0), (b"\r", 3)])
def test_check_accepts_lf_and_crlf_and_reports_bare_cr(
    tmp_path, capsys, ending, expected
):
    hygiene = ("README.md", "LICENSE", "CHANGELOG.md")
    repo, inventory, envelope = _minted(tmp_path, capsys, hygiene)
    records = _records_path(repo, 10)
    records.write_bytes(records.read_bytes().replace(b"\n", ending))

    code, checked = _check(10, inventory, envelope, capsys)

    assert code == expected
    if expected:
        [entry] = checked["drift"]
        assert entry["committed"] == "non-canonical bytes"
