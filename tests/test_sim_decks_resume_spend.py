"""Ways a ``batch`` deck list once paid for more jobs than it should (issue
#10669): a set's aggregate report replacing a member's job records, a newly
launched job giving up its ``max_concurrent_jobs`` slot while still running,
and a record from an older klt lost to a changed wait setting. No cloud call
is made."""

from __future__ import annotations

import json
import subprocess

import pytest

from klayout_tools import cli, sim, sim_decks_reattach, sim_set
from klayout_tools import sim_batch as sb
from klayout_tools.sim_decks_jobs import EARLIER_JOBS_FILENAME
from test_sim_decks import write_request
from test_sim_decks_resume_older_records import _drop_digests
from test_sim_decks_resume_running_job import (
    IDS,
    _codes,
    _request,
    _run,
    _statuses,
    install_fleet,
)

RECORDS = (
    sb.BATCH_RECEIPT_FILENAME,
    sb.BATCH_SHARDS_FILENAME,
    EARLIER_JOBS_FILENAME,
)


@pytest.fixture
def fleet(monkeypatch, tmp_path_factory):
    return install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))


@pytest.mark.parametrize("name", RECORDS)
@pytest.mark.parametrize("portable", [False, True], ids=["absolute", "portable"])
def test_a_set_never_replaces_a_members_job_record(tmp_path, fleet, name, portable):
    path = _request(tmp_path, max_units_per_job=2)
    out = tmp_path / "set"
    with pytest.raises(sim.SimError, match=f"member job record.*{name}") as refused:
        sim_set.run_sim_set(
            [str(path)],
            outdir=str(out),
            aggregate_path=str(out / "request" / name),
            portable_paths=portable,
            sleep=lambda _s: None,
        )
    assert refused.value.code == "batch_shard_manifest_report_out"
    assert fleet.new_jobs() == []


def test_the_cli_refuses_the_same_set_before_the_first_launch(tmp_path, fleet):
    path = _request(tmp_path, max_units_per_job=2)
    out = tmp_path / "set"
    records = str(out / "request" / sb.BATCH_SHARDS_FILENAME)
    argv = ["sim", "--batch-set", str(path), "-o", str(out), "--report-out", records]
    fleet.decks = {"d0": "running", "d3": "running"}
    for command in (argv, [*argv, "--resume"]):
        assert cli.main(command) == 1
        assert fleet.new_jobs() == []


def test_a_launched_job_that_is_still_running_keeps_its_slot(tmp_path, fleet):
    path = _request(tmp_path, max_units_per_job=1, max_concurrent_jobs=2)
    fleet.decks = {"d0": "running", "d1": "failed", "d2": "failed", "d3": "failed"}
    _run(path, resume=False)
    assert fleet.new_jobs() == [[deck] for deck in IDS]

    fleet.decks = dict.fromkeys(IDS, "running")
    report = _run(path)
    assert len(fleet.new_jobs()) == 1  # d0 holds the other slot
    codes = [unit["diagnostics"][0]["code"] for unit in report["units"]]
    assert sorted(codes) == ["batch_concurrency_held"] * 2 + ["batch_poll_timeout"] * 2

    fleet.decks = {}
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert len(fleet.new_jobs()) == 2


def test_a_first_run_stays_under_the_cap_after_the_wait_ends(tmp_path, fleet):
    path = _request(tmp_path, max_units_per_job=1, max_concurrent_jobs=1)
    fleet.decks = dict.fromkeys(IDS, "running")
    report = _run(path, resume=False)
    assert len(fleet.new_jobs()) == 1
    assert _codes(report) == {"batch_concurrency_held", "batch_poll_timeout"}


@pytest.mark.parametrize("retries", [0, 1])
def test_a_refused_launch_gives_its_slot_back(tmp_path, fleet, monkeypatch, retries):
    path = _request(
        tmp_path, max_units_per_job=1, max_concurrent_jobs=1, capacity_retries=retries
    )
    if retries:
        fleet.decks["d1"] = "running"
        monkeypatch.setattr(sb.time, "sleep", lambda _: None)
    launch = sb.launch_job
    refused: list[str] = []

    def refuse_first(config, job_id, *, on_phase, **kwargs):
        if refused:
            return launch(config, job_id, on_phase=on_phase, **kwargs)
        refused.append(job_id)
        on_phase("launching")
        on_phase("launch_refused")
        raise sb.BatchError("no capacity", code=sb.BATCH_NO_CAPACITY_CODE)

    monkeypatch.setattr(sb, "launch_job", refuse_first)
    report = _run(path, resume=False)
    if retries:
        # The retry must respect the slot d1 kept after its poll timed out.
        assert fleet.new_jobs() == [["d1"]]
        assert _codes(report) == {"batch_concurrency_held", "batch_poll_timeout"}
        assert report["environment"]["remote"]["capacity_retry_passes"]["0"] == 1
        # A later resume follows d1 and keeps the refused reservation for d0.
        assert _codes(_run(path)) == {"batch_concurrency_held", "batch_poll_timeout"}
        assert fleet.new_jobs() == []
        fleet.decks.clear()
        assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
        assert refused[0] in fleet.launched
        assert fleet.new_jobs() == [["d0"], ["d2"], ["d3"]]
    else:
        assert len(fleet.new_jobs()) == 3
        assert sorted(_statuses(report).values()) == ["error"] + ["pass"] * 3


def test_a_launch_that_never_answered_keeps_its_slot(tmp_path, fleet, monkeypatch):
    path = _request(tmp_path, max_units_per_job=1, max_concurrent_jobs=1)

    def silent(config, job_id, *, on_phase, **kwargs):
        on_phase("launching")
        raise sb.BatchError("timed out") from subprocess.TimeoutExpired("launch", 1)

    monkeypatch.setattr(sb, "launch_job", silent)
    fleet.decks = dict.fromkeys(IDS)  # no status.json yet
    report = _run(path, resume=False)
    codes = sorted(unit["diagnostics"][0]["code"] for unit in report["units"])
    assert codes == ["batch_concurrency_held"] * 3 + ["batch_error"]


def test_a_failing_slot_check_never_blocks_the_waiting_shards(
    tmp_path, fleet, monkeypatch
):
    path = _request(tmp_path, max_units_per_job=1, max_concurrent_jobs=1)

    def broken(*args):
        raise RuntimeError("status reader broke")

    monkeypatch.setattr(sim_decks_reattach, "keeps_slot", broken)
    fleet.decks = dict.fromkeys(IDS, "running")
    with pytest.raises(RuntimeError, match="status reader broke"):
        _run(path, resume=False)
    assert len(fleet.new_jobs()) == 1


@pytest.mark.parametrize("submit_only", [False, True], ids=["waited", "submit-only"])
@pytest.mark.parametrize("batch", [{}, {"max_units_per_job": 2}], ids=["one", "two"])
def test_a_changed_wait_setting_keeps_the_job_of_an_older_record(
    tmp_path, fleet, batch, submit_only
):
    """``request_sha256`` covers ``poll_timeout_s``, which only says how long
    this client waits."""
    path = _request(tmp_path, **batch)
    fleet.decks = {"d0": "running", "d3": "running"}
    _run(path, resume=False, submit_only=submit_only)
    fleet.new_jobs()
    _drop_digests(path)
    request = json.loads(path.read_text())
    request["batch"]["poll_timeout_s"] = 10
    write_request(tmp_path, request)

    assert _codes(_run(path)) == {"batch_poll_timeout"}
    assert fleet.new_jobs() == []
    fleet.decks = {}
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == []


def test_a_corner_sweeps_receipt_is_not_a_deck_job(tmp_path, fleet):
    path = _request(tmp_path)
    (tmp_path / "out").mkdir()
    receipt = {
        "job_id": "klt-sim-0123456789ab",
        "request_sha256": "0" * 64,
        "netlist_sha256": "1" * 64,
        "state": None,
    }
    (tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == [IDS]
