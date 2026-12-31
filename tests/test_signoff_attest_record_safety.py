"""``--records`` safety (issue #5945): a failed or misdirected write destroys
nothing, the manifest grader fails closed on an incomplete or unsupported
record format, a member checked under two roles is one line, and a candidate
audit can read the pins it is about to commit."""

from __future__ import annotations

import json
import os
import sys

import pytest

from klayout_tools import signoff_attest, signoff_publish
from klayout_tools import signoff_records as rec
from klayout_tools.cli import main
from klayout_tools.signoff_attest_carry import write_result
from test_signoff import _attest_repo, _inventory, _write_inventory
from test_signoff_attest_canonical_yaml import _repo as _yaml_repo
from test_signoff_attest_canonical_yaml import _yaml_inv
from test_signoff_attest_record_format import (
    _attest,
    _check,
    _committed,
    _lines,
    _records_path,
    _rewrite_lines,
)
from test_signoff_attest_record_grading import _graded, _verdict
from test_signoff_manifest_glob import _commit, _hygiene_repo


def _minted(tmp_path, capsys, hygiene=("README.md",)):
    repo, inventory = _hygiene_repo(tmp_path, list(hygiene))
    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    return repo, inventory, envelope


def _run(inventory, records, output) -> int:
    argv = ["signoff", "--attest", "10", "--inventory", str(inventory)]
    return main([*argv, "--records", str(records), "-o", str(output)])


def _pair(repo, envelope) -> tuple[bytes, bytes]:
    return _records_path(repo, 10).read_bytes(), envelope.read_bytes()


def _scratch(repo) -> list:
    return list(repo.rglob("*.tmp"))


# --- publication ------------------------------------------------------------ #


def test_classic_publication_reports_a_destination_that_became_unreadable(tmp_path):
    # A directory at the destination is a read error even for a privileged user.
    message = write_result({"t1_item": 9}, str(tmp_path), None)
    assert message and "could not read" in message and str(tmp_path) in message
    assert not list(tmp_path.iterdir())


def test_classic_writer_preserves_output_if_its_byte_comparison_fails(
    tmp_path, monkeypatch
):
    output = tmp_path / "env.json"
    output.write_bytes(b'{"kind":"generic"}')

    def failing_read(path, mode):
        if mode == "rb":
            raise PermissionError("read denied")
        return open(path, mode)

    monkeypatch.setattr(signoff_attest, "open", failing_read, raising=False)
    message = write_result({"t1_item": 9}, str(output), None)

    assert message and str(output) in message and "read denied" in message
    assert output.read_bytes() == b'{"kind":"generic"}'


def test_an_unwritable_envelope_destination_does_not_renew_the_records(
    tmp_path, capsys
):
    repo, inventory, envelope = _minted(tmp_path, capsys)
    before = _pair(repo, envelope)
    (repo / "README.md").write_text("edited\n")
    assert _check(10, inventory, envelope, capsys)[0] == 3
    blocked = repo / "evidence" / "blocked"
    blocked.mkdir()

    assert _run(inventory, _records_path(repo, 10), blocked) == 1

    assert _pair(repo, envelope) == before
    assert _check(10, inventory, envelope, capsys)[0] == 3
    assert not _scratch(repo)


@pytest.mark.parametrize("existing", [True, False])
def test_a_failed_envelope_rename_restores_the_records(
    tmp_path, capsys, monkeypatch, existing
):
    repo, inventory, envelope = _minted(tmp_path, capsys)
    before = _pair(repo, envelope)
    if not existing:
        _records_path(repo, 10).unlink()
    (repo / "README.md").write_text("edited\n")
    target = repo / "evidence" / "next.json"
    replace = os.replace

    def fail_envelope(source, destination, **kwargs):
        if os.path.basename(destination) == target.name:
            raise OSError(28, "No space left on device")
        replace(source, destination, **kwargs)

    monkeypatch.setattr(signoff_publish.os, "replace", fail_envelope)

    assert _run(inventory, _records_path(repo, 10), target) == 1

    assert str(target) in capsys.readouterr().err
    assert envelope.read_bytes() == before[1] and not target.exists()
    if existing:
        assert _records_path(repo, 10).read_bytes() == before[0]
    else:
        assert not _records_path(repo, 10).exists()
    assert not _scratch(repo)


def test_publishing_keeps_an_existing_file_mode(tmp_path, capsys):
    repo, inventory, envelope = _minted(tmp_path, capsys)
    records = _records_path(repo, 10)
    records.chmod(0o640)
    (repo / "README.md").write_text("edited\n")

    assert _run(inventory, records, envelope) == 0
    assert records.stat().st_mode & 0o777 == 0o640


# --- destinations that are attested inputs ---------------------------------- #


def _alias(repo, kind: str):
    source = repo / "README.md"
    if kind == "name":
        return source
    alias = repo / "attest" / "alias"
    if kind == "hardlink":
        os.link(source, alias)
    else:
        alias.symlink_to(source)
    return alias


@pytest.mark.parametrize(
    ("flag", "kind"),
    [
        ("--records", "name"),
        ("--records", "hardlink"),
        ("--output", "name"),
        ("--output", "hardlink"),
        ("--output", "symlink"),
    ],
)
def test_a_destination_that_is_an_attested_input_is_refused(
    tmp_path, capsys, flag, kind
):
    repo, inventory, envelope = _minted(tmp_path, capsys)
    before = _pair(repo, envelope)
    source = (repo / "README.md").read_bytes()
    alias = _alias(repo, kind)
    records = alias if flag == "--records" else _records_path(repo, 10)
    output = alias if flag == "--output" else envelope

    assert _run(inventory, records, output) == 1

    assert "attested input" in capsys.readouterr().err
    assert (repo / "README.md").read_bytes() == source
    assert _pair(repo, envelope) == before


def test_a_pin_owner_file_is_not_a_records_destination(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    owner = repo / "tools.json"
    owner.write_text('{"ngspice": "42"}\n')
    before = owner.read_bytes()
    pins = _inventory(9)["pins"]
    pins["tools"] = {"ngspice": {"from": "tools.json", "key": "ngspice"}}
    inventory = _write_inventory(repo, 9, _inventory(9, pins=pins))
    argv = ["signoff", "--attest", "9", "--inventory", inventory]
    output = repo / "evidence" / "item9.json"

    assert main([*argv, "--records", str(owner), "-o", str(output)]) == 1

    assert "attested input 'tools.json'" in capsys.readouterr().err
    assert owner.read_bytes() == before and not output.exists()


def test_records_and_output_may_not_be_hard_links_of_one_file(tmp_path, capsys):
    repo, inventory, envelope = _minted(tmp_path, capsys)
    alias = repo / "attest" / "alias"
    os.link(envelope, alias)
    before = envelope.read_bytes()

    assert _run(inventory, alias, envelope) == 1
    assert envelope.read_bytes() == before


# --- the manifest grader fails closed --------------------------------------- #


def _rewrite(envelope, mutate) -> None:
    document = json.loads(envelope.read_text())
    mutate(document)
    envelope.write_text(json.dumps(document, indent=2) + "\n")


_BROKEN_ENVELOPES = {
    "no-records-ref": lambda d: d["provenance"]["input"].pop("records"),
    "null-records-ref": lambda d: d["provenance"]["input"].update(records=None),
    "unscoped-records-ref": lambda d: d["provenance"]["input"]["records"].pop("scope"),
    "newer-format": lambda d: d["attestation"].update(record_format=3),
    "no-format": lambda d: d["attestation"].pop("record_format"),
    "no-format-no-ref": lambda d: (
        d["attestation"].pop("record_format"),
        d["provenance"]["input"].pop("records"),
    ),
    "paths-and-records": lambda d: d["provenance"]["input"].update(
        paths=[
            {
                "path": d["provenance"]["input"]["path"],
                "content_hash": d["provenance"]["input"]["content_hash"],
            }
        ]
    ),
    "no-coverage": lambda d: d["attestation"].pop("covered"),
    "empty-coverage": lambda d: d["attestation"].update(covered=[]),
    "malformed-coverage": lambda d: d["attestation"].update(covered="README.md"),
}


@pytest.mark.parametrize("name", sorted(_BROKEN_ENVELOPES))
def test_the_grader_refuses_an_incomplete_or_unsupported_envelope(
    tmp_path, capsys, name
):
    repo, _inventory_path, envelope = _minted(tmp_path, capsys)
    _commit(repo, "attestation")
    assert _verdict(_graded(repo, envelope, 10)) == ("met", None)
    _rewrite(envelope, _BROKEN_ENVELOPES[name])
    _commit(repo, "broken envelope")

    assert _verdict(_graded(repo, envelope, 10)) == (
        "unmet",
        "unverifiable_provenance",
    )


@pytest.mark.parametrize(
    "rule,field",
    [
        ("presence", "sha256"),
        ("presence", "select"),
        ("yaml", "select"),
        (None, "attest"),
        (None, "select"),
    ],
)
def test_null_record_fields_are_malformed_for_check_and_grader(
    tmp_path, capsys, rule, field
):
    repo = _attest_repo(tmp_path)
    (repo / "data.yml").write_text("value: 1\n")
    member = {"path": "data.yml", "attest": rule} if rule else "data.yml"
    inventory = _write_inventory(repo, 10, hygiene=[member])
    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    [line] = _lines(repo, 10)
    assert field not in line
    line[field] = None
    _rewrite_lines(repo, 10, [line])

    code, result = _check(10, inventory, envelope, capsys)

    assert (code, result["status"]) == (3, "drifted")
    assert result["drift"][0]["committed"] == "malformed"
    assert _verdict(_graded(repo, envelope, 10)) == ("unmet", "unverifiable_provenance")


def _as_presence(line):
    del line["sha256"]
    line["attest"] = "presence"


def _as_yaml(line):
    line["attest"] = "yaml"


@pytest.mark.parametrize("mutate", [_as_presence, _as_yaml])
def test_the_grader_refuses_a_rule_the_inventory_does_not_declare(
    tmp_path, capsys, mutate
):
    repo, _inventory_path, envelope = _minted(tmp_path, capsys)
    lines = _lines(repo, 10)
    mutate(next(line for line in lines if line["path"] == "README.md"))
    _rewrite_lines(repo, 10, lines)
    _commit(repo, "weakened line")

    row = _graded(repo, envelope, 10)

    assert _verdict(row) == ("unmet", "unverifiable_provenance")
    [member] = row["detail"]["artifact_binding"]["members"]
    assert (member["path"], member["reason"]) == ("README.md", "record_rule_mismatch")


@pytest.mark.parametrize("change", ["raw", "other-select"])
def test_the_grader_holds_a_yaml_line_to_its_declared_select(tmp_path, capsys, change):
    repo = _yaml_repo(tmp_path)
    inventory = _yaml_inv(repo, select="jobs.signoff")
    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    assert _verdict(_graded(repo, envelope, 10)) == ("met", None)
    lines = _lines(repo, 10)
    line = next(line for line in lines if line.get("attest") == "yaml")
    if change == "raw":
        del line["attest"], line["select"]
    else:
        line["select"] = "jobs.lint"
    _rewrite_lines(repo, 10, lines)

    row = _graded(repo, envelope, 10)

    assert _verdict(row) == ("unmet", "unverifiable_provenance")
    [member] = row["detail"]["artifact_binding"]["members"]
    assert member["reason"] == "record_rule_mismatch"


# --- one member, two roles -------------------------------------------------- #


def test_an_item9_dependency_that_is_also_a_bench_is_one_line(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    benches = [
        {"path": "tb/ota_ac.spice", "depends_on": ["tb/ota_tran.spice"]},
        "tb/ota_tran.spice",
    ]
    inventory = _write_inventory(repo, 9, _inventory(9, testbenches=benches))

    code, envelope = _attest(repo, 9, inventory, capsys)

    assert code == 0
    lines = _lines(repo, 9)
    assert [line["path"] for line in lines] == ["tb/ota_ac.spice", "tb/ota_tran.spice"]
    assert lines[0]["role"] == "testbench"
    assert len(lines[1]["role"]) == 2 and "testbench" in lines[1]["role"]
    assert _committed(envelope)["attestation"]["covered"] == [
        line["path"] for line in lines
    ]
    assert _check(9, inventory, envelope, capsys)[0] == 0
    assert _verdict(_graded(repo, envelope, 9)) == ("met", None)
    (repo / "tb" / "ota_tran.spice").write_text("* edited\n")
    assert _check(9, inventory, envelope, capsys)[0] == 3
    assert _verdict(_graded(repo, envelope, 9)) == ("unmet", "stale_evidence")


@pytest.mark.parametrize(
    "role", [[], ["a"], ["b", "a"], ["a", "a"], ["a", 1], "", None]
)
def test_a_malformed_role_is_a_malformed_records_file(role):
    line = {"path": "a", "role": role, "sha256": "0" * 64}
    assert rec.parse_records(rec.render_records([line], "inv.json")) is None


# --- a candidate audit reads the pins --------------------------------------- #

_PIN_AUDIT = """
import hashlib, json, os, sys
doc = json.load(open(os.environ["KLT_ATTEST_CANDIDATE"]))
with open(os.environ["KLT_ATTEST_CANDIDATE_RECORDS"]) as handle:
    lines = [json.loads(line) for line in handle if line.strip()][1:]  # owner
assert doc["attestation"]["covered"] == [line["path"] for line in lines]
for line in lines:
    digest = hashlib.sha256(open(line["path"], "rb").read()).hexdigest()
    sys.exit(3) if digest != line["sha256"] else None
"""


def test_a_candidate_audit_reads_the_pins_at_first_mint_and_renewal(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    audit = {"name": "pins", "argv": [sys.executable, "-c", _PIN_AUDIT]}
    inventory = _write_inventory(
        repo,
        10,
        _inventory(
            10, hygiene=["README.md"], checks=[{**audit, "takes_candidate": True}]
        ),
    )

    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    first = _records_path(repo, 10).read_bytes()
    assert _check(10, inventory, envelope, capsys)[0] == 0

    (repo / "README.md").write_text("edited\n")
    code, envelope = _attest(repo, 10, inventory, capsys)

    assert code == 0
    assert _records_path(repo, 10).read_bytes() != first
    assert _check(10, inventory, envelope, capsys)[0] == 0


def test_a_classic_audit_is_not_handed_a_records_candidate(tmp_path, monkeypatch):
    monkeypatch.setenv("KLT_ATTEST_CANDIDATE_RECORDS", "/inherited")
    repo = _attest_repo(tmp_path)
    probe = "import os, sys; sys.exit('KLT_ATTEST_CANDIDATE_RECORDS' in os.environ)"
    check = {"name": "p", "argv": [sys.executable, "-c", probe]}
    inventory = _write_inventory(
        repo, 10, _inventory(10, checks=[{**check, "takes_candidate": True}])
    )
    argv = ["signoff", "--attest", "10", "--inventory", inventory]

    assert main([*argv, "-o", str(repo / "evidence" / "item10.json")]) == 0
