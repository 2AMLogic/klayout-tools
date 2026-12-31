"""A Monte Carlo campaign as a client before #8390 left it (issue #11555):
the fixture of ``test_sim_batch_legacy_fingerprint`` and
``test_sim_batch_legacy_attach``.

The old client is simulated by computing the fingerprint under the
pre-#8390 scheme and dropping the keys it did not write. The campaign is the
issue's own shape: a ``--submit-only`` map naming its request, some units in
its checkpoint, finished shards not yet collected and one failed shard.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim, sim_batch_shards, sim_checkpoint
from klayout_tools import sim_batch as sb
from klayout_tools.sim_checkpoint_file import FINGERPRINT_SCHEME_KEY, INIT_KEYED
from test_sim_batch import (
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _sim_report,
    _status,
)
from test_sim_batch_complete_resume import _mc_request

#: Shards (five units each) by what the campaign did with them.
CHECKPOINTED = (3, 4, 5)  # collected into the checkpoint by an earlier session
RETAINED = (0, 1)  # finished on the fleet, never collected
FAILED = (2,)  # its job failed; the units need execution


class Fleet:
    """The intercepted transport: every uploaded shard gets a report whose
    corners carry the sample index and the seeds each unit was drawn with, as
    the pinned runner reports them. ``states`` pins a job's ``status.json``
    (``failed`` exits 1 and keeps no outputs); ``fail_uploads`` names upload
    ordinals whose job fails; ``mutate`` edits one corner's report."""

    def __init__(self, monkeypatch, *, mutate=None):
        self.runner = _FakeRunner()
        self.runner.default = fake_completed(_status("done"))
        _install_fake_batch_transport(monkeypatch, runner=self.runner)
        self.transport = sb._run_subprocess
        self.mutate = mutate
        self.states: dict[str, str] = {}
        self.fail_uploads: set[int] = set()
        self.reports: dict[str, dict] = {}
        self.uploads: list[dict] = []
        monkeypatch.setattr(sb, "_run_subprocess", self)

    def __call__(self, argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job = captured
            points = sim._corner_points_from_wire(document["_explicit_points"])
            self.uploads.append({"job_id": job, "ids": [p.corner_id for p in points]})
            self.reports[job] = self._report(points)
            self.runner.outputs_by_job[job] = {
                "report.json": json.dumps(self.reports[job])
            }
            if len(self.uploads) in self.fail_uploads:
                self.fail(job)
        joined = " ".join(argv)
        if joined.endswith("status.json -"):
            for job, state in self.states.items():
                if job in joined:
                    failed = {"exit_code": "1"} if state == "failed" else {}
                    return fake_completed(_status(state, **failed))
        return self.transport(argv, timeout_s)

    def fail(self, job):
        self.states[job] = "failed"
        self.runner.outputs_by_job.pop(job, None)

    def _report(self, points):
        report = json.loads(_sim_report([p.corner_id for p in points]))
        for corner, point in zip(report["corners"], points, strict=True):
            corner["monte_carlo"] = {
                "sample_index": point.sample_index,
                "seed": point.mc_seed["rndseed"],
                "process_seed": point.mc_seed["process_seed"],
                "mismatch_seed": point.mc_seed["mismatch_seed"],
            }
            corner["measurements"] = [
                dict(name="vout", value=1.0, margin=None, status="pass")
            ]
            if self.mutate is not None:
                self.mutate(corner, point)
        return report

    def launches(self) -> int:
        return len(_launches(self.runner))

    def uploaded_ids(self) -> list[str]:
        return [unit for upload in self.uploads for unit in upload["ids"]]


@contextlib.contextmanager
def as_before_8390(monkeypatch):
    """Fingerprint as a client before #8390 did: no drawn seeds keyed."""
    from klayout_tools.sim_checkpoint_file import LEGACY_FINGERPRINT_SCHEME

    current = sim_checkpoint._checkpoint_fingerprint
    with monkeypatch.context() as patched:
        patched.setattr(
            sim_checkpoint,
            "_checkpoint_fingerprint",
            lambda **inputs: current(
                **{**inputs, "fingerprint_scheme": LEGACY_FINGERPRINT_SCHEME}
            ),
        )
        yield


@contextlib.contextmanager
def _uncapped(path):
    """Lift ``batch.max_concurrent_jobs`` for the old client's submit: a
    ``--submit-only`` client now refuses a cap below its shard count (#11253).
    The cap is a submission-only field, so restoring it keeps the request's
    digest and the later runs collect one job at a time."""
    request = Path(path)
    capped = request.read_text()
    document = json.loads(capped)
    del document["batch"]["max_concurrent_jobs"]
    request.write_text(json.dumps(document))
    try:
        yield
    finally:
        request.write_text(capped)


def units(campaign, shards) -> list[str]:
    return [unit for shard in shards for unit in campaign.units[shard]]


def legacy_campaign(
    tmp_path,
    monkeypatch,
    *,
    artifacts=None,
    mutate=None,
    prepare=None,
    checkpointed=CHECKPOINTED,
    attributed=False,
    blocking=False,
):
    """The campaign an older client left under ``artifacts`` (30 Monte Carlo
    samples in six five-unit shards). Its map carries the pre-#8390
    fingerprint and names its request; its checkpoint holds three shards'
    units; two finished shards were never collected; one shard failed.
    ``prepare`` may rewrite the deck before the old client submits it.
    ``attributed`` records the request's digest in the checkpoint; a client of
    that age wrote none. With ``blocking`` the old client ran and collected the
    fleet, leaving a shard map without either kind of request digest."""
    fleet = Fleet(monkeypatch, mutate=mutate)
    path = _mc_request(tmp_path)
    if prepare is not None:
        prepare(tmp_path)
    artifacts = artifacts or tmp_path / "artifacts"
    with as_before_8390(monkeypatch):
        if blocking:
            fleet.fail_uploads = {index + 1 for index in FAILED}
            sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
            fleet.fail_uploads.clear()
        else:
            with _uncapped(path):
                sim.run_sim(path, artifacts_dir=str(artifacts), submit_only=True)
    map_path = artifacts / sb.BATCH_SHARDS_FILENAME
    document = json.loads(map_path.read_text())
    del document[FINGERPRINT_SCHEME_KEY]  # never written before #11555
    if blocking:
        del document[INIT_KEYED], document["dispatch_request_sha256"]
    map_path.write_text(json.dumps(document))
    jobs = {entry["index"]: entry["job_id"] for entry in document["shards"]}
    checkpoint_path = artifacts / "checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(
            {
                "fingerprint": document["fingerprint"],
                "engine_version": "46",
                "completed": {
                    corner["corner_id"]: corner
                    for shard in checkpointed
                    for corner in fleet.reports[jobs[shard]]["corners"]
                },
            }
        )
    )
    if attributed:
        saved = json.loads(checkpoint_path.read_text())
        with open(path, encoding="utf-8") as handle:
            request = json.load(handle)
        saved["request_sha256"] = sim_batch_shards.resume_request_sha256(request)
        checkpoint_path.write_text(json.dumps(saved))
    for shard in FAILED:
        fleet.fail(jobs[shard])
    fleet.uploads.clear()
    fleet.runner.calls.clear()
    campaign = SimpleNamespace(
        fleet=fleet,
        path=path,
        artifacts=artifacts,
        map_path=map_path,
        checkpoint_path=checkpoint_path,
        stored=document["fingerprint"],
        jobs=jobs,
        units={
            i: [c["corner_id"] for c in fleet.reports[job]["corners"]]
            for i, job in jobs.items()
        },
        run=lambda **kw: sim.run_sim(path, artifacts_dir=str(artifacts), **kw),
        read_map=lambda: json.loads(map_path.read_text()),
    )
    campaign.current_fingerprint = lambda: current_fingerprint(campaign)
    return campaign


def current_fingerprint(campaign) -> str:
    """What this client fingerprints the request as: a fresh submit-only
    map's, written into another directory."""
    other = campaign.artifacts.parent / "current"
    with _uncapped(campaign.path):
        sim.run_sim(campaign.path, artifacts_dir=str(other), submit_only=True)
    campaign.fleet.uploads.clear()
    campaign.fleet.runner.calls.clear()
    return json.loads((other / sb.BATCH_SHARDS_FILENAME).read_text())["fingerprint"]


def all_units(campaign) -> list[str]:
    return sorted(units(campaign, range(len(campaign.jobs))))


def passed(report) -> list[str]:
    return sorted(c["corner_id"] for c in report["corners"] if c["status"] == "pass")


def bytes_of(campaign):
    return campaign.map_path.read_bytes(), campaign.checkpoint_path.read_bytes()
