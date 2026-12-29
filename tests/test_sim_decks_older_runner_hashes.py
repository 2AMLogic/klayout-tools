"""A deck report from a runner that predates the content hashes: the client
completes each row from the unit's verified completion record, or says that
it could not (issue #11902)."""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import remote_transport, sim_decks_record
from test_sim_decks import (
    batch_deck_request,
    install_fake_remote,
    remote_deck_request,
    run_local,
)
from test_sim_decks_content_hashes import (
    _HASH_FIELDS,
    _UNAVAILABLE,
    _age_record,
    _aged,
    _batch_row,
    _no_record,
    _OldRunnerFleet,
    _read_record,
    _replaced_output,
)

_DONE = {"state": "done", "exit_code": "0"}


def test_current_runner_row_gains_no_diagnostic(tmp_path, monkeypatch):
    row = _batch_row(tmp_path, monkeypatch)
    assert _UNAVAILABLE not in [d["code"] for d in row["diagnostics"]]


def test_row_of_a_unit_the_request_does_not_declare_keeps_null_hashes(tmp_path):
    report = {
        "units": [
            {"id": "ghost", "outputs": [], "missing_outputs": ["a"], "diagnostics": []}
        ]
    }
    sim_decks_record.fill_missing_row_hashes(report, [], outdir=str(tmp_path))
    row = report["units"][0]
    assert row["output_sha256"] == {"a": None}
    assert all(row[field] is None for field in _HASH_FIELDS[1:])
    assert row["diagnostics"][-1]["code"] == _UNAVAILABLE
    assert "the request does not declare this unit" in row["diagnostics"][-1]["message"]


@pytest.mark.parametrize(
    "damage, reason",
    [
        (_no_record, "its unit.json is missing from the collected tree"),
        (_replaced_output, "its unit.json does not verify against the collected tree"),
        (_aged(id="other"), "its unit.json does not verify against the collected tree"),
        (_aged(status="error"), "its unit.json disagrees with this row on status"),
        (
            _aged(deck_sha256="0" * 64),
            "its unit.json disagrees with this row on deck_sha256",
        ),
    ],
)
def test_older_runner_row_without_a_verified_record_says_so(
    tmp_path, monkeypatch, damage, reason
):
    install_fake_batch(monkeypatch, _OldRunnerFleet(_DONE, damage=damage))
    report = run_local(tmp_path, batch_deck_request(tmp_path))
    row = report["units"][0]
    assert row["status"] == "pass"
    assert row["output_sha256"] == {"out/measure.raw": None}
    assert all(row[field] is None for field in _HASH_FIELDS[1:])
    assert row["diagnostics"][-1]["code"] == _UNAVAILABLE
    assert row["diagnostics"][-1]["severity"] == "warning"
    assert reason in row["diagnostics"][-1]["message"]
    assert (report["passed"], report["errored"], report["status"]) == (2, 0, "pass")


def test_older_remote_worker_row_is_completed_from_its_record(tmp_path, monkeypatch):
    install_fake_remote(monkeypatch, tmp_path)
    run_worker = remote_transport.run_remote_job

    def older(**kwargs):
        report = run_worker(**kwargs)
        for unit in report["units"]:
            for field in _HASH_FIELDS:
                unit.pop(field, None)
            _age_record(Path(report["outdir"]) / unit["id"])
        return report

    monkeypatch.setattr(remote_transport, "run_remote_job", older)
    report = run_local(tmp_path, remote_deck_request(tmp_path))
    assert report["backend"] == "remote"
    for row in report["units"]:
        record = _read_record(tmp_path, row)
        assert row["output_sha256"] == {
            name: record["output_sha256"].get(name)
            for name in [*row["outputs"], *row["missing_outputs"]]
        }
        assert row["input_sha256"] == record["key"]["inputs"]
        assert row["include_sha256"] == record["key"]["includes"]
        assert row["stdout_sha256"] is row["stderr_sha256"] is None
        assert _UNAVAILABLE not in [d["code"] for d in row["diagnostics"]]
