"""``klt signoff --attest --records`` at its edges (issue #5945): a grader
that predates records files, an empty ``--records`` name, a destination an
inventory glob would swallow, and file names that are not UTF-8."""

from __future__ import annotations

import json
import os
import sys

import pytest

from klayout_tools import signoff_classify
from klayout_tools import signoff_records as rec
from klayout_tools.cli import main
from klayout_tools.signoff_attest import AttestationError, build_attestation
from klayout_tools.signoff_attest_carry import destination_glob_problem
from test_signoff import _attest_repo, _inventory, _write_inventory
from test_signoff_attest_record_format import (
    _attest,
    _check,
    _committed,
    _lines,
    _records_path,
)
from test_signoff_attest_record_grading import _graded, _verdict
from test_signoff_manifest_glob import _commit, _hygiene_repo


def _records_argv(inventory: str, records: str, output: str) -> list[str]:
    head = ["signoff", "--attest", "10", "--inventory", inventory]
    return [*head, "--records", records, "-o", output]


@pytest.fixture
def item10(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    return repo, inventory, envelope


# --- a grader that predates records files ----------------------------------- #


def test_a_grader_without_record_format_support_refuses_the_envelope(
    item10, monkeypatch
):
    repo, _inventory_path, envelope = item10
    assert _committed(envelope)["kind"] == "generic-records"
    assert _verdict(_graded(repo, envelope, 10)) == ("met", None)

    # An older build knows no such kind: its classifier never sees "generic".
    monkeypatch.setattr(signoff_classify, "RECORDS_ENVELOPE_KIND", None)

    assert _verdict(_graded(repo, envelope, 10)) == (
        "unmet",
        "unrecognized_envelope",
    )


def test_a_classic_envelope_keeps_the_kind_older_graders_read(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    envelope = repo / "evidence" / "item10.json"
    argv = ["signoff", "--attest", "10", "--inventory", inventory]
    assert main([*argv, "-o", str(envelope)]) == 0
    capsys.readouterr()

    assert _committed(envelope)["kind"] == "generic"
    assert _verdict(_graded(repo, envelope, 10)) == ("met", None)


@pytest.mark.parametrize("kind", ["generic", None])
def test_a_record_format_under_another_kind_is_never_met(item10, kind):
    repo, _inventory_path, envelope = item10
    document = _committed(envelope)
    document["kind"] = kind
    envelope.write_text(json.dumps(document))

    assert _graded(repo, envelope, 10)["status"] == "unmet"
    with pytest.raises(ValueError, match="record_format"):
        rec.declared_records(document)


# --- an empty --records name ------------------------------------------------ #


@pytest.mark.parametrize("records", ["", "."])
def test_a_records_argument_naming_no_file_leaves_the_pair_alone(
    item10, capsys, monkeypatch, records
):
    repo, inventory, envelope = item10
    before = (envelope.read_bytes(), _records_path(repo, 10).read_bytes())
    monkeypatch.chdir(repo)

    code = main(_records_argv(inventory, records, str(envelope)))

    assert code == 1
    assert "file name" in capsys.readouterr().err
    assert (envelope.read_bytes(), _records_path(repo, 10).read_bytes()) == before


def test_the_producer_refuses_an_empty_records_name(tmp_path):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)

    with pytest.raises(AttestationError, match="not a file name"):
        build_attestation(10, inventory, records="")


# --- a destination an inventory glob would swallow -------------------------- #


@pytest.mark.parametrize(
    ("records", "output"),
    [
        ("records/attested.ndjson", "evidence/item10.json"),
        ("attest/item10.records", "records/item10.json"),
    ],
)
def test_a_destination_matching_an_inventory_glob_is_refused_before_writing(
    tmp_path, capsys, records, output
):
    repo, inventory = _hygiene_repo(tmp_path, [{"glob": "records/*"}])
    (repo / "records").mkdir(exist_ok=True)
    for name in ("a.md", "b.md"):
        (repo / "records" / name).write_text(f"# {name}\n")
    _commit(repo, "members")

    code = main(_records_argv(inventory, str(repo / records), str(repo / output)))

    assert code == 1
    assert "inventory glob 'records/*'" in capsys.readouterr().err
    assert not (repo / records).exists()
    assert not (repo / output).exists()


def test_an_inventory_gone_before_publication_is_refused(tmp_path):
    repo = _attest_repo(tmp_path)
    result = {"records": {"path": "attest/r"}, "source": "attest/gone.json"}

    problem = destination_glob_problem(
        result, str(repo / "attest" / "r"), str(repo / "evidence" / "e.json")
    )

    assert problem is not None and "gone.json" in problem


# --- names that are not UTF-8 ----------------------------------------------- #


@pytest.mark.skipif(sys.platform != "linux", reason="needs byte file names")
def test_a_non_utf8_file_name_is_attested_checked_and_graded(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    name = os.fsdecode(b"caf\xe9.md")
    (repo / name).write_text("# latin-1 name\n")
    inventory = _write_inventory(repo, 10, _inventory(10, hygiene=["README.md", name]))

    code, envelope = _attest(repo, 10, inventory, capsys)

    assert code == 0
    assert [line["path"] for line in _lines(repo, 10)] == ["README.md", name]
    assert _check(10, inventory, envelope, capsys)[0] == 0
    assert _verdict(_graded(repo, envelope, 10)) == ("met", None)


def test_a_string_no_file_name_decodes_to_is_a_diagnostic(tmp_path):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10, _inventory(10, hygiene=["bad\ud800"]))

    with pytest.raises(AttestationError, match="not a possible file name"):
        build_attestation(10, inventory, records=str(repo / "attest" / "r"))

    line = {"path": "bad\ud800", "role": "hygiene", "attest": "presence"}
    assert rec.parse_records(rec.render_records([line], "inv.json")) is None
