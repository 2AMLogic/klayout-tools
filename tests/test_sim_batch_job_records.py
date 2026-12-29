"""One reading rule for the job records of a batch report's ``environment.remote``
(issue #11403), applied to the shapes the client really writes.

A corner-grid ``batch`` report is shaped two ways: unsplit, ``environment.remote``
*is* the job record; split, it is a run-level object whose records are
``fleet[]``. ``job_records`` finds them in both, and a verifier written against
it must never read a ``null`` slot, a record without a closure basis, or a
report with no record as verified. That verdict is about the staged inputs
only, not an include the worker reads for itself. The single-job and split
reports here come off ``sim.run_sim`` end to end against the faked S3
transport; the all-covered resume goes through the writer ``run_sim`` hands its
(empty) harvest to.
"""

from __future__ import annotations

import pytest

from helpers.sim_include_digest import _SHA_B, _target
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_features as sbf
from klayout_tools import sim_batch_fleet_rollups as rollups
from klayout_tools import sim_batch_history as history
from test_sim_batch_fleet_rollups import _split_rollup_report
from test_sim_batch_include_digest import _batch_report
from test_sim_batch_include_digest import pdk as pdk
from test_sim_batch_receipt_unverifiable import _submit_worker_deck, _worker_deck
from test_sim_batch_shard_attach import (
    _attach_shards,
    _split_runner,
    _states,
    _submit_shards,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

#: The only two values of ``netlist_closure_verified_by`` that vouch for a job.
BASES = ("worker", "receipt")


def _staged_inputs_verified(remote) -> bool:
    """The verifier ``docs/cli/sim.md`` prescribes, written once against the
    rule: at least one job record, and every one bound its staged inputs. It
    says nothing about an include the worker reads for itself."""
    records = rollups.job_records(remote)
    return bool(records) and all(
        isinstance(record, dict) and record.get("netlist_closure_verified_by") in BASES
        for record in records
    )


def test_single_job_report_is_its_one_job_record(pdk, tmp_path, monkeypatch):
    """The unsplit shape: no ``fleet``; the block itself is the record, and
    the rule yields that very object, so its own ``netlist_closure_verified_by``
    is what a verifier reads."""
    report = _batch_report(pdk, tmp_path, monkeypatch, _target(runner_sha256=_SHA_B))

    remote = report["environment"]["remote"]
    assert "fleet" not in remote
    records = rollups.job_records(remote)
    assert len(records) == 1 and records[0] is remote
    assert remote["job_id"].startswith("klt-sim-")
    assert _staged_inputs_verified(remote) is True


@pytest.mark.parametrize("hosts", [1, 2], ids=["single-job", "split"])
def test_a_verified_run_reads_as_verified_in_either_shape(
    pdk, tmp_path, monkeypatch, hosts
):
    """The same check, unchanged, on both shapes of one request whose every
    job's runner reported the include closure it ran."""
    report = _batch_report(
        pdk, tmp_path, monkeypatch, _target(runner_sha256=_SHA_B), hosts=hosts
    )

    remote = report["environment"]["remote"]
    records = rollups.job_records(remote)
    assert len(records) == hosts
    assert [record["netlist_closure_verified_by"] for record in records] == [
        "worker"
    ] * hosts
    assert _staged_inputs_verified(remote) is True


@pytest.mark.parametrize("via", ["hosts", "max_units_per_job"])
def test_split_report_yields_every_job_whichever_way_it_was_split(
    tmp_path, monkeypatch, via
):
    """The split shape: both entry points to it, an explicit `remote.hosts`
    and a `batch.max_units_per_job` split, give every shard's record in shard
    order, and the block itself is not a job."""
    _, remote = _split_rollup_report(tmp_path, monkeypatch, via=via)

    fleet = remote["fleet"]
    assert len(fleet) == 2 and all(isinstance(entry, dict) for entry in fleet)
    records = rollups.job_records(remote)
    assert records == fleet
    assert all(mine is theirs for mine, theirs in zip(records, fleet, strict=True))
    # A run-level block names its jobs only through the roll-up and `fleet[]`.
    assert "job_id" not in remote and "state" not in remote
    assert remote["job_ids"] == [entry["job_id"] for entry in fleet]


def test_a_null_slot_cannot_read_as_verified(tmp_path, monkeypatch):
    """A shard that never returned leaves a ``null`` slot at its index. The
    rule keeps it, so a verifier sees a shard nobody vouched for -- even when
    its sibling is verified, and even though the ``job_ids`` roll-up, which
    omits the slot, reads as one clean job."""
    report, remote = _split_rollup_report(tmp_path, monkeypatch, lost_shard=1)

    fleet = remote["fleet"]
    assert fleet[1] is None
    records = rollups.job_records(remote)
    assert len(records) == 2 and records[0] is fleet[0] and records[1] is None
    assert remote["job_ids"] == [fleet[0]["job_id"]]
    assert any(
        diagnostic["code"] == "lost_shard"
        for corner in report["corners"]
        for diagnostic in corner["diagnostics"]
    )

    verified_sibling = {
        **remote,
        "fleet": [{**fleet[0], "netlist_closure_verified_by": "worker"}, None],
    }
    assert _staged_inputs_verified(verified_sibling) is False
    # Control: the same block with that shard's record in place verifies.
    present = verified_sibling["fleet"][0]
    both_present = {**verified_sibling, "fleet": [present, dict(present)]}
    assert _staged_inputs_verified(both_present) is True


def test_a_checkpoint_only_resume_reports_no_job_record(tmp_path):
    """An all-covered ``--resume`` restores every unit from ``checkpoint.json``,
    harvests nothing and dispatches nothing, so ``run_sim`` hands ``None`` to
    ``sim_batch_history.finish``: the block carries ``run`` and no ``fleet``,
    and names no job. A complete run is still not a verified one."""
    root = str(tmp_path)
    corners = [{"status": "pass", "diagnostics": []} for _ in range(4)]
    job = {"job_id": "klt-sim-first", "state": "done"}
    # Round one: a two-shard run that lost its second shard.
    first = history.begin(root, "fp", {}, 2, False, False, None)
    partial = history.finish(first, {"fleet": [job, None]}, corners[:1], 4)
    assert partial["run"]["complete"] is False

    resumed = history.begin(root, "fp", {}, 2, True, True, None)
    remote = history.finish(resumed, None, corners, 4)
    sbf.finalize_batch_remote({"remote": remote}, "batch")

    assert remote["run"]["rounds"] == 2 and remote["run"]["complete"] is True
    assert "fleet" not in remote
    assert "job_id" not in remote and "state" not in remote
    assert remote["models_lib_comparison"]["status"] == "not_comparable"
    assert rollups.job_records(remote) == []
    assert _staged_inputs_verified(remote) is False


@pytest.mark.parametrize(
    "remote,expected",
    [
        (None, []),
        ("klt-sim-x", []),
        ({}, []),
        ({"run": {"complete": True}}, []),
        ({"job_id": None, "state": None}, []),
        ({"job_id": ""}, []),
        ({"job_id": 7}, []),
        (
            {
                "provider": "aws-batch-fleet",
                "split": True,
                "shards": [{"index": 0, "job_id": "klt-sim-a", "remote": {}}],
            },
            [],
        ),
        ({"fleet": "garbage"}, []),
        ({"fleet": []}, []),
        ({"fleet": [None]}, [None]),
        ({"fleet": [None, {"job_id": "klt-sim-b"}]}, [None, {"job_id": "klt-sim-b"}]),
        (
            {"fleet": [{"job_id": "klt-sim-a"}, "corrupt", 7, []]},
            [{"job_id": "klt-sim-a"}, None, None, None],
        ),
        ({"job_id": "klt-sim-a"}, [{"job_id": "klt-sim-a"}]),
    ],
    ids=[
        "absent",
        "not-an-object",
        "empty",
        "checkpoint-only-resume",
        "null-job-id",
        "blank-job-id",
        "non-string-job-id",
        "deck-list-split",
        "malformed-fleet",
        "no-shard-returned",
        "null-slot-kept",
        "positional",
        "non-object-member",
        "one-job",
    ],
)
def test_job_records_by_shape(remote, expected):
    assert rollups.job_records(remote) == expected


@pytest.mark.parametrize(
    "remote",
    [
        None,
        {},
        {"job_id": "klt-sim-a"},
        {"job_id": "klt-sim-a", "netlist_closure_verified_by": None},
        {"job_id": "klt-sim-a", "netlist_closure_verified_by": "client"},
        {
            "fleet": [
                {"job_id": "klt-sim-a", "netlist_closure_verified_by": "worker"},
                {},
            ]
        },
        {
            "fleet": [
                {"job_id": "klt-sim-a", "netlist_closure_verified_by": "worker"},
                "corrupt",
            ]
        },
    ],
    ids=[
        "absent",
        "no-record",
        "basis-absent",
        "basis-null",
        "basis-unknown",
        "one-record-unverified",
        "one-member-corrupt",
    ],
)
def test_nothing_checked_never_reads_as_verified(remote):
    """A record without a basis is not a verified one, whatever else the
    block says, and so is a fleet with one unverified member."""
    assert _staged_inputs_verified(remote) is False


def test_a_worker_basis_vouches_for_the_staged_inputs_only(tmp_path, monkeypatch):
    """Submit-only then ``--attach`` of a deck with a worker-read include: the
    record is ``worker``-verified and still names that include as unverified,
    so the basis alone cannot be read as covering the whole closure."""
    runner, path, artifacts, target = _worker_deck(tmp_path, monkeypatch, "env_var")
    job_id = _submit_worker_deck(runner, path, artifacts, target, "env_var")

    report = sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=job_id)

    remote = report["environment"]["remote"]
    (record,) = rollups.job_records(remote)
    assert record["netlist_closure_verified_by"] == "worker"
    assert record["netlist_closure_unverified"] == [
        {"target": target, "unhashed_reason": "env_var"}
    ]
    assert _staged_inputs_verified(remote) is True
    unhashed = [
        entry["target"]
        for entry in report["environment"]["netlist_closure"]
        if entry["sha256"] is None
    ]
    assert unhashed == [target]


def test_a_collection_with_no_finished_shard_has_no_job_record(tmp_path, monkeypatch):
    """``--collect-partial`` with every shard still running: the jobs were
    launched on workers, but there is no ``fleet`` and so no record."""
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    _states(monkeypatch, {shard["job_id"]: "running" for shard in payload["shards"]})
    assert len(runner.argvs_matching("launch")) == 3

    _, _, remote = _attach_shards(
        tmp_path, request, payload["manifest_path"], collect_partial=True
    )

    assert [u["state"] for u in remote["unfinished_shards"]] == ["running"] * 3
    assert "fleet" not in remote
    assert rollups.job_records(remote) == []
    assert _staged_inputs_verified(remote) is False


def test_the_rule_returns_a_new_list_of_the_report_s_own_blocks():
    remote = {"fleet": [{"job_id": "klt-sim-a"}, None]}
    records = rollups.job_records(remote)
    records.append({"job_id": "klt-sim-b"})
    assert remote["fleet"] == [{"job_id": "klt-sim-a"}, None]
    assert rollups.job_records(remote)[0] is remote["fleet"][0]
