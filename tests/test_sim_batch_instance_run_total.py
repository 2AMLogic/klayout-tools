"""``environment.remote.instance_time`` after a ``--resume`` (issue #12524):
the sum covers the jobs of every invocation of the run, from the readings the
run kept, and says ``partial`` when one of them has none.

The three-shard resume and its replay are in
``test_sim_batch_instance_time.py``; the roll-up's own arithmetic is in
``test_sim_batch_instance_rollup.py``.
"""

from __future__ import annotations

import copy

import pytest

from helpers.batch_ledger_fakes import FleetLedger
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_history as history
from klayout_tools import sim_batch_instance_records as records
from klayout_tools import sim_batch_instance_time as instance_time
from klayout_tools import sim_batch_run_jobs as run_jobs
from klayout_tools.sim_batch_resume_receipt import REPLACED_RECEIPT_LAUNCH
from test_sim_batch import _config
from test_sim_batch_instance_records import JOB, OTHER
from test_sim_batch_resume_harvest_run import _harvest_run_fixture
from test_sim_batch_run_jobs import _one_job_at_a_time
from test_sim_decks_resume_running_job import IDS, install_fleet
from test_sim_decks_resume_running_job import _request as _deck_request
from test_sim_decks_resume_running_job import _run as _run_decks

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _serve(monkeypatch, *, wall=60, cost="0.0100") -> FleetLedger:
    """Every job the run launches is recorded as one launch of ``wall`` s."""
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.launch(job_id, wall=wall, cost=cost)
    monkeypatch.setattr(sb, "_run_subprocess", ledger.serving(sb._run_subprocess))
    return ledger


def _total(report) -> dict:
    return report["environment"]["remote"]["instance_time"]


def _assert_subtotal(total, known, incomplete) -> None:
    assert total["status"] == "partial"
    assert total["estimated_instance_seconds"] is None
    assert total["known_instance_seconds"] == known
    assert total["incomplete_jobs"] == incomplete
    assert total["estimated_cost"]["status"] == "partial"
    assert total["estimated_cost"]["amount"] is None


# --------------------------------------------------------------------------- #
# Corner grids
# --------------------------------------------------------------------------- #


def test_a_resume_with_one_unsplit_job_sums_both_jobs(tmp_path, monkeypatch):
    """No ``fleet[]``: the block is the new job's own, and its reading alone
    would be half of what the run used."""
    run, _ = _one_job_at_a_time(tmp_path, monkeypatch, skip_in_first_job=True)
    ledger = _serve(monkeypatch)
    first = run(resume=True)["environment"]["remote"]
    assert first["instance_time"]["estimated_instance_seconds"] == 60
    assert "jobs" not in first["instance_time"]  # the whole run: its own block

    second = run(resume=True)

    remote = second["environment"]["remote"]
    assert "fleet" not in remote
    total = remote["instance_time"]
    assert (total["status"], total["estimated_instance_seconds"]) == ("complete", 120)
    assert total["estimated_cost"]["amount"] == 0.02
    assert [job["job_id"] for job in total["jobs"]] == [
        remote["job_id"],
        first["job_id"],
    ]
    assert all(len(job["attempts"]) == 1 for job in total["jobs"])
    assert ledger.reads == [first["job_id"], remote["job_id"]]
    # The run's job list has each job's own reading, never the sum.
    for job in remote["run"]["jobs"]:
        assert job["instance_time"]["estimated_instance_seconds"] == 60
        assert "jobs" not in job["instance_time"]

    assert run(resume=True)["environment"]["remote"] == remote  # a replay
    assert len(ledger.reads) == 2


def test_an_earlier_job_without_a_reading_makes_the_total_partial(
    tmp_path, monkeypatch
):
    """A resume that follows the same job again is still that one job's run.
    Once the run's history is lost, the next one knows the first job only
    from the units it ran, and has no reading of it."""
    run, artifacts = _one_job_at_a_time(tmp_path, monkeypatch, skip_in_first_job=True)
    _serve(monkeypatch)
    first = run()["environment"]["remote"]["job_id"]
    again = run(resume=True)["environment"]["remote"]
    assert again["job_id"] == first and "jobs" not in again["instance_time"]
    assert again["instance_time"]["estimated_instance_seconds"] == 60
    (artifacts / "batch-run-history.json").unlink()

    total = _total(run(resume=True))

    _assert_subtotal(total, known=60, incomplete=1)
    assert total["jobs"][1]["job_id"] == first
    assert total["jobs"][1]["reason"] == "job_not_followed"


def test_an_earlier_reading_still_open_keeps_its_reason_in_the_total(
    tmp_path, monkeypatch
):
    run, _ = _one_job_at_a_time(tmp_path, monkeypatch, skip_in_first_job=True)
    ledger = _serve(monkeypatch)
    close = ledger.populate
    ledger.populate = lambda job_id: ledger.launch(job_id, closed=False)
    run(resume=True)
    ledger.populate = close

    total = _total(run(resume=True))

    _assert_subtotal(total, known=60, incomplete=1)
    assert total["jobs"][1]["reason"] == "completion_record_pending"


def test_restored_shards_count_with_the_reading_they_kept(tmp_path, monkeypatch):
    """Without a checkpoint the resume lists the collected shards again beside
    the new one. None of them is read a second time."""
    _, run, _, _ = _harvest_run_fixture(
        tmp_path,
        monkeypatch,
        fail_second_shard=True,
        supplies=(1.6, 1.8, 2.0),
        hosts=3,
    )
    ledger = _serve(monkeypatch)
    run()

    remote = run(resume=True)["environment"]["remote"]

    assert len(remote["fleet"]) == 3
    total = remote["instance_time"]
    assert (total["status"], total["estimated_instance_seconds"]) == ("complete", 240)
    listed = [entry["job_id"] for entry in remote["fleet"]]
    assert [job["job_id"] for job in total["jobs"][:3]] == listed
    assert total["job_count"] == 4 and len(ledger.reads) == 4


def _finish(
    tmp_path, monkeypatch, remote, corners, *, request=None, hosts=1, reused=False
):
    """``history.finish`` of a resumed run whose dispatch returned ``remote``."""
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.launch(job_id, wall=60, cost="0.0100")
    monkeypatch.setattr(sb, "_run_subprocess", lambda argv, _: ledger.read(argv))
    monkeypatch.setattr(sb, "resolve_batch_config", lambda *a, **kw: _config(tmp_path))
    state = history.begin(str(tmp_path), "fp", request or {}, hosts, True, reused, None)
    instance_time.note_followed(remote)
    return history.finish(state, remote, corners, len(corners))


def test_a_replaced_job_that_ran_no_unit_is_not_left_out(tmp_path, monkeypatch):
    """The receipt of a failed job says it launched. No unit names it and the
    report has no job list, but the run paid for it."""
    remote = {
        "job_id": OTHER,
        "state": "done",
        REPLACED_RECEIPT_LAUNCH: (JOB, "2027-01-01T00:00:00Z"),
    }
    corners = [{"job_id": OTHER, "diagnostics": []}]

    report = _finish(tmp_path, monkeypatch, remote, corners)

    _assert_subtotal(report["instance_time"], known=60, incomplete=1)
    assert [job["job_id"] for job in report["instance_time"]["jobs"]] == [OTHER, JOB]


def test_an_ordinary_job_of_a_split_policy_counts_the_restored_units_job(
    tmp_path, monkeypatch
):
    """``job_ceiling_check: "split"`` may still submit one unsplit job, whose
    report has no job list either."""
    request = {"batch": {"job_ceiling_check": "split"}}
    corners = [{"job_id": job_id, "diagnostics": []} for job_id in (JOB, OTHER)]

    report = _finish(
        tmp_path,
        monkeypatch,
        {"job_id": OTHER, "state": "done"},
        corners,
        request=request,
    )

    assert "run" not in report
    _assert_subtotal(report["instance_time"], known=60, incomplete=1)
    assert [job["job_id"] for job in report["instance_time"]["jobs"]] == [OTHER, JOB]


def test_units_of_no_named_job_leave_no_total(tmp_path, monkeypatch):
    """Restored from a record that predates the units' ``job_id``."""
    corners = [{"job_id": JOB, "diagnostics": []}, {"diagnostics": []}]

    report = _finish(tmp_path, monkeypatch, {"job_id": JOB, "state": "done"}, corners)

    _assert_subtotal(report["instance_time"], known=60, incomplete=0)


def test_a_run_not_observed_from_the_start_has_no_total(tmp_path, monkeypatch):
    fleet = {"fleet": [{"job_id": JOB, "state": "done"}]}
    corners = [{"job_id": JOB, "diagnostics": []}]

    report = _finish(tmp_path, monkeypatch, fleet, corners, hosts=2, reused=True)

    assert report["run"]["history_coverage"] == "partial"
    _assert_subtotal(report["instance_time"], known=60, incomplete=0)


# --------------------------------------------------------------------------- #
# Deck lists
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("cap", [{}, {"max_units_per_job": 2}], ids=["one", "split"])
def test_a_resumed_deck_list_never_reports_its_own_jobs_as_the_total(
    tmp_path, tmp_path_factory, monkeypatch, cap
):
    fleet = install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))
    _serve(monkeypatch)
    path = _deck_request(tmp_path, **cap)
    first = _run_decks(path, resume=False)
    earlier = list(fleet.launched)
    assert _total(first)["status"] == "complete"
    (tmp_path / "d3.spice").write_text("* d3, edited\n")

    second = _run_decks(path)

    (new,) = [job for job in fleet.launched if job not in earlier]
    assert second["environment"]["resume"]["resumed_ids"] == IDS[:3]
    total = _total(second)
    _assert_subtotal(total, known=60, incomplete=len(earlier))
    assert total["jobs"][0]["job_id"] == new
    assert sorted(job["job_id"] for job in total["jobs"][1:]) == sorted(earlier)


def test_a_first_deck_run_with_resume_keeps_its_own_total(
    tmp_path, tmp_path_factory, monkeypatch
):
    install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))
    _serve(monkeypatch)

    block = _total(_run_decks(_deck_request(tmp_path)))

    assert (block["status"], block["estimated_instance_seconds"]) == ("complete", 60)
    assert "jobs" not in block


def test_deck_units_kept_by_a_capacity_retry_are_covered_by_their_shard(
    tmp_path, monkeypatch
):
    """The retry restores the units of shards the same report still lists. An
    unreadable job record changes nothing: accounting never decides a run."""
    ledger = FleetLedger()
    for job_id in (JOB, OTHER):
        ledger.launch(job_id, wall=60)
    monkeypatch.setattr(sb, "_run_subprocess", lambda argv, _: ledger.read(argv))
    monkeypatch.setattr(sb, "resolve_batch_config", lambda *a, **kw: _config(tmp_path))
    (tmp_path / "batch-deck-jobs.json").write_text("not json")
    shards = [
        {"job_id": job_id, "unit_ids": [unit], "remote": {"state": "done"}}
        for job_id, unit in ((JOB, "d0"), (OTHER, "d1"))
    ]

    def report(restored):
        environment = {
            "remote": {"shards": copy.deepcopy(shards)},
            "resume": {"resumed_ids": restored},
        }
        return instance_time.attached(
            {"environment": environment}, {}, "batch", str(tmp_path)
        )

    assert _total(report(["d0"]))["status"] == "complete"
    assert _total(report(["d0", "d2"]))["status"] == "partial"


# --------------------------------------------------------------------------- #
# The readings a run keeps
# --------------------------------------------------------------------------- #


def _reading(tmp_path, *, closed=True) -> dict:
    ledger = FleetLedger()
    ledger.launch(JOB, wall=60, cost="0.0100", closed=closed)
    block = {"job_id": JOB, "state": "done"}
    instance_time.attach(
        block,
        resolve=lambda: _config(tmp_path),
        runner=lambda argv, _: ledger.read(argv),
    )
    return block["instance_time"]


def test_a_reading_taken_after_collection_replaces_the_one_that_knew_nothing(
    tmp_path,
):
    """The fleet closes a launch after the client collected the job, so the
    reading is the one value a later look may still add."""
    pending, closed = _reading(tmp_path, closed=False), _reading(tmp_path)
    collected = {"job_id": JOB, "state": "done", "client_collected_at": "c1"}
    row: dict = {"job_id": JOB}

    for observed, kept in (
        (pending, pending),
        (closed, closed),
        (pending, closed),  # a later failure to read erases nothing
        (records.summarize_jobs([(JOB, closed)]), closed),  # not a job's own
    ):
        run_jobs.retain(
            row, {**collected, "client_collected_at": "c2", "instance_time": observed}
        )
        assert row["record"]["instance_time"] == kept
    run_jobs.retain(row, collected)
    assert row["record"]["instance_time"] == closed


def test_only_a_reading_that_can_be_summed_is_one(tmp_path):
    good = _reading(tmp_path)
    assert records.reading_of({"instance_time": good}) is good
    cost = good["estimated_cost"]
    for bad in (
        None,
        "60 s",
        {"status": "complete"},
        records.summarize_jobs([(JOB, good)]),
        {**good, "known_instance_seconds": None},  # complete, and no time
        {**good, "known_instance_seconds": "60"},
        {**good, "known_instance_seconds": True},
        {**good, "estimated_cost": None},
        {**good, "estimated_cost": {"status": "complete"}},
        {**good, "estimated_cost": {**cost, "known_amount": float("nan")}},
    ):
        assert records.reading_of({"instance_time": bad}) is None
    assert records.reading_of(None) is None


def test_a_run_nothing_was_read_for_is_summed_from_what_it_kept(tmp_path):
    """Every unit came from the checkpoint, so the report lists no job. A run
    recorded before any reading was kept stays as it is."""
    kept = [{"job_id": JOB, "instance_time": _reading(tmp_path)}, {"job_id": OTHER}]

    report = instance_time.with_run_total(None, None, kept)

    _assert_subtotal(report["instance_time"], known=60, incomplete=1)
    assert instance_time.with_run_total(None, None, [{"job_id": JOB}]) is None
    fleet = {"fleet": [{"job_id": OTHER}, None]}
    report = instance_time.with_run_total(fleet, None, kept)
    jobs = report["instance_time"]["jobs"]
    assert [job and job["job_id"] for job in jobs] == [OTHER, None, JOB]


def test_a_restored_single_job_report_does_not_bring_its_sum_as_a_reading(tmp_path):
    """A resume that retries units of a finished run lists the recorded
    single-job block in ``fleet[]``, and that block may carry the run's sum."""
    own = _reading(tmp_path)
    total = records.summarize_jobs([(JOB, own), (OTHER, own)])
    entries = [{"job_id": JOB, "instance_time": total}, {"job_id": OTHER}, None]
    new = "klt-sim-00112233445566ff"
    current = [(JOB, own), (OTHER, own), None, (new, own)]
    remote = {"fleet": [*entries, {"job_id": new, "instance_time": own}]}

    for kept, expected in (({"instance_time": own}, own), ({}, None)):
        report = instance_time.with_run_total(
            remote, current, [{"job_id": JOB, **kept}]
        )
        assert report["fleet"][0].get("instance_time") == expected
        assert report["fleet"][1:] == remote["fleet"][1:]
    assert remote["fleet"][0]["instance_time"] is total  # the input is not edited


# --------------------------------------------------------------------------- #
# The read budget
# --------------------------------------------------------------------------- #


def test_no_read_may_outlast_the_reports_budget(tmp_path, monkeypatch):
    """Each read gets 30 s, or what is left of the 120 s if that is less."""
    now = [1000.0]
    monkeypatch.setattr(instance_time.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(instance_time, "_READ_WORKERS", 1)
    ledger, allowed = FleetLedger(), []

    def read(argv, timeout_s):
        allowed.append(timeout_s)
        now[0] += 29.0
        return ledger.read(argv)

    jobs = [f"klt-sim-{index:016x}" for index in range(6)]
    remote = {"fleet": [{"job_id": job_id, "state": "done"} for job_id in jobs]}
    instance_time.attach(remote, resolve=lambda: _config(tmp_path), runner=read)

    assert allowed == [30.0, 30.0, 30.0, 30.0, 4.0]
    last = remote["fleet"][-1]["instance_time"]
    assert last["reason"] == "ledger_read_skipped"
