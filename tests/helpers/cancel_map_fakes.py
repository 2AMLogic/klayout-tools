"""A fake fleet and hand-built shard maps for ``klt sim --cancel <map>`` tests
(issue #12375). Nothing calls the cloud."""

from __future__ import annotations

import json

from helpers.subprocess_fakes import fake_completed, job_id_of
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shards
from test_sim_batch import FAKE_BUCKET, _FakeRunner, _status
from test_sim_job_status_requestless import _requestless_batch_env

FLEET_ENV = f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"


def refused(sentence, returncode=1):
    return fake_completed(returncode=returncode, stderr=f"error: {sentence}")


class CancelFleet(_FakeRunner):
    """Answers ``cancel <job>`` from ``cancel_answers`` (a completed process, an
    exception to raise, or a callable), else accepts it; ``status.json`` reads
    answer ``states``. ``cancelled`` lists the jobs a cancel was sent for."""

    def __init__(self):
        super().__init__()
        self.cancel_answers: dict[str, object] = {}
        self.states: dict[str, str] = {}
        self.cancelled: list[str] = []

    def __call__(self, argv, timeout_s):
        if argv[1:2] == ["cancel"]:
            self.calls.append(list(argv))
            job = argv[2]
            self.cancelled.append(job)
            answer = self.cancel_answers.get(job)
            if answer is None:
                return fake_completed(f"cancelled job {job}: 1 instance(s)\n")
            if isinstance(answer, BaseException):
                raise answer
            return answer() if callable(answer) else answer
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            self.calls.append(list(argv))
            job = job_id_of(argv[-2])
            return fake_completed(_status(self.states.get(job, "running")))
        return super().__call__(argv, timeout_s)


def install(tmp_path, monkeypatch):
    """A :class:`CancelFleet` behind the transport, resolved request-lessly."""
    runner = CancelFleet()
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    _requestless_batch_env(tmp_path, monkeypatch)
    (tmp_path / "batch-fleet.env").write_text(FLEET_ENV)
    for name in (sb.PROFILE_ENV,):
        monkeypatch.delenv(name, raising=False)
    return runner


def destination():
    return {
        "jobs_prefix": "jobs",
        "region": "us-east-1",
        "profile": sb.DEFAULT_BATCH_PROFILE,
        "bucket_sha256": sim_batch_shards._canonical_sha256(FAKE_BUCKET),
    }


def row(index, job, state="launched", **extra):
    launched = "2026-12-31T00:00:00+00:00" if state == "launched" else None
    return {
        "index": index,
        "job_id": job,
        "units_sha256": "0" * 64,
        "state": state,
        "launched_at": launched,
        **extra,
    }


def write_map(tmp_path, rows, **header):
    """A corner shard map as klt writes one; ``header`` overrides its fields."""
    directory = tmp_path / "out"
    directory.mkdir(exist_ok=True)
    path = directory / sb.BATCH_SHARDS_FILENAME
    document = {
        "schema_version": 1,
        "fingerprint": "f" * 64,
        "hosts": len(rows),
        "shards": rows,
        **destination(),
        **header,
    }
    path.write_text(json.dumps(document))
    return path


def records(path):
    """Each row's recorded cancel outcome, by job id."""
    return {
        entry["job_id"]: entry["cancel"]["outcome"]
        for entry in json.loads(path.read_text())["shards"]
        if "cancel" in entry
    }
