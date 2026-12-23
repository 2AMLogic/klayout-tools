"""Runner-time evidence in deck reports, including records from older runners."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import test_sim_decks_batch_timeout_recovery as timeout_fleet
from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import remote_transport, sim_decks
from test_sim_decks import (
    _FakeFleet,
    _resume,
    batch_deck_request,
    deck_request,
    install_fake_remote,
    remote_deck_request,
    run_local,
)

_HASH_FIELDS = (
    "output_sha256",
    "stdout_sha256",
    "stderr_sha256",
    "input_sha256",
    "include_sha256",
)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_reused_outdir_identifies_replaced_bytes(tmp_path):
    request = deck_request(tmp_path)
    deck = request["decks"][0]
    request["decks"] = [deck]
    deck["outputs"] = ["out/value", "absent"]
    (tmp_path / deck["deck"]).write_text(
        '.include "r.inc"\n* stub-copy-input: r.inc out/value\n'
    )
    include = tmp_path / "r.inc"
    unit_dir = tmp_path / "out" / deck["id"]
    results = []
    for resistance in (b"R1 a b 1k\n", b"R1 a b 2k\n"):
        include.write_bytes(resistance)
        report = run_local(tmp_path, request)
        unit = report["units"][0]
        record = json.loads((unit_dir / "unit.json").read_text())
        assert report["schema_version"] == 4
        assert record["result"] == unit
        assert unit["output_sha256"] == {
            "out/value": digest(resistance),
            "absent": None,
        }
        assert record["output_sha256"] == {"out/value": digest(resistance)}
        assert (
            unit["include_sha256"]
            == record["key"]["includes"]
            == {"r.inc": digest(resistance)}
        )
        assert (
            unit["input_sha256"]
            == record["key"]["inputs"]
            == {"extra.spice": digest((unit_dir / "extra.spice").read_bytes())}
        )
        assert unit["stdout_sha256"] == digest(b"ngspice-46 stub banner\n")
        assert unit["stderr_sha256"] == digest(b"")
        results.append(unit)
    first, second = results
    assert first["deck_sha256"] == second["deck_sha256"]
    assert first["include_sha256"] != second["include_sha256"]
    current = digest((unit_dir / "out/value").read_bytes())
    assert first["output_sha256"]["out/value"] != current
    assert second["output_sha256"]["out/value"] == current


@pytest.mark.parametrize("legacy", [False, True])
def test_resume_returns_only_previously_recorded_hashes(tmp_path, legacy):
    request = deck_request(tmp_path)
    first = run_local(tmp_path, request)["units"][0]
    record_path = tmp_path / "out" / first["id"] / "unit.json"
    if legacy:
        old = json.loads(record_path.read_text())
        for field in _HASH_FIELDS:
            old["result"].pop(field)
        record_path.write_text(json.dumps(old))
        (record_path.parent / "stdout.bin").write_bytes(b"changed later")
    resumed = _resume(tmp_path, request)["units"][0]
    assert resumed["resumed"] is True
    for field in _HASH_FIELDS:
        expected = (
            None
            if legacy and field in ("stdout_sha256", "stderr_sha256")
            else first[field]
        )
        assert resumed[field] == expected


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_changed_recorded_stream_reruns_unit(tmp_path, stream):
    request = deck_request(tmp_path)
    first = run_local(tmp_path, request)["units"][0]
    (tmp_path / "out" / first[stream]).write_bytes(b"changed after completion")
    assert [unit["resumed"] for unit in _resume(tmp_path, request)["units"]] == [
        False,
        True,
    ]


@pytest.mark.parametrize("completed", [True, False])
def test_failed_remote_job_uses_only_verified_completion_hashes(
    tmp_path, monkeypatch, completed
):
    request = remote_deck_request(tmp_path)
    install_fake_remote(monkeypatch, tmp_path)
    run_worker = remote_transport.run_remote_job

    def disconnect(**kwargs):
        report = run_worker(**kwargs)
        if not completed:
            (Path(report["outdir"]) / report["units"][0]["id"] / "unit.json").unlink()
        raise remote_transport.RemoteTransportError("connection closed")

    monkeypatch.setattr(remote_transport, "run_remote_job", disconnect)
    unit = run_local(tmp_path, request)["units"][0]
    assert unit["diagnostics"][0]["code"] == "remote_job_failed"
    assert unit["outputs"] == ["out/measure.raw"]
    unit_dir = tmp_path / "out" / unit["id"]
    if completed:
        recorded = json.loads((unit_dir / "unit.json").read_text())["result"]
        for field in _HASH_FIELDS:
            assert unit[field] == recorded[field]
        assert unit["stderr_sha256"] == digest(bytes(7))
    else:
        assert unit["output_sha256"] == {"out/measure.raw": None}
        assert all(unit[field] is None for field in _HASH_FIELDS[1:])


def test_legacy_fleet_report_exposes_unknown_hashes(tmp_path, monkeypatch):
    class OldFleet(_FakeFleet):
        def collect(self, config, job_id, local_dir, **kwargs):
            super().collect(config, job_id, local_dir, **kwargs)
            report_path = Path(local_dir, "report.json")
            report = json.loads(report_path.read_text())
            for unit in report["units"]:
                for field in _HASH_FIELDS:
                    unit.pop(field, None)
            report_path.write_text(json.dumps(report))

    install_fake_batch(monkeypatch, OldFleet({"state": "done", "exit_code": "0"}))
    unit = run_local(tmp_path, batch_deck_request(tmp_path))["units"][0]
    assert unit["status"] == "pass" and unit["outputs"] == ["out/measure.raw"]
    assert unit["output_sha256"] == {"out/measure.raw": None}
    assert all(unit[field] is None for field in _HASH_FIELDS[1:])


def test_hashes_follow_staged_copies_when_source_changes(tmp_path, monkeypatch):
    request = deck_request(tmp_path)
    request["decks"] = request["decks"][:1]
    source = tmp_path / "extra.spice"
    staged_bytes = source.read_bytes()
    copy_unit_files = sim_decks._copy_unit_files

    def copy_then_edit_source(*args, **kwargs):
        copy_unit_files(*args, **kwargs)
        source.write_bytes(b"* subsequent revision")

    monkeypatch.setattr(sim_decks, "_copy_unit_files", copy_then_edit_source)
    unit = run_local(tmp_path, request)["units"][0]
    assert unit["input_sha256"] == {"extra.spice": digest(staged_bytes)}
    assert _resume(tmp_path, request)["units"][0]["resumed"] is False


def test_job_that_never_ran_has_no_completion_hashes(tmp_path, monkeypatch):
    fleet = _FakeFleet({"state": "failed", "exit_code": "1"}, fail_collect=True)
    install_fake_batch(monkeypatch, fleet)
    unit = run_local(tmp_path, batch_deck_request(tmp_path))["units"][0]
    assert unit["deck_sha256"] is None and unit["outputs"] == []
    assert unit["output_sha256"] == {"out/measure.raw": None}
    assert all(unit[field] is None for field in _HASH_FIELDS[1:])


@pytest.mark.parametrize("legacy", [False, True])
def test_timeout_recovers_recorded_hashes_and_leaves_partial_streams_unknown(
    tmp_path, monkeypatch, legacy
):
    def legacy_result(record):
        for field in _HASH_FIELDS:
            record["result"].pop(field)

    damage = {"cut": [timeout_fleet._cut_off]}
    if legacy:
        damage["done"] = [timeout_fleet._rewrite(legacy_result)]
    install_fake_batch(monkeypatch, timeout_fleet._KilledFleet(damage))
    report = run_local(tmp_path, timeout_fleet._request(tmp_path, ids=("done", "cut")))
    done, cut = report["units"]
    assert done["status"] == "pass"
    assert done["input_sha256"] == done["include_sha256"] == {}
    assert done["output_sha256"] == {"out/measure.raw": digest(timeout_fleet._RAW)}
    assert done["stdout_sha256"] == (None if legacy else digest(timeout_fleet._BANNER))
    assert done["stderr_sha256"] == (None if legacy else digest(b""))
    assert cut["stdout_partial"] and cut["stderr_partial"]
    assert cut["output_sha256"] == {"out/measure.raw": None}
    assert all(cut[field] is None for field in _HASH_FIELDS[1:])


def test_missing_stream_at_completion_has_null_digest(tmp_path):
    request = deck_request(tmp_path)
    stub = Path(request["options"]["ngspice_binary"])
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "if '-b' in sys.argv: os.remove('stdout.bin')\n"
        "print('ngspice-46 stub banner')\n"
    )
    unit = run_local(tmp_path, request)["units"][0]
    assert unit["stdout_sha256"] is None
    assert unit["stderr_sha256"] == digest(b"")
    record = tmp_path / "out" / unit["id"] / "unit.json"
    assert json.loads(record.read_text())["result"] == unit


def test_timeout_discards_malformed_recorded_closure(tmp_path, monkeypatch):
    def damage(record):
        record["key"]["includes"] = ["r.inc"]

    install_fake_batch(
        monkeypatch,
        timeout_fleet._KilledFleet({"done": [timeout_fleet._rewrite(damage)]}),
    )
    unit = run_local(tmp_path, timeout_fleet._request(tmp_path, ids=("done",)))[
        "units"
    ][0]
    assert unit["diagnostics"][0]["code"] == "batch_job_timeout"
    assert unit["include_sha256"] is None and unit["stdout_partial"]
