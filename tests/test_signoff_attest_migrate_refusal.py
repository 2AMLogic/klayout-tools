"""``klt signoff --migrate-records`` refusals (issue #5947).

A classic citation is converted only when the conversion would be faithful
and the evidence is fresh. Every refusal here names the artifact, leaves
that citation's envelope, its records file and its manifest pin
byte-identical, exits ``3`` -- and still converts an eligible citation
beside it (``test_a_refusal_does_not_stop_an_eligible_citation``)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from helpers.signoff_record_git import commit_all as _commit
from helpers.signoff_record_git import git, init_repo
from klayout_tools import signoff_attest_migrate_convert as mig
from test_signoff import _attest_repo, _write_inventory
from test_signoff_attest_item1_recorded import _inventory as _recorded_inventory
from test_signoff_attest_item1_recorded import _repo as _recorded_repo
from test_signoff_attest_migrate import (
    _cite,
    _classic,
    _manifest_file,
    _migrate,
    _records,
    _tree,
)
from test_signoff_manifest_glob import _hygiene_repo


def _write(path: Path, edit) -> None:
    """Hand-edit a JSON artifact in place."""
    document = json.loads(path.read_text())
    edit(document)
    path.write_text(json.dumps(document, indent=2) + "\n")


def _refused(tmp_path, capsys, item: int, edit, *, repo=None, damage=None) -> dict:
    """Mint a classic ``item``, apply ``damage`` (an edit to the tree or the
    artifact) and ``edit`` to the manifest citation, migrate a manifest
    citing only it, and return the refusal record."""
    repo = repo or _attest_repo(tmp_path)
    inventory = _write_inventory(repo, item)
    classic = _classic(repo, capsys, item, inventory)
    citation = _cite(classic)
    damage(repo, classic) if damage else None
    edit(citation)
    manifest = _manifest_file(repo, {str(item): citation})
    before = _tree(repo)

    code, result = _migrate(manifest, capsys)

    assert (code, result["migrated_count"], result["refused_count"]) == (3, 0, 1)
    [record] = result["refused"]
    assert (record["item"], record["file"]) == (str(item), str(classic))
    assert _tree(repo) == before  # no records file appeared either
    return record


# --- stale evidence --------------------------------------------------------- #


@pytest.mark.parametrize(
    ("damage", "status"),
    [
        (lambda repo, classic: (repo / "LICENSE").write_text("edited\n"), "stale"),
        (lambda repo, classic: (repo / "LICENSE").unlink(), "unverifiable"),
    ],
    ids=["edited", "deleted"],
)
def test_a_member_that_no_longer_re_hashes_is_stale(tmp_path, capsys, damage, status):
    record = _refused(tmp_path, capsys, 10, lambda cite: None, damage=damage)

    assert record["reason"] == "stale_evidence"
    assert f"LICENSE ({status})" in record["detail"]
    assert "re-attest, then migrate" in record["detail"]


def test_a_member_the_index_does_not_track_cannot_be_graded(
    tmp_path, capsys, monkeypatch
):
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    _commit(repo, "base")

    def untrack(repo, classic):
        assert git(repo, "rm", "--cached", "-q", "LICENSE").returncode == 0

    record = _refused(
        tmp_path, capsys, 10, lambda cite: None, repo=repo, damage=untrack
    )

    assert record["reason"] == "stale_evidence"
    assert "LICENSE (unverifiable)" in record["detail"]


def test_a_stale_inventory_is_refused_before_any_pin_moves(tmp_path, capsys):
    def touch_inventory(repo, classic):
        path = repo / "attest" / "item10.json"
        path.write_text(path.read_text() + "\n")

    record = _refused(tmp_path, capsys, 10, lambda cite: None, damage=touch_inventory)

    assert record["reason"] == "stale_inventory"
    assert "re-hashes to" in record["detail"]


def test_a_manifest_pin_that_is_not_the_classic_input_hash_is_refused(tmp_path, capsys):
    record = _refused(
        tmp_path,
        capsys,
        10,
        lambda cite: cite.update(content_hash="sha256:" + "0" * 64),
    )

    assert record["reason"] == "stale_manifest_pin"
    assert "--repin" in record["detail"]


# --- failing, malformed or unsupported evidence ----------------------------- #


@pytest.mark.parametrize("mutation", ["status", "check", "empty"])
def test_a_failing_or_empty_attestation_is_refused(tmp_path, capsys, mutation):
    def fail(repo, classic):
        def edit(document):
            if mutation == "status":
                document["status"] = "fail"
            elif mutation == "check":
                document["attestation"]["checks"][0]["passed"] = False
            else:
                document["attestation"]["checks"] = []

        _write(classic, edit)

    record = _refused(tmp_path, capsys, 10, lambda cite: None, damage=fail)

    assert record["reason"] == (
        "malformed_evidence" if mutation == "empty" else "failing_attestation"
    )


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        ("source", "malformed_evidence"),
        ("paths", "malformed_evidence"),
        ("role", "malformed_evidence"),
        ("schema", "unsupported"),
        ("hash_algorithm", "unsupported"),
        ("attest", "unsupported"),
        ("duplicate", "unsupported"),
    ],
)
def test_malformed_or_unsupported_evidence_is_refused(
    tmp_path, capsys, mutation, reason
):
    def damage(repo, classic):
        def edit(document):
            checks = document["attestation"]["checks"]
            if mutation == "source":
                document.pop("source")
            elif mutation == "role":
                checks[0].pop("role")
            elif mutation == "paths":
                document["provenance"]["input"]["paths"].pop()
            elif mutation == "schema":
                document["schema_version"] = 99
            elif mutation == "hash_algorithm":
                document["attestation"]["hash_algorithm"] = "sha256-lines"
            elif mutation == "attest":
                checks[0]["attest"] = "toml"
            else:
                checks.append(dict(checks[-1]))

        _write(classic, edit)

    record = _refused(
        tmp_path,
        capsys,
        1 if mutation == "paths" else 10,
        lambda c: None,
        damage=damage,
    )

    assert record["reason"] == reason


def test_an_inventory_this_builds_records_mode_refuses_is_a_prerequisite(
    tmp_path, capsys, monkeypatch
):
    def refuse(*args, **kwargs):
        raise mig.AttestationError("Git sources require inventory schema_version 2")

    monkeypatch.setattr(mig, "_validated_inventory", refuse)

    record = _refused(tmp_path, capsys, 10, lambda cite: None)

    assert (record["reason"], record["detail"]) == (
        "unsupported",
        "Git sources require inventory schema_version 2",
    )


def test_item_1_recorded_freshness_names_the_artifact_and_the_check(tmp_path, capsys):
    repo = _recorded_repo(tmp_path)
    inventory = repo / "inv.json"
    inventory.write_text(json.dumps(_recorded_inventory(repo)))
    classic = _classic(repo, capsys, 1, str(inventory))
    citation = _cite(classic)
    manifest = _manifest_file(repo, {"1": citation})
    before = _tree(repo)

    code, result = _migrate(manifest, capsys)

    assert (code, result["refused_count"], _tree(repo) == before) == (3, 1, True)
    [record] = result["refused"]
    assert record["reason"] == "recorded_freshness"
    assert "derived artifact 'netlist/top.v'" in record["detail"]
    assert "declare 'check' instead" in record["detail"]
    assert "--check" in record["detail"]


# --- the records destination ------------------------------------------------ #


def test_a_records_path_held_by_another_file_is_refused(tmp_path, capsys):
    def occupy(repo, classic):
        _records(classic).write_text("not a records file\n")

    record = _refused(tmp_path, capsys, 10, lambda cite: None, damage=occupy)

    assert record["reason"] == "destination_refused"
    assert "is not a records file" in record["detail"]


def test_a_records_path_an_inventory_glob_would_swallow_is_refused(tmp_path, capsys):
    """Once tracked, that file would be an input of its own attestation."""
    repo, inventory = _hygiene_repo(tmp_path, [{"glob": "evidence/*"}])
    (repo / "evidence").mkdir(exist_ok=True)
    (repo / "evidence" / "note.md").write_text("# note\n")
    _commit(repo, "member")
    classic = _classic(repo, capsys, 10, inventory, name="classic10.json")
    manifest = _manifest_file(repo, {"10": _cite(classic)})

    code, result = _migrate(manifest, capsys)

    assert (code, result["refused"][0]["reason"]) == (3, "destination_refused")
    assert "inventory glob 'evidence/*'" in result["refused"][0]["detail"]
    assert json.loads(classic.read_text())["kind"] == "generic"
    assert not _records(classic).exists()


# --- a refusal does not stop an eligible citation --------------------------- #


def test_a_refusal_does_not_stop_an_eligible_citation(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    classic = _classic(repo, capsys, 10, inventory)
    eligible = _classic(
        repo, capsys, 1, _write_inventory(repo, 1), name="classic1.json"
    )
    eligible_pin = _cite(eligible)["content_hash"]
    (repo / "LICENSE").unlink()
    refused_bytes = classic.read_bytes()
    manifest = _manifest_file(repo, {"10": _cite(classic), "1": _cite(eligible)})

    code, result = _migrate(manifest, capsys)

    assert (
        code,
        result["status"],
        result["migrated_count"],
        result["refused_count"],
    ) == (
        3,
        "migrated",
        1,
        1,
    )
    assert result["migrated"][0]["item"] == "1"
    assert classic.read_bytes() == refused_bytes and not _records(classic).exists()
    assert json.loads(eligible.read_text())["kind"] == "generic-records"
    evidence = json.loads(Path(manifest).read_text())["evidence"]
    assert evidence["10"] == _cite(classic)
    assert evidence["1"]["content_hash"] != eligible_pin
    assert (
        evidence["1"]["content_hash"]
        == json.loads(eligible.read_text())["provenance"]["input"]["content_hash"]
    )


def test_an_inventory_that_cannot_be_read_is_refused(tmp_path, capsys):
    def lose_inventory(repo, classic):
        (repo / "attest" / "item10.json").unlink()

    record = _refused(tmp_path, capsys, 10, lambda cite: None, damage=lose_inventory)

    assert record["reason"] == "stale_inventory"
    assert "inventory not found" in record["detail"]


def test_an_envelope_outside_any_repository_is_refused(tmp_path, capsys):
    def leave_repository(repo, classic):
        shutil.rmtree(repo / ".git")

    record = _refused(tmp_path, capsys, 10, lambda cite: None, damage=leave_repository)

    assert (record["reason"], record["detail"]) == (
        "unsupported",
        "the envelope is not inside a git repository",
    )
