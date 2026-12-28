"""Issue #9906: ``klt sim --attach <shard map>`` on a split deck list keeps
the shards that ran when the fleet cancelled one of their jobs.

Lives beside ``tests/test_sim_decks_batch_split.py`` rather than inside it:
that module sits at its file-size ratchet ceiling. The fake fleet is the same
one, but the real ``poll_status`` runs over the fake fleet's per-job status,
so a ``cancelled`` ``status.json`` raises exactly what the fleet makes it.
"""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest

from helpers.batch_memory_fakes import stub_job_exists
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.cli.sim_cmd import EXIT_CORNER_ERRORED
from klayout_tools.sim import SimError
from test_sim_decks import write_request
from test_sim_decks_batch_split import _run, _submit_split

_CANCELLED = {"state": "cancelled"}


def _run_then_say(tmp_path, monkeypatch, statuses, count=6):
    """Run ``count`` decks in shards of two, all ``done``; from then on the
    fleet reports ``statuses`` (shard index to its ``status.json``), read by
    the real ``poll_status``, and nothing is submitted or launched. Returns
    the fleet and the request."""
    real_poll = sb.poll_status
    fleet, request = _submit_split(tmp_path, monkeypatch, count=count)
    if statuses:
        document = json.loads(_map(tmp_path).read_text())
        for index, status in statuses.items():
            fleet.statuses[document["shards"][index]["job_id"]] = status
    monkeypatch.setattr(sb, "poll_status", real_poll)
    monkeypatch.setattr(
        sb, "_read_status", lambda config, job_id, runner: fleet.poll(config, job_id)
    )
    monkeypatch.setattr(sb, "submit_job", Mock())
    monkeypatch.setattr(sb, "launch_job", Mock())
    return fleet, request


def _map(tmp_path):
    return tmp_path / "out" / sb.BATCH_SHARDS_FILENAME


def _attach(tmp_path, request, capsys, *extra):
    """``klt sim <request> --backend batch --attach <map>`` as a user runs
    it: the exit status, the ``--report-out`` file and stdout."""
    report_out = tmp_path / "report.json"
    code = main(
        [
            "sim",
            str(write_request(tmp_path, request)),
            "--backend",
            "batch",
            "--attach",
            str(_map(tmp_path)),
            "--max-units-per-job",
            "2",
            "--format",
            "json",
            "-o",
            str(tmp_path / "out"),
            "--report-out",
            str(report_out),
            *extra,
        ]
    )
    return code, json.loads(report_out.read_text()), capsys.readouterr().out


def _codes(report):
    """Each unit's first diagnostic code, ``None`` for a unit with none."""
    return [
        unit["diagnostics"][0]["code"] if unit.get("diagnostics") else None
        for unit in report["units"]
    ]


def _states(report):
    return [shard["state"] for shard in report["environment"]["remote"]["shards"]]


def test_attach_reports_the_cancelled_shard_and_keeps_the_rest(
    tmp_path, monkeypatch, capsys
):
    """Plain attach: one report in request order -- the cancelled shard's
    decks ``error`` with a cancellation diagnostic, the shards before and
    after it collected -- written through the normal report path, with a
    non-zero exit for the incomplete run."""
    _fleet, request = _run_then_say(tmp_path, monkeypatch, {1: _CANCELLED})
    code, report, stdout = _attach(tmp_path, request, capsys)

    assert code == EXIT_CORNER_ERRORED
    assert json.loads(stdout) == report
    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(6)]
    assert [u["status"] for u in report["units"]] == [
        "pass",
        "pass",
        "error",
        "error",
        "pass",
        "pass",
    ]
    assert report["status"] == "error"
    assert (report["passed"], report["errored"]) == (4, 2)
    assert _states(report) == ["collected", "failed", "collected"]
    assert _codes(report) == [
        None,
        None,
        "batch_job_cancelled",
        "batch_job_cancelled",
        None,
        None,
    ]
    cancelled_job = report["environment"]["remote"]["shards"][1]["job_id"]
    for unit in report["units"][2:4]:
        assert cancelled_job in unit["diagnostics"][0]["message"]
    remote = report["environment"]["remote"]
    assert "unfinished_shards" not in remote and "resumable" not in remote
    # Neither re-launched nor retried.
    assert sb.submit_job.call_count == sb.launch_job.call_count == 0


def test_collect_partial_reports_the_cancellation_as_terminal(
    tmp_path, monkeypatch, capsys
):
    """``--collect-partial``: the cancelled shard is terminal and reported
    as in a plain attach; a shard still running is left unfinished, not
    waited for."""
    _fleet, request = _run_then_say(
        tmp_path, monkeypatch, {1: _CANCELLED, 2: {"state": "running"}}
    )
    code, report, _ = _attach(tmp_path, request, capsys, "--collect-partial")

    assert code == EXIT_CORNER_ERRORED
    assert [u["status"] for u in report["units"]] == ["pass", "pass"] + ["error"] * 4
    assert _states(report) == ["collected", "failed", "running"]
    assert _codes(report) == [
        None,
        None,
        "batch_job_cancelled",
        "batch_job_cancelled",
        "batch_shard_unfinished",
        "batch_shard_unfinished",
    ]
    remote = report["environment"]["remote"]
    cancelled = remote["shards"][1]["remote"]
    assert cancelled["client_status_terminal_at"] is not None
    assert cancelled["client_collected_at"] is None
    unfinished = remote["shards"][2]["remote"]
    assert unfinished["client_status_terminal_at"] is None
    assert unfinished["client_collected_at"] is None
    assert [s["state"] for s in remote["unfinished_shards"]] == ["running"]
    assert remote["unfinished_shards"][0]["unit_ids"] == ["d4", "d5"]
    assert remote["resumable"] is True
    assert sb.submit_job.call_count == sb.launch_job.call_count == 0


def test_collect_partial_sees_a_cancellation_the_map_records_as_submitted(
    tmp_path, monkeypatch, capsys
):
    """A shard cancelled before it launched, while the local map still says
    ``submitted``, is a confirmed cancellation, not an unlaunched shard to
    resume."""
    _fleet, request = _run_then_say(tmp_path, monkeypatch, {1: _CANCELLED})
    document = json.loads(_map(tmp_path).read_text())
    document["shards"][1]["state"] = "submitted"
    _map(tmp_path).write_text(json.dumps(document))
    cancelled_job = document["shards"][1]["job_id"]

    def job_exists(job_id):
        if job_id == cancelled_job:
            raise sb.BatchError("throttled reading job.json")
        return True

    status_reads = Mock(wraps=sb._read_status)
    stub_job_exists(monkeypatch, job_exists)
    monkeypatch.setattr(sb, "_read_status", status_reads)
    code, report, _ = _attach(tmp_path, request, capsys, "--collect-partial")

    assert code == EXIT_CORNER_ERRORED
    assert _states(report) == ["collected", "failed", "collected"]
    assert _codes(report)[2:4] == ["batch_job_cancelled"] * 2
    assert [call.args[1] for call in status_reads.call_args_list].count(
        cancelled_job
    ) == 1
    remote = report["environment"]["remote"]
    assert "unfinished_shards" not in remote and "resumable" not in remote


@pytest.mark.parametrize("attach_flags", [(), ("--collect-partial",)])
def test_attach_clears_old_artifacts_for_cancelled_decks(
    tmp_path, monkeypatch, capsys, attach_flags
):
    _fleet, request = _run_then_say(tmp_path, monkeypatch, {1: _CANCELLED})
    outdir = tmp_path / "out"
    for index in range(6):
        (outdir / f"d{index}" / "stdout.bin").write_bytes(b"previous run\n")

    code, report, _ = _attach(tmp_path, request, capsys, *attach_flags)

    assert code == EXIT_CORNER_ERRORED
    assert _states(report) == ["collected", "failed", "collected"]
    assert not (outdir / "d2").exists()
    assert not (outdir / "d3").exists()
    for index in (0, 1, 4, 5):
        assert (outdir / f"d{index}" / "stdout.bin").read_bytes() == (
            b"ngspice-46 stub banner\n"
        )


def test_collect_partial_keeps_an_unlaunched_shard_unfinished(
    tmp_path, monkeypatch, capsys
):
    """A shard the map records as ``submitted`` that the fleet says nothing
    about is still reported unlaunched."""
    fleet, request = _run_then_say(tmp_path, monkeypatch, {})
    document = json.loads(_map(tmp_path).read_text())
    document["shards"][1]["state"] = "submitted"
    _map(tmp_path).write_text(json.dumps(document))
    job_id = document["shards"][1]["job_id"]
    monkeypatch.setattr(
        sb,
        "_read_status",
        lambda config, job, runner: None if job == job_id else fleet.poll(config, job),
    )
    code, report, _ = _attach(tmp_path, request, capsys, "--collect-partial")

    assert _states(report) == ["collected", "unlaunched", "collected"]
    remote = report["environment"]["remote"]
    assert [s["state"] for s in remote["unfinished_shards"]] == ["unlaunched"]
    assert _codes(report)[2:4] == ["batch_shard_unfinished"] * 2


def test_single_job_attach_still_fails_fast_on_a_cancelled_job(tmp_path, monkeypatch):
    """One job id (no shard map) keeps the fail-fast: the run-level error
    envelope, no report."""
    fleet, request = _run_then_say(tmp_path, monkeypatch, {}, count=2)
    (job_id,) = fleet.specs
    fleet.status = dict(_CANCELLED)
    with pytest.raises(SimError) as err:
        _run(tmp_path, request, attach_job_id=job_id, max_units_per_job=2)
    assert err.value.code == "batch_job_cancelled"
