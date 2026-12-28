"""Who decides what a records file may say (issue #5945).

The manifest-pinned inventory decides an item-1 record set -- its members,
its declared Git digests and its schema version. A records file belongs to
the one audit its owner line names. And no refresh may turn a record-format
envelope into a classic one, leaving its records file orphaned.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from helpers.signoff_item9 import OK_ARGV, PINS, make_inventory, make_repo
from helpers.signoff_record_git import commit_all as _commit
from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import init_repo
from klayout_tools import signoff_attest
from klayout_tools import signoff_records as rec
from klayout_tools.cli import main
from klayout_tools.signoff_characterization import (
    characterization_attestation_disclosure,
)
from klayout_tools.signoff_publish import publish_together
from test_signoff import _attest_repo, _inventory, _write_inventory
from test_signoff_attest_item2 import _write_gds
from test_signoff_attest_item9_klt_pin import _set_version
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


def _records_pair(tmp_path, monkeypatch, *, cold_start=None):
    """A minted item-9 record-format pair over ``make_repo``'s tree and the
    argv that minted it: ``(repo, args, records, envelope, inventory)``.
    ``cold_start`` replaces the inventory's passing cold-start command."""
    _set_version(monkeypatch, "0.9.0")
    repo = make_repo(tmp_path)
    inventory = Path(
        make_inventory(
            repo,
            pins={**PINS, "tools": {**PINS["tools"], "klt": "0.9.0"}},
            testbenches=["tb/a.spice"],
            cold_start=cold_start or {"argv": OK_ARGV},
        )
    )
    args = ["signoff", "--attest", "9", "--inventory", str(inventory)]
    records, envelope = repo / "attest" / "r", repo / "evidence" / "item9.json"
    assert main([*args, "--records", str(records), "-o", str(envelope)]) == 0
    return repo, args, records, envelope, inventory


@pytest.mark.parametrize(
    ("flag", "exit_code"),
    [("--update-tool-pin", 2), ("--skip-local-only", 1), (None, 1)],
)
def test_a_refresh_never_turns_a_records_envelope_classic(
    tmp_path, capsys, monkeypatch, flag, exit_code
):
    """``None`` is the plain re-attest (issue #11724): the pre-#5945 refresh
    command, which used to write a classic envelope over the pair."""
    _repo, args, records, envelope, inventory = _records_pair(tmp_path, monkeypatch)
    files = (records, envelope, inventory)
    before = [path.read_bytes() for path in files]
    capsys.readouterr()
    refresh = [flag] if flag else []

    assert main([*args, *refresh, "-o", str(envelope)]) == exit_code

    err = capsys.readouterr().err
    assert "record format" in err and str(envelope) in err
    assert [path.read_bytes() for path in files] == before


@pytest.mark.parametrize(
    ("flag", "exit_code"),
    [(None, 1), ("--skip-local-only", 1), ("--update-tool-pin", 2)],
)
def test_records_published_during_a_classic_refresh_survive(
    tmp_path, monkeypatch, capsys, flag, exit_code
):
    _repo, args, records, envelope, inventory = _records_pair(tmp_path, monkeypatch)
    files = (envelope, records, inventory)
    expected = [path.read_bytes() for path in files]
    envelope.unlink()
    records.unlink()
    assert main([*args, "-o", str(envelope)]) == 0
    assert _committed(envelope)["kind"] == "generic"

    # Let a real --records invocation finish after the classic run's initial
    # format check, while that run is preparing its inventory commands.
    new_runner = signoff_attest.new_command_runner

    def publish_before_checks_finish():
        monkeypatch.setattr(signoff_attest, "new_command_runner", new_runner)
        with monkeypatch.context() as publisher:
            _set_version(publisher, "0.9.0")
            assert main([*args, "--records", str(records), "-o", str(envelope)]) == 0
        assert [path.read_bytes() for path in files] == expected
        capsys.readouterr()
        return new_runner()

    monkeypatch.setattr(
        signoff_attest, "new_command_runner", publish_before_checks_finish
    )
    if flag == "--update-tool-pin":
        _set_version(monkeypatch, "0.9.1")  # Also protect the pending inventory edit.
    refresh = [flag] if flag else []
    assert main([*args, *refresh, "-o", str(envelope)]) == exit_code

    result = capsys.readouterr()
    assert not result.out
    assert "record format" in result.err and str(envelope) in result.err
    assert [path.read_bytes() for path in files] == expected


def test_unreadable_output_is_refused_before_any_inventory_command(
    tmp_path, monkeypatch, capsys
):
    marker = tmp_path / "ran"
    command = [sys.executable, "-c", f"open({str(marker)!r}, 'w')"]
    _repo, args, records, envelope, inventory = _records_pair(
        tmp_path, monkeypatch, cold_start={"argv": command}
    )
    marker.unlink()
    files = (envelope, records, inventory)
    before = [path.read_bytes() for path in files]
    envelope.chmod(0o200)
    try:
        if os.access(envelope, os.R_OK):
            pytest.skip("requires an owner that cannot read a write-only file")
        capsys.readouterr()
        assert main([*args, "-o", str(envelope), "--format", "json"]) == 1
        result = capsys.readouterr()
        assert not result.out
        message = json.loads(result.err)["error"]["message"]
        assert str(envelope) in message and "read" in message
        assert not marker.exists()
    finally:
        envelope.chmod(0o600)
    assert [path.read_bytes() for path in files] == before


def test_the_plain_refresh_refusal_names_the_records_remedy(
    tmp_path, capsys, monkeypatch
):
    _repo, args, _records, envelope, _inventory = _records_pair(tmp_path, monkeypatch)
    capsys.readouterr()

    assert main([*args, "-o", str(envelope), "--format", "json"]) == 1

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert message == (
        f"--output '{envelope}' is in record format; re-attesting it without "
        "--records would write a classic envelope over it and orphan its "
        "records file -- pass --records <file> to renew the pair, or remove "
        "the old envelope to write a classic one. Nothing was written"
    )


def test_the_plain_refresh_refusal_comes_before_any_inventory_command_runs(
    tmp_path, capsys, monkeypatch
):
    marker = tmp_path / "ran"
    touching = [sys.executable, "-c", f"open('{marker}', 'w')"]
    _repo, args, _records, envelope, _inventory = _records_pair(
        tmp_path, monkeypatch, cold_start={"argv": touching}
    )
    assert marker.exists()
    marker.unlink()
    capsys.readouterr()

    assert main([*args, "-o", str(envelope)]) == 1

    assert not marker.exists()
    assert _committed(envelope)["kind"] == "generic-records"


@pytest.mark.parametrize("carry", [False, True])
def test_the_stream_item_is_refused_too_and_not_sent_to_records(
    tmp_path, capsys, monkeypatch, carry
):
    """Item 2 writes no record format, so over a records envelope it cannot
    renew the pair; its refusal offers the way out, not ``--records``."""
    repo, _args, records, envelope, _inventory = _records_pair(tmp_path, monkeypatch)
    (repo / "layout").mkdir()
    stream = _write_gds(repo / "layout" / "top.gds")
    before = records.read_bytes(), envelope.read_bytes()
    capsys.readouterr()

    flags = ["--skip-local-only"] if carry else []
    assert (
        main(
            ["signoff", "--attest", "2", "--input", stream, "-o", str(envelope), *flags]
        )
        == 1
    )

    err = capsys.readouterr().err
    assert "record format" in err and str(envelope) in err
    assert "--records" not in err
    if carry:
        assert "committed stream envelope" in err
    assert (records.read_bytes(), envelope.read_bytes()) == before


@pytest.mark.parametrize("damage", ["unsupported", "half-declared"])
def test_a_records_envelope_this_build_cannot_read_is_not_downgraded_either(
    tmp_path, capsys, monkeypatch, damage
):
    _repo, args, records, envelope, _inventory = _records_pair(tmp_path, monkeypatch)
    body = _committed(envelope)
    if damage == "unsupported":
        body["attestation"]["record_format"] = 3
    else:
        del body["attestation"]["record_format"]
    envelope.write_text(json.dumps(body))
    before = records.read_bytes(), envelope.read_bytes()
    capsys.readouterr()

    assert main([*args, "-o", str(envelope)]) == 1

    assert "record format" in capsys.readouterr().err
    assert (records.read_bytes(), envelope.read_bytes()) == before


@pytest.mark.parametrize("existing", ["absent", "classic", "unparseable"])
def test_a_plain_reattest_still_writes_to_anything_but_a_records_envelope(
    tmp_path, capsys, monkeypatch, existing
):
    repo, args, _records, _envelope, _inventory = _records_pair(tmp_path, monkeypatch)
    output = repo / "evidence" / "other.json"
    if existing == "classic":
        assert main([*args, "-o", str(output)]) == 0
    elif existing == "unparseable":
        output.write_text("not an envelope\n")
    capsys.readouterr()

    assert main([*args, "-o", str(output)]) == 0

    assert _committed(output)["kind"] == "generic"


def test_a_gzip_records_envelope_can_be_checked_but_not_downgraded(
    tmp_path, capsys, monkeypatch
):
    _repo, args, records, envelope, _inventory = _records_pair(tmp_path, monkeypatch)
    envelope.write_bytes(gzip.compress(envelope.read_bytes()))
    before = envelope.read_bytes(), records.read_bytes()
    assert main([*args, "--check", str(envelope)]) == 0
    capsys.readouterr()

    assert main([*args, "-o", str(envelope)]) == 1

    assert "record format" in capsys.readouterr().err
    assert (envelope.read_bytes(), records.read_bytes()) == before


def test_records_renews_the_pair_and_check_still_reads_it(tmp_path, monkeypatch):
    _repo, args, records, envelope, _inventory = _records_pair(tmp_path, monkeypatch)

    assert main([*args, "--records", str(records), "-o", str(envelope)]) == 0
    assert main([*args, "--check", str(envelope)]) == 0

    assert _committed(envelope)["kind"] == "generic-records"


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
