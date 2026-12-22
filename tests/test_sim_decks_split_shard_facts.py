"""Each shard of a split deck list keeps its launch facts (issue #10200):
the capacity wait its submit observed -- source, attempts and seconds -- and
its own ceiling assessment, recorded in the shard map for a fresh client's
``--attach``; and a shard ``--collect-partial`` finds still unfinished reports
what its one status read gave of its job. The per-shard worker facts of two
collected one-deck jobs are
``test_sim_decks_split_submit_attach.py``; the fake fleet they share
(``_WorkerFleet``, ``_FACTS``) lives here because that file is at its
line ceiling.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from klayout_tools import _provenance
from klayout_tools import sim_batch as sb
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_decks import TestBatchAsync
from test_sim_decks_batch_split import _MultiFleet, _request, _run, _staged_ids
from test_sim_decks_split_capacity import _fleet
from test_sim_decks_split_submit import (
    _attach,
    _entries,
    _no_host_fleet_config,  # noqa: F401  (pytest fixture, requested by pytestmark)
)
from test_sim_decks_worker_env import _IMAGE_CAPTURE

pytestmark = pytest.mark.usefixtures("_no_host_fleet_config")

#: Status fields the two one-deck jobs are made to report differently.
_STATUS_FIELDS = (
    "instance_type",
    "lifecycle",
    "spot",
    "concurrency",
    "physical_cores",
    "elapsed_seconds",
)


def _capture(banner: str, cpu: str, stamp: str) -> dict:
    """A worker capture with its own engine banner, CPU model and PDK stamp."""
    capture = copy.deepcopy(_IMAGE_CAPTURE)
    capture["simulator"]["version_banner"] = banner
    capture["cpu_model"] = cpu
    capture["pdk"]["stamp_sha256"] = stamp
    return capture


def _runner(build: int) -> str:
    """A runner build of the client's own release: one the gate matches."""
    major, minor, patch, *_rest = _provenance.klt_version().split(".")
    return f"{major}.{minor}.{patch}.dev{build}"


#: What the two one-deck jobs report of their workers, by deck id.
_FACTS = {
    "d0": {
        "status": {
            "instance_type": "c7i.4xlarge",
            "lifecycle": "spot",
            "spot": True,
            "concurrency": 16,
            "physical_cores": 16,
            "elapsed_seconds": 20,
        },
        "runner": _runner(1),
        "capture": _capture(
            "ngspice-46 worker A", "Intel Xeon Platinum 8488C", "c" * 64
        ),
    },
    "d1": {
        "status": {
            "instance_type": "m7i.2xlarge",
            "lifecycle": "on-demand",
            "spot": False,
            "concurrency": 8,
            "physical_cores": 8,
            "elapsed_seconds": 21,
        },
        "runner": _runner(2),
        "capture": _capture("ngspice-47 worker B", "AMD EPYC 9R14", "d" * 64),
    },
}


class _WorkerFleet(_MultiFleet):
    """Answers each job by the deck it carries (``facts``, keyed by deck id):
    its status, and the runner identity and worker capture a real collection
    leaves beside the report. A status set under ``statuses`` for a job --
    an interrupted one, say -- wins over its facts."""

    def __init__(self, facts: dict[str, dict]) -> None:
        super().__init__()
        self.facts = facts

    def _fact(self, job_id: str) -> dict:
        return self.facts[_staged_ids(self.specs[job_id])[0]]

    def poll(self, config, job_id, **kwargs):
        if job_id in self.statuses:
            return dict(self.statuses[job_id])
        return {**self.status, **self._fact(job_id)["status"]}

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        fact = self._fact(job_id)
        for name, document in (
            (sb.BATCH_WORKER_ENVIRONMENT_FILENAME, fact["capture"]),
            (sb.BATCH_RUNNER_IDENTITY_FILENAME, {"runner_klt_version": fact["runner"]}),
        ):
            (Path(local_dir) / name).write_text(json.dumps(document))


def _install_workers(monkeypatch):
    """``_WorkerFleet`` behind the transport names; returns it and the log of
    transport calls (``submit``, ``launch``, ``poll``, ``collect``)."""
    fleet = _WorkerFleet(_FACTS)
    return fleet, TestBatchAsync.install(monkeypatch, fleet)


def _two_unit_request(tmp_path) -> dict:
    """Two decks, one job each, split by the request's own field."""
    return _request(tmp_path, count=2, max_units_per_job=1)


def _refuse_second_job_once(fleet):
    """A launcher's ``refuse``: the job carrying ``d1`` is refused its first
    launch; every other one launches at once."""

    def refuse(job, attempt):
        if _staged_ids(fleet.specs[job]) == ["d1"] and attempt == 1:
            return _NO_CAPACITY
        return None

    return refuse


def _as_written_before_launch_facts(path: Path) -> None:
    """Drop what a submit has recorded per shard only since #10200."""
    document = json.loads(path.read_text())
    for entry in document["shards"]:
        for key in ("capacity_wait", "job_ceiling"):
            entry.pop(key, None)
    path.write_text(json.dumps(document))


@pytest.mark.parametrize("asked", ["flag", "request"])
def test_a_fresh_attach_recovers_each_shards_launch_facts(tmp_path, monkeypatch, asked):
    """The map records what the submit saw of each launch (#10200): the
    wait -- its source, attempts and seconds -- and the slice's own ceiling
    assessment. The first slice launches at once; the second is refused once
    and launches after one 30 s backoff. The attach asks for no wait itself,
    and the receipt reported only the larger slice's ceiling."""
    fleet, clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_second_job_once(fleet)
    request = _two_unit_request(tmp_path)
    request["decks"][1]["timeout_s"] = 45  # the longer bound, so the larger slice
    overrides = {"capacity_wait_s": 600} if asked == "flag" else {}
    if asked == "request":
        request["batch"]["capacity_wait_s"] = 600
    submitted = _run(tmp_path, request, submit_only=True, **overrides)
    assert clock.now == 30.0

    report = _attach(tmp_path, request, submitted["manifest_path"])

    shards = report["environment"]["remote"]["shards"]
    first, second = (shard["remote"] for shard in shards)
    assert first["capacity_wait"] == {
        "requested_s": 600,
        "source": asked,
        "waited_s": 0.0,
        "attempts": 0,
    }
    assert second["capacity_wait"] == {
        "requested_s": 600,
        "source": asked,
        "waited_s": 30.0,
        "attempts": 1,
    }
    assert [shard["capacity_wait"] for shard in shards] == [
        first["capacity_wait"],
        second["capacity_wait"],
    ]
    assert first["job_ceiling"]["per_unit_timeout_s"] == 30
    assert second["job_ceiling"]["per_unit_timeout_s"] == 45
    assert second["job_ceiling"] == submitted["job_ceiling"]
    assert [shard["state"] for shard in shards] == ["collected", "collected"]


def test_an_older_map_still_attaches_with_its_launch_facts_unknown(
    tmp_path, monkeypatch
):
    """A map written before #10200 records no launch fact: it attaches as
    before, the wait stays unreported and the ceiling ``null``."""
    fleet, _clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_second_job_once(fleet)
    request = _two_unit_request(tmp_path)
    submitted = _run(tmp_path, request, submit_only=True, capacity_wait_s=600)
    path = Path(submitted["manifest_path"])
    for entry in _entries(tmp_path / "out"):
        assert set(entry) >= {"capacity_wait", "job_ceiling"}
    _as_written_before_launch_facts(path)

    report = _attach(tmp_path, request, path)

    remote = report["environment"]["remote"]
    assert [shard["state"] for shard in remote["shards"]] == ["collected"] * 2
    assert [unit["status"] for unit in report["units"]] == ["pass", "pass"]
    for shard in remote["shards"]:
        assert "capacity_wait" not in shard
        assert "capacity_wait" not in shard["remote"]
        assert shard["remote"]["job_ceiling"] is None
        assert shard["remote"]["instance_type"] is None  # this fleet reports none


def test_partial_attach_reports_an_interrupted_shard_from_its_status_read(
    tmp_path, monkeypatch
):
    """One shard ``done``, one still ``interrupted`` (#10200): the unfinished
    shard carries what the one status read that found it gave -- state,
    instance type, elapsed seconds -- and leaves what only the worker's
    artifacts can say unknown. It is not waited for, and its decks, the
    counts and the unfinished-shard diagnostics read as before."""
    fleet, calls = _install_workers(monkeypatch)
    request = _two_unit_request(tmp_path)
    request["batch"]["max_launch_attempts"] = 3
    submitted = _run(tmp_path, request, submit_only=True)
    done, interrupted = (shard["job_id"] for shard in submitted["shards"])
    fleet.statuses[done] = {"state": "done", "exit_code": "0", **_FACTS["d0"]["status"]}
    fleet.statuses[interrupted] = {
        "state": "interrupted",
        "instance_type": "m7i.2xlarge",
        "lifecycle": "spot",
        "elapsed_seconds": 21,
    }
    monkeypatch.setattr(
        sb, "_read_status", lambda config, job_id, runner: fleet.poll(config, job_id)
    )
    calls.clear()

    report = _attach(
        tmp_path, request, submitted["manifest_path"], collect_partial=True
    )

    assert calls.count("poll") == calls.count("collect") == 1
    assert [unit["id"] for unit in report["units"]] == ["d0", "d1"]
    assert [unit["status"] for unit in report["units"]] == ["pass", "error"]
    assert (report["unit_count"], report["passed"], report["errored"]) == (2, 1, 1)
    diagnostic = report["units"][1]["diagnostics"][0]
    assert diagnostic["code"] == "batch_shard_unfinished"
    assert f"remote job {interrupted} is interrupted" in diagnostic["message"]
    remote = report["environment"]["remote"]
    assert [shard["state"] for shard in remote["shards"]] == [
        "collected",
        "interrupted",
    ]
    assert remote["unfinished_shards"] == [
        {"index": 1, "job_id": interrupted, "state": "interrupted", "unit_ids": ["d1"]}
    ]
    assert remote["shards"][0]["remote"]["instance_type"] == "c7i.4xlarge"
    own = remote["shards"][1]["remote"]
    assert own["job_id"] == interrupted
    assert (own["state"], own["instance_type"], own["lifecycle"]) == (
        "interrupted",
        "m7i.2xlarge",
        "spot",
    )
    assert own["elapsed_seconds"] == 21
    assert own["error"] == diagnostic["message"]
    for field in ("spot", "exit_code", "concurrency", "physical_cores"):
        assert own[field] is None, field
    assert own["runner_klt_version"] is None
    assert own["runner_compatibility"] == "unknown"
    assert own["worker_environment"] is None
    assert own["runner_model_inputs"] is None
    # Its job.json was not read, so this client's launch selections are not
    # reported as the job's, nor as the run's.
    assert "max_launch_attempts" not in own and "capacity" not in own
    assert "max_launch_attempts" not in remote
    # The launch facts the map recorded reach the shard like any other's.
    assert "capacity_wait" not in own  # this fake launch observed no wait
    assert own["job_ceiling"]["per_unit_timeout_s"] == 30
    # No worker was collected, so the shard's stamps stay unknown.
    assert remote["shards"][1]["worker_pdk"] is None
    assert remote["shards"][1]["pdk_stamp_comparison"] is None
