"""``klt signoff --attest --records``: the mergeable record format (issue #5945).

One line per covered file in a records file, no committed aggregate or
count, a judgment-only envelope pinned to the inventory -- and the gate
unchanged: a covered file whose line was not renewed fails ``--check``.
Grader agreement and the real-git merge live in
``test_signoff_attest_record_grading.py``; the classic format is covered by
the other ``test_signoff_attest_*`` files, which this change leaves alone."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from klayout_tools import signoff_records as rec
from klayout_tools.cli import main
from klayout_tools.signoff_attest import AttestationError, build_attestation
from test_signoff import _OK, _attest_repo, _hash_of, _inventory, _write_inventory
from test_signoff_attest_item8 import _digital_inventory
from test_signoff_attest_item8 import _repo as _item8_repo

RECORDS = "attest/item{item}.records"


def _derived(**extra) -> dict:
    return {"path": "netlist/ota.spice", "generator": "klt netlist", **extra}


def _item1_inventory(**derived_extra) -> dict:
    return _inventory(
        1, derived=[_derived(**(derived_extra or {"check": {"argv": _OK}}))]
    )


def _records_path(repo: Path, item: int) -> Path:
    return repo / RECORDS.format(item=item)


def _attest(repo: Path, item: int, inventory: str, capsys=None) -> tuple[int, Path]:
    envelope = repo / "evidence" / f"item{item}.json"
    code = main(
        [
            "signoff",
            "--attest",
            str(item),
            "--inventory",
            inventory,
            "--records",
            str(_records_path(repo, item)),
            "-o",
            str(envelope),
        ]
    )
    if capsys is not None:
        capsys.readouterr()
    return code, envelope


def _check(item: int, inventory: str, envelope: Path, capsys) -> tuple[int, dict]:
    code = main(
        [
            "signoff",
            "--attest",
            str(item),
            "--inventory",
            inventory,
            "--check",
            str(envelope),
            "--format",
            "json",
        ]
    )
    return code, json.loads(capsys.readouterr().out)


def _lines(repo: Path, item: int) -> list[dict]:
    return rec.parse_records(_records_path(repo, item).read_text()) or []


def _rewrite_lines(repo: Path, item: int, lines: list[dict]) -> None:
    """Replace the minted records file's member lines, keeping its owner."""
    path = _records_path(repo, item)
    path.write_text(rec.render_records(lines, rec.records_owner(path.read_text())))


def _line_text(line: dict) -> str:
    """One more member line, as appended to an existing records file."""
    return "\n" + json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n"


def _committed(envelope: Path) -> dict:
    return json.loads(envelope.read_text())


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def item1(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1, _item1_inventory())
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0
    return repo, inventory, envelope


# --- the two committed artifacts -------------------------------------------- #


def test_records_file_has_one_sorted_line_per_covered_file(item1):
    repo, _inventory_path, _envelope = item1

    lines = _lines(repo, 1)

    assert [line["path"] for line in lines] == [
        "design/bias.sch",
        "design/ota.sch",
        "netlist/ota.spice",
    ]
    assert [line["role"] for line in lines] == ["source", "source", "derived"]
    assert all(set(line) == {"path", "role", "sha256"} for line in lines)
    assert lines[1]["sha256"] == _hash_of(repo / "design" / "ota.sch").split(":")[1]
    text = _records_path(repo, 1).read_text()
    assert rec.records_owner(text) == _committed(item1[2])["source"]
    assert text == rec.render_records(lines, rec.records_owner(text))
    assert len(text.split("\n\n")) == len(lines) + 1
    assert text.endswith("}\n")
    assert text.isascii()


def test_committed_envelope_carries_no_aggregate_or_count(item1):
    repo, inventory, envelope = item1

    doc = _committed(envelope)

    attestation = doc["attestation"]
    assert attestation["record_format"] == rec.RECORD_FORMAT
    assert "check_count" not in attestation
    assert "passed_count" not in attestation
    assert not any(check["check"] == "present" for check in attestation["checks"])
    assert doc["summary"] == (
        "T1 item 1 (Design sources): attestation checks passed (klt signoff --attest)"
    )
    # The manifest pin is the judgment record's own hash, never a digest over
    # the covered files: editing one moves no byte of this envelope.
    assert doc["provenance"]["input"] == {
        "path": {"path": "attest/item1.json", "scope": "repo"},
        "content_hash": _hash_of(inventory),
        "records": {"path": RECORDS.format(item=1), "scope": "repo"},
    }
    assert doc["status"] == "pass"
    # What was covered is the envelope's to state -- paths only, never a digest.
    assert doc["attestation"]["covered"] == [
        "design/bias.sch",
        "design/ota.sch",
        "netlist/ota.spice",
    ]
    assert not any("sha256" in check for check in doc["attestation"]["checks"])


def test_judgment_checks_are_keyed_by_a_stable_id_and_sorted(tmp_path):
    repo = _item8_repo(tmp_path)
    inventory_path = repo / "inventory.json"
    inventory_path.write_text(json.dumps(_digital_inventory()))

    result = build_attestation(
        8, str(inventory_path), None, records=str(repo / RECORDS.format(item=8))
    )

    checks = result["attestation"]["checks"]
    judgment = [check for check in checks if check["check"] != "present"]
    assert judgment and all("id" in check for check in judgment)
    assert not any("id" in check for check in checks if check["check"] == "present")
    ids = [check["id"] for check in rec.committed_view(result)["attestation"]["checks"]]
    assert ids == sorted(ids, key=lambda value: value.encode("utf-8"))
    assert len(set(ids)) == len(ids)
    assert "metric:digital:corner=tt:metric=fmax" in ids
    assert "citation:spec_row:row=gain" in ids
    assert "envelope:evidence:path=evidence/sim_tt.json" in ids


def test_live_result_recomputes_the_counts_and_names_the_records(item1):
    repo, inventory, _envelope = item1

    result = build_attestation(1, inventory, None, records=str(_records_path(repo, 1)))

    attestation = result["attestation"]
    assert attestation["check_count"] == attestation["passed_count"] > 0
    assert any(check["check"] == "present" for check in attestation["checks"])
    assert (
        f"{attestation['passed_count']}/{attestation['check_count']}"
        in result["summary"]
    )
    assert result["provenance"]["input"]["records"] == {
        "path": RECORDS.format(item=1),
        "scope": "repo",
    }
    assert [line["path"] for line in result["records"]["lines"]] == [
        line["path"] for line in _lines(repo, 1)
    ]
    assert result["records"]["path"] == RECORDS.format(item=1)


def test_classic_envelope_is_unchanged_by_this_format(tmp_path):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1)

    envelope = build_attestation(1, inventory)

    assert "record_format" not in envelope["attestation"]
    assert "records" not in envelope
    assert "paths" in envelope["provenance"]["input"]
    assert "id" not in json.dumps(envelope["attestation"])


# --- entry modes and git sources on the records side ------------------------ #


def test_presence_and_yaml_entries_get_lines_naming_their_rule(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    (repo / ".github/workflows/ci.yml").write_text("jobs:\n  a: {runs-on: x}\n")
    inventory = _write_inventory(
        repo,
        10,
        hygiene=[
            "README.md",
            {"path": "LICENSE", "attest": "presence"},
            {"path": ".github/workflows/ci.yml", "attest": "yaml", "select": "jobs.a"},
        ],
    )
    code, _envelope = _attest(repo, 10, inventory, capsys)

    assert code == 0
    by_path = {line["path"]: line for line in _lines(repo, 10)}
    assert set(by_path) == {"README.md", "LICENSE", ".github/workflows/ci.yml"}
    assert by_path["LICENSE"] == {
        "path": "LICENSE",
        "role": "hygiene",
        "attest": "presence",
    }
    yaml_line = by_path[".github/workflows/ci.yml"]
    assert yaml_line["attest"] == "yaml"
    assert yaml_line["select"] == "jobs.a"
    assert "sha256" in yaml_line
    assert "raw_content_hash" not in yaml_line  # informational, never committed here


def test_pinned_git_source_gets_its_own_line_after_the_local_ones(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    (repo / ".git").rmdir()
    assert _git(repo, "init", "-q", "-b", "main").returncode == 0
    (repo / "vendor").write_text("library\n")
    assert _git(repo, "add", "-A").returncode == 0
    assert _git(repo, "commit", "-q", "-m", "base").returncode == 0
    commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
    source = {
        "repo": ".",
        "commit": commit,
        "path": "vendor",
        "sha256": _hash_of(repo / "vendor").split(":")[1],
    }
    inventory = _write_inventory(
        repo, 1, schema_version=2, sources=["design/ota.sch", source]
    )

    code, _envelope = _attest(repo, 1, inventory, capsys)

    assert code == 0
    lines = _lines(repo, 1)
    assert [line["path"] for line in lines[:2]] == [
        "design/ota.sch",
        "netlist/ota.spice",
    ]
    assert lines[2] == {
        "path": {"scope": "git", "repo": ".", "commit": commit, "path": "vendor"},
        "role": "source",
        "sha256": source["sha256"],
    }


# --- the gate: --check ------------------------------------------------------ #


def test_untouched_tree_checks_clean_and_rewrite_is_byte_stable(item1, capsys):
    repo, inventory, envelope = item1
    before = (envelope.read_bytes(), _records_path(repo, 1).read_bytes())

    code, result = _check(1, inventory, envelope, capsys)
    assert _attest(repo, 1, inventory)[0] == 0

    assert (code, result["status"], result["fresh_status"]) == (0, "match", "pass")
    assert before == (envelope.read_bytes(), _records_path(repo, 1).read_bytes())


def test_changing_a_covered_file_without_renewing_its_line_fails_check(item1, capsys):
    repo, inventory, envelope = item1
    (repo / "design" / "ota.sch").write_text("edited\n")

    code, result = _check(1, inventory, envelope, capsys)

    assert code == 3
    assert result["status"] == "drifted"
    assert result["fresh_status"] == "pass"
    (drift,) = result["drift"]
    assert drift["field"] == "records.design/ota.sch.sha256"
    assert drift["fresh"] != drift["committed"]
    assert drift["check"] == {
        "role": "source",
        "check": "present",
        "path": "design/ota.sch",
    }
    assert _attest(repo, 1, inventory, capsys)[0] == 0  # renewing that line is the fix
    assert _check(1, inventory, envelope, capsys)[0] == 0


@pytest.mark.parametrize("damage", ["missing", "extra", "unsorted", "blank-line"])
def test_missing_extra_or_noncanonical_lines_fail_check(item1, capsys, damage):
    repo, inventory, envelope = item1
    records = _records_path(repo, 1)
    lines = records.read_text().splitlines(keepends=True)
    if damage == "missing":
        records.write_text("".join(lines[:-1]))
    elif damage == "extra":
        stray = {"path": "zz/extra.txt", "role": "source", "sha256": "0" * 64}
        records.write_text(records.read_text() + _line_text(stray))
    elif damage == "unsorted":
        records.write_text("".join(lines[:2] + lines[2:][::-1]))
    else:
        records.write_text(lines[0] + "\n" + "".join(lines[1:]))

    code, result = _check(1, inventory, envelope, capsys)

    assert code == 3
    assert result["status"] == "drifted"
    (entry,) = result["drift"]
    if damage == "missing":
        assert entry["field"] == "records.netlist/ota.spice"
        assert entry["committed"] is None
        assert entry["check"] == {
            "role": "derived",
            "check": "present",
            "path": "netlist/ota.spice",
        }
    elif damage == "extra":
        assert entry == {
            "field": "records.zz/extra.txt",
            "committed": {"path": "zz/extra.txt", "role": "source", "sha256": "0" * 64},
            "fresh": None,
        }
    else:
        assert entry["field"] == f"records.{RECORDS.format(item=1)}"
        assert entry["committed"] == "non-canonical bytes"


def test_line_endings_alone_are_not_drift(item1, capsys):
    """The records are parsed, never byte-compared across line endings: a CRLF
    checkout of the same file is the same evidence."""
    repo, inventory, envelope = item1
    records = _records_path(repo, 1)
    records.write_bytes(records.read_bytes().replace(b"\n", b"\r\n"))

    code, result = _check(1, inventory, envelope, capsys)

    assert (code, result["status"]) == (0, "match")


@pytest.mark.parametrize("text", [None, "", "not json\n", '{"path": "x"}\n'])
def test_absent_empty_or_malformed_records_file_fails_check(item1, capsys, text):
    repo, inventory, envelope = item1
    records = _records_path(repo, 1)
    if text is None:
        records.unlink()
    else:
        records.write_text(text)

    code, result = _check(1, inventory, envelope, capsys)

    assert code == 3
    assert result["status"] == "drifted"
    assert result["drift"][0]["committed"] in ("missing", "malformed", "empty")


def test_deleted_covered_file_fails_the_attestation_and_writes_nothing(
    tmp_path, capsys
):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1, _item1_inventory())
    (repo / "design" / "bias.sch").unlink()

    code, envelope = _attest(repo, 1, inventory, capsys)

    assert code == 3
    assert not envelope.exists()
    assert not _records_path(repo, 1).exists()


def test_a_renamed_covered_file_fails_until_the_inventory_follows(item1, capsys):
    """A rename is a judgment change: until the inventory lists the new path,
    the old one is a missing covered file."""
    repo, inventory, envelope = item1
    (repo / "design" / "ota.sch").rename(repo / "design" / "amp.sch")

    assert _attest(repo, 1, inventory, capsys)[0] == 3
    code, result = _check(1, inventory, envelope, capsys)
    assert (code, result["fresh_status"]) == (3, "fail")

    inventory = _write_inventory(repo, 1, sources=["design/amp.sch", "design/bias.sch"])
    assert _attest(repo, 1, inventory, capsys)[0] == 0
    assert "design/ota.sch" not in [line["path"] for line in _lines(repo, 1)]
    assert _committed(envelope)["provenance"]["input"]["content_hash"] == _hash_of(
        inventory
    )
    assert _check(1, inventory, envelope, capsys)[:1] == (0,)


# --- no pin is dropped or weakened ------------------------------------------ #


@pytest.mark.parametrize(
    "recorded",
    [
        {"derived_sha256": "0" * 64, "sources": {"design/ota.sch": "1" * 64}},
        {
            "derived_sha256": "0" * 64,
            "sources": [{"path": "design/ota.sch", "sha256": "1" * 64}],
        },
    ],
    ids=["hash-map", "source-list"],
)
def test_recorded_freshness_is_refused_and_names_the_check_form(tmp_path, recorded):
    """``recorded`` keeps its source digests in the inventory, a second
    conflict-prone copy of the file-hash map -- and without them a re-attest
    would renew a stale artifact's line. The ``check`` command keeps the
    gate: it runs on every attestation."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1, _item1_inventory(recorded=recorded))

    with pytest.raises(AttestationError, match="'check'") as excinfo:
        build_attestation(1, inventory, None, records=str(_records_path(repo, 1)))

    assert "--records" in str(excinfo.value)


def test_derived_freshness_gate_runs_under_records(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    stale = {"argv": [*_OK[:1], "-c", "import sys; sys.exit(1)"]}
    inventory = _write_inventory(repo, 1, _item1_inventory(check=stale))

    code, envelope = _attest(repo, 1, inventory, capsys)

    assert code == 3
    assert not envelope.exists()


@pytest.mark.parametrize("item", [8, 9, 10])
def test_every_attested_item_round_trips(tmp_path, capsys, item):
    if item == 8:
        repo = _item8_repo(tmp_path)
        inventory_path = repo / "inventory.json"
        inventory_path.write_text(json.dumps(_digital_inventory()))
        inventory = str(inventory_path)
    else:
        repo = _attest_repo(tmp_path)
        inventory = _write_inventory(repo, item)

    code, envelope = _attest(repo, item, inventory, capsys)

    assert code == 0
    lines = _lines(repo, item)
    assert len(lines) >= 2
    assert not any(
        check["check"] == "present"
        for check in _committed(envelope)["attestation"]["checks"]
    )
    assert _check(item, inventory, envelope, capsys)[:1] == (0,)
    target = repo / lines[0]["path"]
    target.write_text(target.read_text() + "changed\n")
    assert _check(item, inventory, envelope, capsys)[0] == 3
