"""Record-format regressions from review (issue #5945): item 8 is held to
its records verdict, concurrent publishers leave one generation, neighboring
members merge, a candidate audit sees the published bytes, judgment ids
cannot collide and inventory drift is named."""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

import pytest

from helpers.signoff_record_git import commit_all as _commit
from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import init_repo
from klayout_tools import signoff_publish
from klayout_tools import signoff_records as rec
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_attest_carry import write_result
from test_signoff import _attest_repo, _inventory, _manifest, _write_inventory
from test_signoff_attest_record_format import (
    _attest,
    _check,
    _item1_inventory,
    _lines,
    _records_path,
)
from test_signoff_attest_record_grading import _graded, _renew, _verdict

_OK = [sys.executable, "-c", "pass"]


# --- item 8 ----------------------------------------------------------------- #


def _item8_repo(tmp_path, monkeypatch) -> tuple:
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    (repo / "report.md").write_text("# characterization\n")
    (repo / "evidence" / "sim_tt.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "generic",
                "status": "pass",
                "result": {"fmax": 100, "area": 5, "power": 2},
            }
        )
    )
    metrics = {
        name: {"envelope": "evidence/sim_tt.json", "field": f"result.{name}"}
        for name in ("fmax", "area", "power")
    }
    inventory = _write_inventory(
        repo,
        8,
        _inventory(
            8,
            report="report.md",
            spec_rows=["gain"],
            citations={"gain": ["evidence/sim_tt.json"]},
            envelope_checks={"evidence/sim_tt.json": {"argv": _OK}},
            corners=["tt"],
            metrics={"tt": metrics},
            hygiene=None,
            checks=None,
        ),
    )
    document = json.loads((repo / "attest" / "item8.json").read_text())
    document = {key: value for key, value in document.items() if value is not None}
    (repo / "attest" / "item8.json").write_text(json.dumps(document))
    return repo, inventory


@pytest.mark.parametrize(
    "damage,reason",
    [("edit", "stale_evidence"), ("delete", "unverifiable_provenance")],
)
def test_item8_is_held_to_its_records_verdict(
    tmp_path, capsys, damage, reason, monkeypatch
):
    repo, inventory = _item8_repo(tmp_path, monkeypatch)
    code, envelope = _attest(repo, 8, inventory, capsys)
    assert code == 0
    _commit(repo, "attestation")
    assert _verdict(_graded(repo, envelope, 8)) == ("met", None)

    if damage == "edit":
        (repo / "report.md").write_text("# edited\n")
        _commit(repo, "edit")
    else:
        (repo / "report.md").unlink()

    row = _graded(repo, envelope, 8)
    assert _verdict(row) == ("unmet", reason)
    members = row["detail"]["artifact_binding"]["members"]
    [member] = [m for m in members if m["status"] != "verified"]
    assert member["path"] in ("report.md", {"path": "report.md", "scope": "repo"})
    assert _check(8, inventory, envelope, capsys)[0] == 3


# --- concurrent publishers -------------------------------------------------- #


def test_overlapping_publishers_leave_one_publishers_pair(tmp_path, monkeypatch):
    """A pauses between its two renames; B must not get in between."""
    records = tmp_path / "attest" / "item.records"
    envelope = tmp_path / "evidence" / "item.json"
    paused, resume, b_done = threading.Event(), threading.Event(), threading.Event()
    replace = os.replace

    def pausing(source, target, **kwargs):
        replace(source, target, **kwargs)
        if threading.current_thread().name == "A" and Path(target).name == records.name:
            paused.set()
            assert resume.wait(30)

    def publish(tag: bytes) -> None:
        signoff_publish.publish_together([(str(records), tag), (str(envelope), tag)])

    def second() -> None:
        publish(b"B")
        b_done.set()

    monkeypatch.setattr(signoff_publish.os, "replace", pausing)
    first = threading.Thread(target=publish, args=(b"A",), name="A")
    other = threading.Thread(target=second, name="B")
    first.start()
    assert paused.wait(30)
    other.start()
    overtook = b_done.wait(0.5)
    resume.set()
    first.join(30)
    other.join(30)

    assert not overtook
    assert b_done.is_set()
    assert (records.read_bytes(), envelope.read_bytes()) == (b"B", b"B")


def test_classic_writer_checks_again_after_waiting_for_the_publisher_lock(
    tmp_path, monkeypatch
):
    fcntl = pytest.importorskip("fcntl")
    envelope, records = tmp_path / "envelope", tmp_path / "records"
    envelope.write_bytes(b'{"kind":"generic"}')
    pair = [(str(records), b"pins"), (str(envelope), b'{"kind":"generic-records"}')]
    flock = fcntl.flock

    def records_publisher_goes_first(fd, operation):
        # The classic writer has reached the directory lock. Give the
        # competing publisher the lock first, as the OS is free to do.
        monkeypatch.setattr(fcntl, "flock", flock)
        assert os.path.samestat(os.fstat(fd), envelope.parent.stat())
        assert operation == fcntl.LOCK_EX
        assert signoff_publish.publish_together(pair) is None
        return flock(fd, operation)

    monkeypatch.setattr(fcntl, "flock", records_publisher_goes_first)
    message = write_result({"t1_item": 9}, str(envelope), None)

    assert message and "record format" in message
    assert [Path(path).read_bytes() for path, _ in pair] == [data for _, data in pair]


def test_publishers_naming_one_directory_twice_do_not_deadlock(tmp_path):
    (tmp_path / "link").symlink_to(tmp_path, target_is_directory=True)

    signoff_publish.publish_together(
        [(str(tmp_path / "a"), b"a"), (str(tmp_path / "link" / "b"), b"b")]
    )

    assert ((tmp_path / "a").read_bytes(), (tmp_path / "b").read_bytes()) == (
        b"a",
        b"b",
    )


def test_a_destination_under_a_file_is_refused_by_name(tmp_path):
    (tmp_path / "file").write_text("x")
    target = str(tmp_path / "file" / "item.json")

    with pytest.raises(OSError) as caught:
        signoff_publish.publish_together([(target, b"a")])

    assert caught.value.filename == target


# --- neighboring members merge ---------------------------------------------- #


def test_prs_touching_neighboring_records_merge_with_plain_git(
    tmp_path, capsys, monkeypatch
):
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    derived = _item1_inventory()["derived"]
    inventory = _write_inventory(
        repo,
        1,
        _inventory(1, sources=["design/a.sch", "design/b.sch"], derived=derived),
    )
    for name in ("design/a.sch", "design/b.sch"):
        (repo / name).write_text("v {base}\n")
    assert _attest(repo, 1, inventory, capsys)[0] == 0
    assert [line["path"] for line in _lines(repo, 1)][:2] == [
        "design/a.sch",
        "design/b.sch",
    ]
    _commit(repo, "base")
    _renew(repo, inventory, "pr-a", "design/a.sch")
    _renew(repo, inventory, "pr-b", "design/b.sch")

    assert _git(repo, "checkout", "-q", "pr-a").returncode == 0
    merged = _git(repo, "merge", "--no-edit", "pr-b")

    assert merged.returncode == 0, merged.stdout + merged.stderr
    capsys.readouterr()
    code, result = _check(1, inventory, repo / "evidence" / "item1.json", capsys)
    assert (code, result["status"]) == (0, "match")


# --- the candidate audit sees what is published ----------------------------- #

_SAME_BYTES = """
import os, shutil
shutil.copyfile(os.environ["KLT_ATTEST_CANDIDATE"], "seen.json")
"""


@pytest.mark.parametrize("records", [False, True], ids=["classic", "records"])
def test_a_candidate_audit_reads_the_published_bytes_on_renewal(
    tmp_path, capsys, records
):
    repo = _attest_repo(tmp_path)
    checks = [
        {"name": "toolchain", "argv": _OK, "local_only": True},
        {
            "name": "audit",
            "argv": [sys.executable, "-c", _SAME_BYTES],
            "takes_candidate": True,
        },
    ]
    inventory = _write_inventory(repo, 10, _inventory(10, checks=checks))
    envelope = repo / "evidence" / "item10.json"
    argv = ["signoff", "--attest", "10", "--inventory", inventory, "-o", str(envelope)]
    if records:
        argv += ["--records", str(repo / "attest" / "item10.records")]
    assert main(argv) == 0
    (repo / "README.md").write_text("edited\n")
    (repo / "seen.json").unlink()

    assert main([*argv, "--skip-local-only"]) == 0

    assert (repo / "seen.json").read_bytes() == envelope.read_bytes()


# --- judgment ids ----------------------------------------------------------- #


def test_judgment_ids_keep_field_boundaries():
    base = {"check": "command", "role": "cold_start"}
    checks = [
        {**base, "name": "sweep", "testbench": "tb/ota_ac.spice"},
        {**base, "testbench": "sweep:tb/ota_ac.spice"},
        {**base, "testbench": "sweep%3Atb/ota_ac.spice"},
        {**base, "name": "sweep"},
        {**base, "testbench": "sweep"},
    ]

    assert len({rec.check_id(check) for check in checks}) == len(checks)


def test_a_carried_judgment_gets_its_id_from_its_identity(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    checks = [
        {"name": name, "argv": _OK, "local_only": True} for name in ("first", "second")
    ]
    inventory = _write_inventory(repo, 10, checks=checks)
    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    original = envelope.read_bytes()
    doc = json.loads(original)
    first, second = doc["attestation"]["checks"]
    second["id"] = first["id"]
    envelope.write_text(json.dumps(doc, indent=2) + "\n")

    code, result = _check(10, inventory, envelope, capsys)

    assert (code, result["status"]) == (3, "drifted")
    [change] = result["drift"]
    assert change["field"] == "attestation.checks.1.id"
    assert change["fresh"] == "command:audit:name=second"
    argv = ["signoff", "--attest", "10", "--inventory", inventory, "-o", str(envelope)]
    assert (
        main([*argv, "--records", str(_records_path(repo, 10)), "--skip-local-only"])
        == 0
    )
    assert envelope.read_bytes() == original


def test_duplicate_judgment_identity_is_refused():
    check = {"check": "command", "role": "audit", "name": "first"}

    with pytest.raises(rec.AttestationError, match="duplicate judgment id"):
        rec.key_judgment_checks([check.copy(), {**check, "id": "different"}])


# --- inventory drift is named ----------------------------------------------- #


@pytest.mark.parametrize("records", [False, True], ids=["classic", "records"])
def test_an_edited_inventory_is_named_in_report_drift(tmp_path, capsys, records):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 9)
    output = repo / "evidence" / "item9.json"
    argv = ["signoff", "--attest", "9", "--inventory", inventory, "-o", str(output)]
    if records:
        argv += ["--records", str(repo / "attest" / "item9.records")]
    assert main(argv) == 0
    capsys.readouterr()
    pin = json.loads(output.read_text())["provenance"]["input"]["content_hash"]
    manifest = _manifest(evidence={"9": {"file": str(output), "content_hash": pin}})
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(build_tier_report(manifest, repo_root=str(repo))))
    path = repo / "attest" / "item9.json"
    path.write_text(path.read_text() + "\n")

    result = check_tier_report(str(committed), manifest, repo_root=str(repo))

    assert [(e["path"], e["status"]) for e in result["drift_files"]] == [
        ("attest/item9.json", "stale")
    ]
