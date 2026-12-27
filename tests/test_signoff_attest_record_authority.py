"""Who decides what a records file may say (issue #5945).

The manifest-pinned inventory decides an item-1 record set -- its members,
its declared Git digests and its schema version. A records file belongs to
the one audit its owner line names. And no refresh may turn a record-format
envelope into a classic one, leaving its records file orphaned.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from helpers.signoff_item9 import make_repo
from helpers.signoff_record_git import commit_all as _commit
from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import init_repo
from klayout_tools import signoff_records as rec
from klayout_tools.cli import main
from klayout_tools.signoff_characterization import (
    characterization_attestation_disclosure,
)
from klayout_tools.signoff_publish import publish_together
from test_signoff import _attest_repo, _inventory, _write_inventory
from test_signoff_attest_item9_klt_pin import _attest_args, _set_version
from test_signoff_attest_record_format import (
    _attest,
    _check,
    _committed,
    _item1_inventory,
    _lines,
    _rewrite_lines,
)
from test_signoff_attest_record_grading import _graded, _verdict
from test_signoff_manifest_glob import _sources_repo


def _refusals(row: dict) -> list[tuple[object, str]]:
    members = row["detail"]["artifact_binding"]["members"]
    return [(member["path"], member["reason"]) for member in members]


# --- the pinned inventory is authoritative ---------------------------------- #


def test_a_member_the_inventory_does_not_declare_is_refused(tmp_path, capsys):
    """Present in both artifacts, so they agree with each other -- but not
    with the inventory."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1, _item1_inventory())
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0

    digest = hashlib.sha256((repo / "README.md").read_bytes()).hexdigest()
    extra = {"path": "README.md", "role": "source", "sha256": digest}
    _rewrite_lines(repo, 1, [*_lines(repo, 1), extra])
    body = _committed(envelope)
    body["attestation"]["covered"].append("README.md")
    envelope.write_text(json.dumps(body))

    row = _graded(repo, envelope, 1)
    assert _verdict(row) == ("unmet", "unverifiable_provenance")
    assert _refusals(row) == [("README.md", "records_surplus")]


def test_a_git_line_that_disagrees_with_the_declared_digest_is_refused(
    tmp_path, capsys, monkeypatch
):
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    (repo / "vendor").write_text("library\n")
    _commit(repo, "base")
    source = {
        "repo": ".",
        "commit": _git(repo, "rev-parse", "HEAD").stdout.strip(),
        "path": "vendor",
        "sha256": hashlib.sha256(b"library\n").hexdigest(),
    }
    declared = _inventory(1, schema_version=2, sources=[source])
    inventory = _write_inventory(repo, 1, declared)
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0

    # A re-pinned inventory whose own pin of the blob is not what was recorded.
    source["sha256"] = "0" * 64
    _write_inventory(repo, 1, declared)
    body = _committed(envelope)
    pinned = hashlib.sha256((repo / "attest" / "item1.json").read_bytes())
    body["provenance"]["input"]["content_hash"] = f"sha256:{pinned.hexdigest()}"
    envelope.write_text(json.dumps(body))
    _commit(repo, "conflicting pin")

    row = _graded(repo, envelope, 1)
    assert _verdict(row) == ("unmet", "unverifiable_provenance")
    [(member, reason)] = _refusals(row)
    assert (member["path"], reason) == ("vendor", "record_pin_mismatch")


@pytest.mark.parametrize("stated", [1, None, "2"])
def test_the_envelope_cannot_restate_the_inventory_schema_version(
    tmp_path, capsys, stated
):
    """A version-1 claim would skip the glob re-expansion."""
    repo, inventory = _sources_repo(tmp_path)
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0
    body = _committed(envelope)
    body["attestation"]["inventory_schema_version"] = stated
    envelope.write_text(json.dumps(body))
    (repo / "design" / "new.sch").write_text("new\n")
    _commit(repo, "stale schema claim")

    row = _graded(repo, envelope, 1)
    assert _verdict(row) == ("unmet", "unverifiable_provenance")
    assert [reason for _path, reason in _refusals(row)] == ["inventory_schema_mismatch"]


# --- a records file belongs to one audit ------------------------------------ #


def _two_audits(tmp_path):
    repo = _attest_repo(tmp_path)
    paths = []
    for name in ("first", "second"):
        path = repo / "attest" / f"{name}.json"
        checks = [{"name": name, "argv": _inventory(10)["checks"][0]["argv"]}]
        path.write_text(json.dumps(_inventory(10, checks=checks)))
        paths.append(str(path))
    return repo, paths


def _mint(repo, inventory: str, envelope: str, records: str = "shared") -> int:
    argv = ["signoff", "--attest", "10", "--inventory", inventory]
    argv += ["--records", str(repo / "attest" / records)]
    return main([*argv, "-o", str(repo / "evidence" / envelope)])


def test_a_second_audit_cannot_publish_over_the_first_ones_records(tmp_path, capsys):
    repo, (first, second) = _two_audits(tmp_path)
    assert _mint(repo, first, "first.json") == 0
    records = repo / "attest" / "shared"
    envelope = repo / "evidence" / "first.json"
    before = records.read_bytes(), envelope.read_bytes()
    (repo / "README.md").write_text("# edited\n")
    capsys.readouterr()

    assert _mint(repo, second, "second.json") == 1

    assert "attest/first.json" in capsys.readouterr().err
    assert (records.read_bytes(), envelope.read_bytes()) == before
    assert not (repo / "evidence" / "second.json").exists()
    assert _verdict(_graded(repo, envelope, 10)) == ("unmet", "stale_evidence")


def test_records_naming_another_audit_are_refused_by_check_and_grader(tmp_path, capsys):
    repo, (first, second) = _two_audits(tmp_path)
    assert _mint(repo, first, "first.json") == 0
    assert _mint(repo, second, "second.json", "other") == 0
    records = repo / "attest" / "shared"
    records.write_bytes((repo / "attest" / "other").read_bytes())
    envelope = repo / "evidence" / "first.json"
    capsys.readouterr()

    row = _graded(repo, envelope, 10)
    assert _verdict(row) == ("unmet", "unverifiable_provenance")
    assert [reason for _path, reason in _refusals(row)] == ["records_owner_mismatch"]
    code, result = _check(10, first, envelope, capsys)
    assert code == 3
    assert [entry["field"] for entry in result["drift"]] == [
        "records.attest/shared.inventory"
    ]


@pytest.mark.parametrize("content", ["notes\n", '{"path":"a"}\n', "\udcff"])
def test_a_file_that_is_no_records_file_is_not_replaced(tmp_path, capsys, content):
    repo, (first, _second) = _two_audits(tmp_path)
    records = repo / "attest" / "shared"
    records.write_bytes(content.encode("utf-8", "surrogateescape"))
    before = records.read_bytes()

    assert _mint(repo, first, "first.json") == 1

    assert "is not a records file" in capsys.readouterr().err
    assert records.read_bytes() == before


@pytest.mark.parametrize("damage", ["empty", "conflicted"])
def test_an_audit_can_renew_its_own_damaged_records(tmp_path, damage):
    repo, (first, _second) = _two_audits(tmp_path)
    assert _mint(repo, first, "first.json") == 0
    records = repo / "attest" / "shared"
    good = records.read_text()
    owner = good.splitlines(keepends=True)[0]
    records.write_text("" if damage == "empty" else owner + "<<<<<<< HEAD\n")

    assert _mint(repo, first, "first.json") == 0

    assert records.read_text() == good


# --- a refresh keeps the format --------------------------------------------- #


@pytest.mark.parametrize("flag", ["--update-tool-pin", "--skip-local-only"])
def test_a_refresh_never_turns_a_records_envelope_classic(
    tmp_path, capsys, monkeypatch, flag
):
    _set_version(monkeypatch, "0.9.0")
    repo = make_repo(tmp_path)
    args = _attest_args(repo, "0.9.0")
    records = repo / "attest" / "r"
    envelope = repo / "evidence" / "item9.json"
    assert main([*args, "--records", str(records), "-o", str(envelope)]) == 0
    inventory = repo / "attest" / "item9.json"
    files = (records, envelope, inventory)
    before = [path.read_bytes() for path in files]
    capsys.readouterr()

    assert main([*args, flag, "-o", str(envelope)]) != 0

    assert "record format" in capsys.readouterr().err
    assert [path.read_bytes() for path in files] == before


# --- smaller boundaries ----------------------------------------------------- #


def test_one_git_commit_in_two_letter_cases_is_a_duplicate_member():
    def line(commit):
        path = {"scope": "git", "repo": ".", "commit": commit, "path": "vendor"}
        return {"path": path, "role": "source", "sha256": "0" * 64}

    text = rec.render_records([line("a" * 40), line("A" * 40)], "inv.json")

    assert rec.parse_records(text) is None


def test_a_destination_name_at_the_filesystem_limit_is_published(tmp_path):
    target = tmp_path / ("r" * 255)

    assert publish_together([(str(target), b"new\n")]) is None

    assert target.read_bytes() == b"new\n"
    assert list(tmp_path.iterdir()) == [target]


def test_the_item_8_disclosure_names_the_record_format():
    attestation = {"producer": "p", "record_format": rec.RECORD_FORMAT}

    disclosure = characterization_attestation_disclosure({"attestation": attestation})

    assert disclosure["record_format"] == rec.RECORD_FORMAT
