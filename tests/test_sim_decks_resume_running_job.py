"""``--resume`` of a ``batch`` deck list never pays for decks that a recorded
job may still be running (issue #10669). Every test counts the jobs the fake
fleet launched; no cloud call is made."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from helpers.batch_memory_fakes import stub_job_exists
from klayout_tools import cli, sim, sim_batch_async, sim_batch_fleet_status, sim_set
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_contract import BATCH_JOB_CANCELLED_CODE
from test_sim_decks import batch_deck_request, install_fake_batch, write_request
from test_sim_decks_batch_split import _MultiFleet, _staged_ids

IDS = ["d0", "d1", "d2", "d3"]
DONE = {"state": "done", "exit_code": "0"}


class _Fleet(_MultiFleet):
    """A job reports the state set for one of its decks in ``decks``, or for
    its id in ``jobs``; ``done`` otherwise. ``None`` is an unreadable status.
    It runs the files as they were at submit, kept under ``uploads``."""

    def __init__(self, uploads: Path) -> None:
        super().__init__(dict(DONE))
        self.uploads = uploads
        self.decks: dict[str, str | None] = {}
        self.jobs: dict[str, str | None] = {}
        self.launched: list[str] = []
        self.gone: set[str] = set()

    def submit(self, config, job_id, spec, *, staged_inputs_root=None, **kwargs):
        inputs = []
        for item in spec.inputs:
            if item.local_path is not None:
                copy = self.uploads / job_id / item.name
                copy.parent.mkdir(parents=True, exist_ok=True)
                source = item.local_path
                if staged_inputs_root is not None:  # what the real upload reads
                    source = os.path.join(staged_inputs_root, item.name)
                shutil.copyfile(source, copy)
                item = replace(item, local_path=str(copy))
            inputs.append(item)
        super().submit(config, job_id, replace(spec, inputs=tuple(inputs)), **kwargs)
        self.jobs[job_id] = "pending"

    def launch(self, config, job_id, *, on_phase=lambda state: None, **kwargs):
        on_phase("launching")
        self.jobs.pop(job_id, None)
        self.launched.append(job_id)

    def state(self, job_id: str) -> str | None:
        if job_id in self.jobs:
            return self.jobs[job_id]
        held = [i for i in _staged_ids(self.specs[job_id]) if i in self.decks]
        return self.decks[held[0]] if held else "done"

    def poll(self, config, job_id, **kwargs):
        state = self.state(job_id)
        if state == "interrupted":
            raise sb.BatchJobInterrupted("Spot reclaimed", interrupted_s=1.0)
        if state in (None, "running"):
            raise sb.BatchPollTimeout("gave up", last_state=state)
        if state == "done":
            return dict(DONE)
        return {"state": state, "exit_code": "1"}

    def collect(self, config, job_id, local_dir, **kwargs):
        if self.state(job_id) == "done":  # a failed job left no report
            super().collect(config, job_id, local_dir, **kwargs)

    def new_jobs(self) -> list[list[str]]:
        """The decks of every job launched since the last call."""
        jobs, self.launched = self.launched, []
        return sorted(_staged_ids(self.specs[job]) for job in jobs)


def install_fleet(monkeypatch, uploads: Path) -> _Fleet:
    fake = _Fleet(uploads)
    install_fake_batch(monkeypatch, fake)
    stub_job_exists(monkeypatch, lambda job: job in fake.specs and job not in fake.gone)
    # A reservation without a launch has no instance in the fleet inventory.
    monkeypatch.setattr(
        sim_batch_fleet_status, "read_fleet_inventory", lambda *a, **kw: {"jobs": []}
    )
    # bound at import by --submit-only
    monkeypatch.setattr(sim_batch_async, "submit_job", sb.submit_job)
    monkeypatch.setattr(sim_batch_async, "launch_single_job", sb.launch_job)
    return fake


@pytest.fixture
def fleet(monkeypatch, tmp_path_factory):
    return install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))


def _request(tmp_path: Path, *, poll_interval_s: float = 0.0, **batch) -> Path:
    """Four decks, one file each, that all ship with the job."""
    request = batch_deck_request(tmp_path)
    request["batch"].update(poll_interval_s=poll_interval_s, **batch)
    request["decks"] = []
    for i in IDS:
        (tmp_path / f"{i}.spice").write_text(f"* {i}\n")
        request["decks"].append({"id": i, "deck": f"{i}.spice"})
    return write_request(tmp_path, request)


def _run(path: Path, *, resume: bool = True, **kwargs) -> dict:
    return sim.run_sim(
        str(path),
        backend="batch",
        artifacts_dir=str(path.parent / "out"),
        resume=resume,
        **kwargs,
    )


def _run_set(path: Path, *, resume: bool = True, **kwargs) -> dict:
    (entry,) = sim_set.run_sim_set(
        [str(path)],
        outdir=str(path.parent / "set"),
        resume=resume,
        sleep=lambda _s: None,
        **kwargs,
    )["requests"]
    return json.loads(Path(entry["report"]).read_text())


def _statuses(report: dict) -> dict[str, str]:
    return {unit["id"]: unit["status"] for unit in report["units"]}


def _codes(report: dict) -> set[str]:
    return {d["code"] for u in report["units"] for d in u["diagnostics"]}


def _receipt(path: Path) -> dict:
    return json.loads((path.parent / "out" / sb.BATCH_RECEIPT_FILENAME).read_text())


def _map(path: Path) -> Path:
    return path.parent / "out" / sb.BATCH_SHARDS_FILENAME


def _deck_digests(path: Path) -> list[str]:
    return [
        hashlib.sha256((path.parent / f"{i}.spice").read_bytes()).hexdigest()
        for i in IDS
    ]


@pytest.mark.parametrize("run", [_run, _run_set], ids=["single", "batch-set"])
@pytest.mark.parametrize("state", ["running", None], ids=["running", "unreadable"])
@pytest.mark.parametrize(
    ("batch", "first"),
    [({}, [IDS]), ({"max_units_per_job": 2}, [IDS[:2], IDS[2:]])],
    ids=["one-job", "two-jobs"],
)
def test_resume_waits_for_the_running_job_and_then_collects_it(
    tmp_path, fleet, capsys, run, state, batch, first
):
    path = _request(tmp_path, **batch)
    fleet.decks = {"d3": state}
    run(path, resume=False)
    running = next(j for j in fleet.launched if "d3" in _staged_ids(fleet.specs[j]))
    assert fleet.new_jobs() == first
    capsys.readouterr()

    for _ in range(3):
        report = run(path)
        assert fleet.new_jobs() == []
        assert report["status"] == "error"
        assert _codes(report) == {"batch_poll_timeout"}
        assert running in capsys.readouterr().err

    fleet.decks = {}
    report = run(path)
    assert fleet.new_jobs() == []
    assert _statuses(report) == dict.fromkeys(IDS, "pass")
    assert report["environment"]["remote"]["job_id"] == running
    assert all(unit["resumed"] for unit in run(path)["units"])
    assert fleet.new_jobs() == []


@pytest.mark.parametrize("batch", [{}, {"max_units_per_job": 2}])
def test_a_job_that_failed_meanwhile_is_reported_then_submitted_once(
    tmp_path, fleet, batch
):
    path = _request(tmp_path, **batch)
    fleet.decks = {"d3": "running"}
    _run(path, resume=False)
    (held,) = [ids for ids in fleet.new_jobs() if "d3" in ids]
    fleet.decks = {"d3": "failed"}
    assert _codes(_run(path)) == {"batch_job_failed"}
    assert fleet.new_jobs() == []

    fleet.decks = {"d3": "running"}
    _run(path)
    assert fleet.new_jobs() == [held]
    _run(path)
    assert fleet.new_jobs() == []


def test_only_decks_without_a_job_are_submitted_beside_a_running_one(tmp_path, fleet):
    path = _request(tmp_path, max_units_per_job=1)
    fleet.decks = {"d1": "failed", "d2": "running", "d3": None}
    _run(path, resume=False)
    # The four jobs launch in parallel, so ``launched`` is in no fixed order.
    by_deck = {_staged_ids(fleet.specs[j])[0]: j for j in fleet.launched}
    assert sorted(by_deck) == IDS
    fleet.new_jobs()

    fleet.decks = {"d2": "running", "d3": None}
    report = _run(path)
    assert fleet.new_jobs() == [["d1"]]
    assert _statuses(report) == {
        "d0": "pass",
        "d1": "pass",
        "d2": "error",
        "d3": "error",
    }
    # The new map still lists the running jobs, so --attach finds them too.
    recorded = {s["job_id"] for s in json.loads(_map(path).read_text())["shards"]}
    assert recorded > {by_deck["d2"], by_deck["d3"]}
    fleet.decks = {}
    attached = _run(path, resume=False, attach_job_id=str(_map(path)))
    assert _statuses(attached) == dict.fromkeys(["d1", "d2", "d3"], "pass")
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == []


def test_an_edited_deck_is_submitted_and_the_others_stay_with_their_job(
    tmp_path, fleet
):
    path = _request(tmp_path)
    fleet.decks = {"d0": "running"}
    _run(path, resume=False)
    fleet.new_jobs()

    (tmp_path / "d3.spice").write_text("* d3, edited\n* stub-emit-stderr: 1\n")
    report = _run(path)
    assert fleet.new_jobs() == [["d3"]]
    assert _statuses(report) == {**dict.fromkeys(IDS[:3], "error"), "d3": "pass"}

    fleet.decks = {}
    attached = _run(path, resume=False, attach_job_id=str(_map(path)))
    assert [u["id"] for u in attached["units"]] == IDS
    for collected in (attached, _run(path)):
        assert _statuses(collected) == dict.fromkeys(IDS, "pass")
        assert [u["deck_sha256"] for u in collected["units"]] == _deck_digests(path)
    assert fleet.new_jobs() == []


@pytest.mark.parametrize("end", ["cancelled", "interrupted", "gone"])
def test_a_job_that_will_not_return_its_decks_is_replaced_once(
    tmp_path, fleet, capsys, end
):
    """An ``interrupted`` job keeps its documented recovery: ``--resume``
    submits a replacement, once, because the replacement is recorded."""
    path = _request(tmp_path)
    fleet.decks = {"d0": "running"}
    _run(path, resume=False)
    (first,) = fleet.launched
    fleet.new_jobs()
    if end == "gone":
        fleet.jobs[first] = None
        fleet.gone.add(first)
    else:
        fleet.jobs[first] = end

    _run(path)
    assert fleet.new_jobs() == [IDS]
    assert (f"{first} is still interrupted" in capsys.readouterr().err) == (
        end == "interrupted"
    )
    _run(path)
    assert fleet.new_jobs() == []


def test_retry_interrupted_still_replaces_the_reclaimed_job(tmp_path, fleet):
    path = _request(tmp_path)
    fleet.decks = {"d0": "interrupted"}
    _run_set(path, resume=False, retry_interrupted=2)
    assert fleet.new_jobs() == [IDS] * 3


@pytest.mark.parametrize("cap", [None, 2])
def test_resume_follows_jobs_of_a_submit_only_run(tmp_path, fleet, cap):
    path = _request(tmp_path, **({"max_units_per_job": cap} if cap else {}))
    _run(path, resume=False, submit_only=True)
    assert len(fleet.new_jobs()) == (1 if cap is None else 2)
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == []


@pytest.mark.parametrize("submit_only", [False, True])
def test_a_refused_launch_is_not_mistaken_for_a_running_job(
    tmp_path, fleet, monkeypatch, submit_only
):
    path = _request(tmp_path)

    def refuse(config, job_id, *, on_phase, **kwargs):
        on_phase("launching")
        on_phase("launch_refused")
        raise sb.BatchError("full", code=sb.BATCH_NO_CAPACITY_CODE)

    with monkeypatch.context() as full:
        full.setattr(sb, "launch_job", refuse)
        full.setattr(sim_batch_async, "launch_single_job", refuse)
        with pytest.raises(sim.SimError):
            _run(path, resume=False, submit_only=submit_only)
    receipt = _receipt(path)
    assert receipt["launch_state"] == "submitted"
    assert ("launch_refusal" in receipt) is submit_only
    _run(path)
    assert fleet.new_jobs() == [IDS]


def test_an_unknown_launch_outcome_is_waited_out_once(tmp_path, fleet, monkeypatch):
    """Ctrl-C stopped the launch command. The job may be booting, so it is
    waited for; one that published nothing for as long as a poll waits is
    submitted again."""
    path = _request(tmp_path)

    def die(config, job_id, *, on_phase, **kwargs):
        on_phase("launching")
        on_phase("launch_ended")  # as launch_job does when it catches Ctrl-C
        raise KeyboardInterrupt

    with monkeypatch.context() as killed:
        killed.setattr(sb, "launch_job", die)
        with pytest.raises(KeyboardInterrupt):
            _run(path, resume=False)
    receipt = _receipt(path)
    assert receipt["launch_state"] == "launching"
    fleet.jobs[receipt["job_id"]] = None
    _run(path)
    assert fleet.new_jobs() == []

    receipt["launch_started_at"] = "2026-01-01T00:00:00+00:00"
    (tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))
    head = {"found": {}, "missing": None}
    monkeypatch.setattr(
        sim_batch_async, "_job_head", lambda c, j, r, name: head["found"]
    )
    _run(path)
    assert fleet.new_jobs() == []
    monkeypatch.setattr(
        sim_batch_async, "_job_head", lambda c, j, r, name: head["missing"]
    )
    _run(path)
    assert fleet.new_jobs() == [IDS]


def test_nothing_is_submitted_when_a_job_cannot_be_looked_up(
    tmp_path, fleet, monkeypatch
):
    path = _request(tmp_path)
    fleet.decks = {"d0": None}
    _run(path, resume=False)
    (first,) = fleet.launched
    fleet.new_jobs()

    def offline(job_id):
        raise sb.BatchError("no credentials", code="batch_launch_credentials")

    stub_job_exists(monkeypatch, offline)
    with pytest.raises(sim.SimError, match=first) as err:
        _run(path)
    assert err.value.code == "batch_launch_credentials"
    assert fleet.new_jobs() == []


def test_an_unreadable_shard_map_refuses_the_resume(tmp_path, fleet):
    path = _request(tmp_path, max_units_per_job=2)
    fleet.decks = {"d3": "running"}
    _run(path, resume=False)
    fleet.new_jobs()
    _map(path).write_text("{")
    with pytest.raises(sim.SimError, match="is unreadable") as err:
        _run(path)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert fleet.new_jobs() == []


@pytest.mark.parametrize("changed", [False, True])
def test_a_map_from_before_the_deck_digests_counts_whatever_the_request_hash(
    tmp_path, fleet, changed
):
    """Older maps say ``collected`` for a job the client only stopped polling."""
    path = _request(tmp_path, max_units_per_job=2)
    fleet.decks = {"d3": "running"}
    _run(path, resume=False)
    fleet.new_jobs()
    document = json.loads(_map(path).read_text())
    assert [s["state"] for s in document["shards"]] == ["collected", "launched"]
    for shard in document["shards"]:
        del shard["deck_inputs"]
        shard["state"] = "collected"
    if changed:
        document["request_sha256"] = "0" * 64
    _map(path).write_text(json.dumps(document))
    _run(path)
    assert fleet.new_jobs() == []  # the uploaded inputs decide


@pytest.mark.parametrize("changed", [False, True])
def test_a_receipt_from_before_the_deck_digests_counts_whatever_the_request_hash(
    tmp_path, fleet, changed
):
    path = _request(tmp_path)
    fleet.decks = {"d3": "running"}
    _run(path, resume=False, submit_only=True)
    fleet.new_jobs()
    receipt = _receipt(path)
    del receipt["deck_inputs"]
    if changed:
        receipt["request_sha256"] = "0" * 64
    (tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))
    _run(path)
    assert fleet.new_jobs() == []  # the uploaded inputs decide


def test_a_failure_collected_by_attach_is_not_collected_again(tmp_path, fleet):
    path = _request(tmp_path)
    fleet.decks = {"d0": "failed"}
    submitted = _run(path, resume=False, submit_only=True)
    fleet.new_jobs()
    report = _run(path, resume=False, attach_job_id=submitted["job_id"])
    assert _codes(report) == {"batch_job_failed"}
    fleet.decks = {}
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == [IDS]


def test_the_cli_output_directory_is_enough_to_resume_from(tmp_path, fleet, capsys):
    path = _request(tmp_path)
    argv = ["sim", str(path), "--backend", "batch", "-o", str(tmp_path / "out")]
    fleet.decks = {"d3": "running"}
    assert cli.main(argv) == 4
    (first,) = fleet.launched
    assert fleet.new_jobs() == [IDS]
    capsys.readouterr()
    assert cli.main([*argv, "--resume"]) == 4
    assert f"batch job {first} (state: running)" in capsys.readouterr().err
    fleet.decks = {}
    assert cli.main([*argv, "--resume"]) == 0
    assert fleet.new_jobs() == []


@pytest.mark.parametrize(
    "batch", [{}, {"max_units_per_job": 2}], ids=["one-job", "two-jobs"]
)
def test_a_job_cancelled_while_followed_keeps_its_client_timestamps(
    tmp_path, fleet, monkeypatch, batch
):
    """A resume submits and launches nothing for a recorded job, and its report
    still carries the client's timestamp fields (issue #10521)."""
    path = _request(tmp_path, **batch)
    fleet.decks = dict.fromkeys(("d0", "d3"), "running")
    _run(path, resume=False)
    fleet.new_jobs()

    def cancelled(*args, **kwargs):
        raise sb.BatchError("cancelled", code=BATCH_JOB_CANCELLED_CODE)

    monkeypatch.setattr(sb, "poll_status", cancelled)
    remote = _run(path)["environment"]["remote"]
    assert fleet.new_jobs() == []
    jobs = [shard["remote"] for shard in remote["shards"]] if batch else [remote]
    assert len(jobs) == (2 if batch else 1)
    for job in jobs:
        assert job["state"] == "cancelled"
        assert job["client_submitted_at"] is None
        assert job["client_launched_at"] is None
