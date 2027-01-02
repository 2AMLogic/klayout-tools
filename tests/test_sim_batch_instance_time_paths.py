"""``instance_time`` on the other ``klt sim --backend batch`` report paths
(issue #12524) -- deck lists, split and unsplit, and command lists -- and on
each shape of ``environment.remote`` the field is written to.

The corner-grid reports are in ``test_sim_batch_instance_time.py``.
"""

from __future__ import annotations

import copy
import json

import pytest

from helpers.batch_ledger_fakes import PRIVATE_VALUES, FleetLedger
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_instance_time as instance_time
from klayout_tools.sim import run_sim
from test_sim_batch import FAKE_BUCKET, _config
from test_sim_commands import (  # noqa: F401 - `fake` and `no_local_run` are fixtures
    _approvals,
    _unit_outputs,
    fake,
    no_local_run,
)
from test_sim_commands import _request as _command_request
from test_sim_decks_batch_split import (
    _install_and_fleet,
    _request,
    _run,
    _staged_ids,
)
from test_sim_decks_capacity_provenance import _fleet

JOB = "klt-sim-0123456789abcdef"
OTHER = "klt-sim-fedcba9876543210"
THIRD = "klt-sim-00112233445566ff"


def _serve(monkeypatch, ledger: FleetLedger) -> None:
    monkeypatch.setattr(sb, "_run_subprocess", ledger.serving(sb._run_subprocess))


# --------------------------------------------------------------------------- #
# Deck lists
# --------------------------------------------------------------------------- #


def test_split_decks_report_each_job_and_their_sum(tmp_path, monkeypatch):
    """The job that ran ``d0`` was reclaimed once (30 s, then 60 s); the other
    ran 120 s beside it. 90 s and 120 s per job, 210 s for the request."""
    fleet = _install_and_fleet(monkeypatch)
    ledger = FleetLedger()

    def populate(job_id):
        if "d0" in _staged_ids(fleet.specs[job_id]):
            ledger.launch(job_id, wall=30, cost="0.0100", outcome="interrupted")
            ledger.launch(job_id, wall=60, cost="0.0200")
        else:
            ledger.launch(job_id, wall=120, cost="0.0200")

    ledger.populate = populate
    _serve(monkeypatch, ledger)

    report = _run(tmp_path, _request(tmp_path, count=4, max_units_per_job=2))

    remote = report["environment"]["remote"]
    shards = remote["shards"]
    assert [shard["unit_ids"] for shard in shards] == [["d0", "d1"], ["d2", "d3"]]
    own = [shard["remote"]["instance_time"] for shard in shards]
    assert [block["estimated_instance_seconds"] for block in own] == [90, 120]
    assert [len(block["attempts"]) for block in own] == [2, 1]
    assert [block["estimated_cost"]["amount"] for block in own] == [0.03, 0.02]
    rollup = remote["instance_time"]
    assert rollup["status"] == "complete"
    assert rollup["estimated_instance_seconds"] == 210
    assert rollup["estimated_cost"] == {
        "status": "complete",
        "amount": 0.05,
        "known_amount": 0.05,
        "currency": "USD",
    }
    assert [job["job_id"] for job in rollup["jobs"]] == [s["job_id"] for s in shards]
    assert sorted(ledger.reads) == sorted(fleet.specs)
    assert report["status"] == "pass"
    text = json.dumps(report)
    assert all(private not in text for private in (*PRIVATE_VALUES, FAKE_BUCKET))


def test_an_unsplit_deck_job_reports_its_own_time(tmp_path, monkeypatch):
    fleet = _install_and_fleet(monkeypatch)
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.launch(job_id, wall=90, cost="0.0100")
    _serve(monkeypatch, ledger)

    report = _run(tmp_path, _request(tmp_path, count=2))

    remote = report["environment"]["remote"]
    assert "shards" not in remote
    assert remote["instance_time"]["estimated_instance_seconds"] == 90
    assert remote["instance_time"]["attempt_count"] == 1
    assert ledger.reads == list(fleet.specs) == [remote["job_id"]]
    assert report["status"] == "pass"


def test_refused_deck_shards_keep_their_place_and_the_run_its_verdict(
    tmp_path, monkeypatch
):
    """Neither shard got an instance. The fleet closed one launch as
    ``no_capacity`` -- a known zero, though the job may yet be launched --
    and left no record of the other: nothing here reads as a finished total."""
    _fleet(monkeypatch, refusals=1)
    ledger = FleetLedger()
    refused: list[str] = []

    def populate(job_id):
        refused.append(job_id)
        if len(refused) == 1:
            ledger.launch(job_id, outcome="no_capacity")
        else:
            ledger.objects[job_id] = {}

    ledger.populate = populate
    _serve(monkeypatch, ledger)
    request = _request(tmp_path, count=2, max_units_per_job=1, capacity_retries=0)

    report = _run(tmp_path, request)

    remote = report["environment"]["remote"]
    assert report["status"] == "error"
    assert [shard["state"] for shard in remote["shards"]] == ["failed", "failed"]
    rollup = remote["instance_time"]
    assert [job["job_id"] for job in rollup["jobs"]] == [
        shard["job_id"] for shard in remote["shards"]
    ]
    by_job = {job["job_id"]: job for job in rollup["jobs"]}
    assert by_job[refused[0]]["status"] == "partial"
    assert by_job[refused[0]]["known_instance_seconds"] == 0
    assert by_job[refused[1]]["status"] == "unknown"
    assert rollup["status"] == "partial"
    assert rollup["estimated_instance_seconds"] is None
    assert rollup["incomplete_jobs"] == 2


# --------------------------------------------------------------------------- #
# Command lists
# --------------------------------------------------------------------------- #


def test_a_command_list_job_reports_its_time(tmp_path, monkeypatch, fake, no_local_run):  # noqa: F811
    fake.outputs = _unit_outputs()
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.launch(job_id, wall=90, cost="0.0100")
    _serve(monkeypatch, ledger)

    report = run_sim(
        _command_request(tmp_path),
        backend="batch",
        command_approvals=_approvals(tmp_path),
    )

    remote = report["environment"]["remote"]
    assert report["status"] == "pass"
    assert remote["instance_time"]["estimated_instance_seconds"] == 90
    assert remote["instance_time"]["source"] == "fleet_completion_record"
    assert ledger.reads == [remote["job_id"]]
    assert no_local_run == []


def test_a_command_list_job_without_records_stays_unknown(tmp_path, fake, no_local_run):  # noqa: F811
    """The shared fake knows no ledger: the read finds no launch record, and
    the units' verdict is what it was."""
    fake.outputs = _unit_outputs(rc=2)

    report = run_sim(
        _command_request(tmp_path),
        backend="batch",
        command_approvals=_approvals(tmp_path),
    )

    block = report["environment"]["remote"]["instance_time"]
    assert block["status"] == "unknown"
    assert block["estimated_instance_seconds"] is None
    assert report["status"] == "error"
    assert report["units"][0]["exit_code"] == 2


# --------------------------------------------------------------------------- #
# The shapes of ``environment.remote``
# --------------------------------------------------------------------------- #


def _ledger(**walls) -> FleetLedger:
    ledger = FleetLedger()
    for job_id, wall in walls.items():
        ledger.launch(job_id.replace("_", "-"), wall=wall, cost="0.0100")
    return ledger


def _attach(remote, ledger: FleetLedger, tmp_path) -> None:
    """``attach`` with the ledger where the test's configuration puts it."""
    instance_time.attach(
        remote, resolve=lambda: _config(tmp_path), runner=_run_ledger(ledger)
    )


def _run_ledger(ledger):
    def run(argv, timeout_s):
        return ledger.read(argv)

    return run


def test_a_block_that_names_no_job_is_left_alone(tmp_path):
    ledger = FleetLedger()
    asked: list[int] = []

    def resolve():
        asked.append(1)
        return _config(tmp_path)

    for remote in (None, [], {"provider": "aws-batch-fleet"}, {"job_id": ""}):
        before = copy.deepcopy(remote)
        instance_time.attach(remote, resolve=resolve, runner=_run_ledger(ledger))
        assert remote == before
    assert ledger.reads == [] and asked == []  # nothing to locate either


def test_a_fleet_is_rolled_up_in_shard_order_with_lost_shards_kept(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=90)
    ledger.launch(OTHER, wall=120)
    remote = {
        "fleet": [
            {"job_id": JOB, "state": "done"},
            None,
            "not a record",
            {"job_id": OTHER, "state": "done"},
        ]
    }

    _attach(remote, ledger, tmp_path)

    assert remote["fleet"][1] is None and remote["fleet"][2] == "not a record"
    rollup = remote["instance_time"]
    assert [job and job["job_id"] for job in rollup["jobs"]] == [JOB, None, None, OTHER]
    assert rollup["status"] == "partial"
    assert rollup["known_instance_seconds"] == 210
    assert (rollup["job_count"], rollup["incomplete_jobs"]) == (4, 2)
    assert remote["fleet"][0]["instance_time"]["estimated_instance_seconds"] == 90


def test_a_job_named_twice_is_read_once_and_the_run_block_is_left_alone(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=30)
    ledger.launch(JOB, wall=60)
    run = {"rounds": 2, "jobs": [{"job_id": OTHER}, {"job_id": JOB}]}
    remote = {
        "fleet": [{"job_id": JOB, "state": "done"}, {"job_id": JOB, "state": "done"}],
        "run": copy.deepcopy(run),
    }

    _attach(remote, ledger, tmp_path)

    assert ledger.reads == [JOB]
    rollup = remote["instance_time"]
    assert rollup["estimated_instance_seconds"] == 90 and rollup["job_count"] == 2
    # A replay rebuilds ``run`` from the run's history: nothing is kept there.
    assert remote["run"] == run
    # Each block is its own copy: editing one leaves the other as it was.
    first, second = remote["fleet"]
    assert first["instance_time"] == second["instance_time"]
    first["instance_time"]["attempts"].clear()
    assert len(second["instance_time"]["attempts"]) == 2


def test_an_unsplit_block_has_its_own_reading_and_no_roll_up(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=90)
    remote = {"job_id": JOB, "state": "done", "run": {"rounds": 2}}

    _attach(remote, ledger, tmp_path)

    assert remote["instance_time"]["estimated_instance_seconds"] == 90
    assert "attempts" in remote["instance_time"]
    assert remote["run"] == {"rounds": 2}


def test_deck_shards_take_the_job_from_the_summary_and_the_state_from_its_block(
    tmp_path,
):
    """A shard summary's ``state`` is the client's (``collected``, ``failed``),
    not the job's: a shard that ``failed`` on download is not a finished job."""
    ledger = FleetLedger()
    for job_id in (JOB, OTHER, THIRD):
        ledger.launch(job_id, wall=60)
    remote = {
        "split": True,
        "shards": [
            {"job_id": JOB, "state": "collected", "remote": {"state": "done"}},
            {"job_id": OTHER, "state": "failed", "remote": {"state": None}},
            {"job_id": THIRD, "state": "failed", "remote": None},
            {"state": "failed", "remote": {}},
            "not a shard",
        ],
    }

    _attach(remote, ledger, tmp_path)

    shards = remote["shards"]
    assert shards[0]["remote"]["instance_time"]["status"] == "complete"
    assert shards[1]["remote"]["instance_time"]["status"] == "partial"
    assert shards[1]["remote"]["instance_time"]["reason"] == "job_not_terminal"
    assert shards[2]["remote"] is None and shards[3]["remote"] == {}
    rollup = remote["instance_time"]
    assert [job and job["status"] for job in rollup["jobs"]] == [
        "complete",
        "partial",
        "partial",
        None,
        None,
    ]
    assert rollup["known_instance_seconds"] == 180
    assert rollup["estimated_instance_seconds"] is None


# --------------------------------------------------------------------------- #
# Where a job's ledger is
# --------------------------------------------------------------------------- #


def test_the_ledger_prefix_comes_from_the_fleet_configuration(tmp_path):
    config = _config(tmp_path)
    assert instance_time.records_uri(config, JOB) == (
        f"s3://{FAKE_BUCKET}/_records/{JOB}/"
    )

    env = tmp_path / sb.FLEET_CONFIG_FILENAME
    env.write_text('BATCH_RECORDS_PREFIX="/ledger/"\n')

    assert instance_time.records_uri(config, JOB) == f"s3://{FAKE_BUCKET}/ledger/{JOB}/"


def test_every_job_is_read_where_the_request_says_the_fleet_is(tmp_path):
    ledger = FleetLedger()
    ledger.launch(JOB, wall=90)
    asked: list[int] = []

    def resolve():
        asked.append(1)
        return _config(tmp_path)

    first = {"fleet": [{"job_id": JOB, "state": "done"}, {"job_id": OTHER}]}
    instance_time.attach(first, resolve=resolve, runner=_run_ledger(ledger))

    assert first["instance_time"]["jobs"][0]["estimated_instance_seconds"] == 90
    assert asked == [1]  # resolved once for the report, not once per job

    def refuse():
        raise RuntimeError("no fleet configured here")

    for kwargs in ({}, {"resolve": refuse}):
        block = {"job_id": JOB, "state": "done"}
        instance_time.attach(block, runner=_run_ledger(ledger), **kwargs)
        assert block["instance_time"]["status"] == "unknown"
        assert block["instance_time"]["reason"] == "ledger_not_located"


def test_a_name_that_is_no_job_id_is_never_put_in_a_uri(tmp_path):
    ledger = FleetLedger()
    block = {"job_id": "../../jobs", "state": "done"}

    instance_time.attach(
        block, resolve=lambda: _config(tmp_path), runner=_run_ledger(ledger)
    )

    assert block["instance_time"]["reason"] == "ledger_not_located"
    assert ledger.reads == []


# --------------------------------------------------------------------------- #
# Which jobs an invocation reads
# --------------------------------------------------------------------------- #


def _two_job_fleet() -> dict:
    return {
        "fleet": [{"job_id": JOB, "state": "done"}, {"job_id": OTHER, "state": "done"}]
    }


def test_only_the_followed_jobs_are_read_and_the_rest_are_unknown(tmp_path):
    ledger = _ledger(**{JOB: 90, OTHER: 120})
    remote = _two_job_fleet()

    instance_time.attach(
        remote,
        resolve=lambda: _config(tmp_path),
        runner=_run_ledger(ledger),
        only=frozenset({OTHER, THIRD}),
    )

    assert ledger.reads == [OTHER]
    mine, theirs = remote["fleet"][1], remote["fleet"][0]
    assert mine["instance_time"]["estimated_instance_seconds"] == 120
    assert "instance_time" not in theirs  # its block is not this invocation's
    rollup = remote["instance_time"]
    assert [job["status"] for job in rollup["jobs"]] == ["unknown", "complete"]
    assert [job["reason"] for job in rollup["jobs"]] == ["job_not_followed", None]
    assert (rollup["status"], rollup["estimated_instance_seconds"]) == ("partial", None)
    assert (rollup["known_instance_seconds"], rollup["incomplete_jobs"]) == (120, 1)


def test_a_report_none_of_whose_jobs_was_followed_is_not_touched(tmp_path):
    """A replay: what the run recorded is what the report says, and the
    fleet's configuration is not even looked up."""
    ledger = _ledger(**{JOB: 90})
    remote = _two_job_fleet()
    remote["fleet"][0]["instance_time"] = {"status": "complete", "recorded": True}
    remote["instance_time"] = {"status": "partial", "recorded": True}
    before = copy.deepcopy(remote)

    def resolve():
        raise AssertionError("a replay resolved the fleet configuration")

    for only in (frozenset(), frozenset({THIRD})):
        instance_time.attach(
            remote, resolve=resolve, runner=_run_ledger(ledger), only=only
        )
        assert remote == before
    assert ledger.reads == []


def test_a_corner_grid_reads_the_jobs_of_its_own_dispatch_once(tmp_path, monkeypatch):
    ledger = _ledger(**{JOB: 90, OTHER: 120})
    monkeypatch.setattr(sb, "_run_subprocess", lambda argv, _: ledger.read(argv))
    monkeypatch.setattr(sb, "resolve_batch_config", lambda *a, **kw: _config(tmp_path))
    request = {"batch": {}}

    for dispatched, read in (
        ({"job_id": JOB, "state": "done"}, [JOB]),
        ({"fleet": [{"job_id": OTHER}, None, "lost"]}, [OTHER]),
        (None, []),
        ("not a block", []),
    ):
        ledger.reads.clear()
        instance_time.note_followed(dispatched)
        remote = _two_job_fleet()
        instance_time.attach_remote(remote, request, "batch")
        assert ledger.reads == read
        assert ("instance_time" in remote) is bool(read)
        # What an invocation followed is not carried into the next one.
        again = _two_job_fleet()
        instance_time.attach_remote(again, request, "batch")
        assert again == _two_job_fleet()

    instance_time.note_followed({"job_id": JOB})
    elsewhere = _two_job_fleet()
    instance_time.attach_remote(elsewhere, request, "remote")
    instance_time.attach_remote(elsewhere, request, "batch")
    assert elsewhere == _two_job_fleet() and ledger.reads == []


def test_an_interrupted_client_starts_no_read(tmp_path):
    ledger = _ledger(**{JOB: 90})
    remote = {**_two_job_fleet(), "interrupted": True}

    def resolve():
        raise AssertionError("an interrupted client resolved the fleet configuration")

    instance_time.attach(remote, resolve=resolve, runner=_run_ledger(ledger))

    assert ledger.reads == []
    for entry in remote["fleet"]:
        block = entry["instance_time"]
        assert (block["status"], block["reason"]) == ("unknown", "ledger_read_skipped")
    assert remote["instance_time"]["status"] == "unknown"


@pytest.mark.parametrize("backend", ["local", "local-parallel", "remote"])
def test_another_backends_report_is_not_touched(tmp_path, backend):
    """An SSH ``remote`` fleet has entries too; none is a batch job."""
    environment = {"remote": {"fleet": [{"job_id": JOB, "state": "done"}]}}
    before = copy.deepcopy(environment)

    report = {"environment": environment}
    request = {"batch": {"bucket": "b"}}
    assert instance_time.attached(report, request, backend) is report

    assert environment == before


def test_a_report_with_no_environment_is_returned_as_it_is():
    for report in ({"units": []}, {"units": [], "environment": None}):
        before = copy.deepcopy(report)
        assert instance_time.attached(report, {}, "batch") == before
