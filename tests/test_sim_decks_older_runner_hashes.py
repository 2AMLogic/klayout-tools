"""A deck report from a runner that predates the content hashes: the client
completes each row from the unit's verified completion record, or says that
it could not (issue #11902)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import remote_transport, sim_batch, sim_decks_record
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


def test_failed_job_with_a_report_completes_rows_from_its_download(
    tmp_path, monkeypatch
):
    install_fake_batch(
        monkeypatch, _OldRunnerFleet({"state": "failed", "exit_code": "1"})
    )
    row = run_local(tmp_path, batch_deck_request(tmp_path))["units"][0]
    record = _read_record(tmp_path, row)
    assert row["input_sha256"] == record["key"]["inputs"]
    assert row["output_sha256"] == record["output_sha256"]


def test_row_of_a_unit_the_request_does_not_declare_keeps_null_hashes(tmp_path):
    report = {
        "units": [
            {"id": "ghost", "outputs": [], "missing_outputs": ["a"], "diagnostics": []}
        ]
    }
    sim_decks_record.fill_missing_row_hashes(report, [], collected_root=str(tmp_path))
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


class _RepeatableFleet(_OldRunnerFleet):
    """Every job reports the same rows, so an earlier job's record agrees with
    a later job's row. Units in ``drop`` come back without a tree."""

    def __init__(self):
        super().__init__(_DONE, damage=_aged(duration_s=0.02))
        self.drop: set[str] = set()

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        report_path = Path(local_dir, "report.json")
        report = json.loads(report_path.read_text())
        for row in report["units"]:
            row["duration_s"] = 0.02
            if row["id"] in self.drop:
                trees = Path(local_dir, sim_batch.BATCH_ARTIFACTS_DIRNAME)
                shutil.rmtree(trees / row["id"])
        report_path.write_text(json.dumps(report))


def _older_batch_job(tmp_path, monkeypatch):
    fleet = _RepeatableFleet()
    install_fake_batch(monkeypatch, fleet)
    request = batch_deck_request(tmp_path)
    # Exercise hash recovery with a worker-reported missing output. Losing a
    # file the worker reported present now fails collection before this step.
    (tmp_path / "deck.spice").write_text("* no waveform\n", encoding="utf-8")
    return request, fleet.drop


def _older_remote_job(tmp_path, monkeypatch):
    install_fake_remote(monkeypatch, tmp_path)
    run_worker = remote_transport.run_remote_job
    drop: set[str] = set()

    def older(**kwargs):
        report = run_worker(**kwargs)
        for row in report["units"]:
            for field in _HASH_FIELDS:
                row.pop(field, None)
            row["duration_s"] = 0.02
            unit_dir = Path(report["outdir"]) / row["id"]
            _aged(duration_s=0.02)(unit_dir)
            if row["id"] in drop:
                shutil.rmtree(unit_dir)
        return report

    monkeypatch.setattr(remote_transport, "run_remote_job", older)
    return remote_deck_request(tmp_path), drop


def _refuse_removal(monkeypatch, tree: Path) -> None:
    """``rmtree(tree)`` removes nothing, as on a read-only tree an earlier job
    left: the installer ignores deletion errors."""
    rmtree = shutil.rmtree

    def refuse(path, *args, **kwargs):
        if Path(path) != tree:
            rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", refuse)


@pytest.mark.parametrize("older_job", [_older_batch_job, _older_remote_job])
def test_stale_unit_tree_in_a_reused_outdir_supplies_no_hashes(
    tmp_path, monkeypatch, older_job
):
    request, drop = older_job(tmp_path, monkeypatch)
    first = run_local(tmp_path, request)["units"][0]
    assert first["input_sha256"]["extra.spice"]

    stale = tmp_path / "out" / first["id"]
    _refuse_removal(monkeypatch, stale)
    drop.add(first["id"])
    (tmp_path / "extra.spice").write_text("* revised input\n", encoding="utf-8")
    report = run_local(tmp_path, request)

    assert (stale / "unit.json").is_file()  # the earlier job's record survived
    row, other = report["units"]
    assert row["status"] == "pass"
    assert row["output_sha256"] == {"out/measure.raw": None}
    assert all(row[field] is None for field in _HASH_FIELDS[1:])
    assert row["diagnostics"][-1]["code"] == _UNAVAILABLE
    assert "missing from the collected tree" in row["diagnostics"][-1]["message"]
    assert other["input_sha256"]  # completed from this job's own download
    assert (report["passed"], report["errored"], report["status"]) == (2, 0, "pass")
