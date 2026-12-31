"""A fake job bucket and launch script for the ``--submit-only`` tests of issue
#10745: it keeps each staged job's ``job.json`` body and object metadata, so a
test can stop the client at a named step and then ask what the fleet holds.
"""

from __future__ import annotations

import json
from pathlib import Path

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_submit_record as sbr
from test_sim_batch import (
    _batch_request,
    _config,
    _FakeRunner,
    _install_fake_batch_transport,
    _write_body,
    _write_request,
)
from test_sim_decks import batch_deck_request, write_request


class ClientStopped(BaseException):
    """The client going away mid-step (a kill, a caller's timeout): not an
    ``Exception``, so no handler in the submit path answers it."""


class FakeBucket(_FakeRunner):
    """Serves the submit path's ``aws`` and launch commands from memory."""

    def __init__(self) -> None:
        super().__init__()
        #: job id -> {"body": job.json, "metadata": its object metadata}
        self.jobs: dict[str, dict] = {}
        #: Answers for the next paid launches; an empty list means success.
        self.launches: list[object] = []
        #: ``inputs`` / ``job.json`` / ``launch``: stop the client there. The
        #: launch step stops with the job already staged.
        self.stop_at: str | None = None
        #: Called before each upload is applied.
        self.on_upload = lambda: None
        #: Called with the job id as each paid launch command arrives.
        self.on_launch = lambda job_id: None
        #: The ``status.json`` body of every job, or ``None`` before one exists.
        self.status: str | None = None
        #: The job id the last upload or launch named.
        self.touched_job: str | None = None
        #: The profile's ``output`` setting; ``--output`` overrides it.
        self.profile_output = "json"

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if "launch" in argv and "--apply" in argv:
            self.calls.append(list(argv))
            self.touched_job = argv[argv.index("--job") + 1]
            self.on_launch(self.touched_job)
            self._stop("launch")
            return self.launches.pop(0) if self.launches else fake_completed()
        if "cp" in argv:
            source, destination = argv[argv.index("cp") + 1 : argv.index("cp") + 3]
            if destination.startswith("s3://"):
                self.calls.append(list(argv))
                return self._upload(argv, source, destination)
            if source.endswith("/status.json"):
                self.calls.append(list(argv))
                return self._read_status()
        if "head-object" in argv:
            self.calls.append(list(argv))
            return self._head(argv)
        return super().__call__(argv, timeout_s)

    def _stop(self, step: str) -> None:
        if self.stop_at == step:
            raise ClientStopped

    def _upload(self, argv: list[str], source: str, destination: str) -> object:
        self.on_upload()
        job_id, name = destination.split("/")[-2:]
        self.touched_job = job_id
        self._stop(name)
        if name == "job.json":
            metadata = {}
            if "--metadata" in argv:
                # One `--metadata`, comma-separated pairs, as the CLI writes it.
                pairs = argv[argv.index("--metadata") + 1]
                metadata = dict(pair.split("=", 1) for pair in pairs.split(","))
            body = json.loads(Path(source).read_text())
            self.jobs[job_id] = {"body": body, "metadata": metadata}
        return fake_completed()

    def _read_status(self) -> object:
        if self.status is None:
            return fake_completed("", returncode=1, stderr="An error occurred (404)")
        return fake_completed(self.status)

    def _head(self, argv: list[str]) -> object:
        for key, queued in self._queue.items():
            if key == "head-object" and queued:
                return queued.pop(0)
        job = self.jobs.get(argv[argv.index("--key") + 1].split("/")[-2])
        if job is None:
            return fake_completed("", returncode=254, stderr="Not Found")
        output = self.profile_output
        if "--output" in argv:
            output = argv[argv.index("--output") + 1]
        if output == "text":
            pairs = "".join(f"METADATA\t{v}\n" for v in job["metadata"].values())
            return fake_completed(f"42\tbinary/octet-stream\n{pairs}")
        return fake_completed(json.dumps({"Metadata": job["metadata"]}))


def install(monkeypatch, bucket: _FakeRunner) -> _FakeRunner:
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _install_fake_batch_transport(monkeypatch, runner=bucket)
    return bucket


def no_capacity() -> object:
    """The launch script's answer to a Spot shortage."""
    return fake_completed(
        "", returncode=75, stderr="launch refused: no Spot capacity right now"
    )


def corner_case(tmp_path: Path, **overrides) -> Path:
    _write_body(tmp_path)
    return _write_request(tmp_path, _batch_request(tmp_path, **overrides))


def deck_case(tmp_path: Path, **overrides) -> Path:
    return write_request(tmp_path, batch_deck_request(tmp_path, **overrides))


#: The two request forms that submit a single job.
CASES = [corner_case, deck_case]


def fix_job_id(monkeypatch, job_id: str) -> None:
    """Corners import the generator directly. Decks call it on sim_batch."""
    monkeypatch.setattr(sba, "new_job_id", lambda: job_id)
    monkeypatch.setattr(sb, "new_job_id", lambda: job_id)


def submit_prepared(
    tmp_path: Path, token: str | None = None, *, job_id: str | None = None
) -> dict:
    """The boundary both forms share, called with an already-built job spec."""
    return sba.launch_prepared_job(
        receipt_identity={
            "request_sha256": sba.request_sha256(_batch_request(tmp_path))
        },
        config=_config(tmp_path),
        spec=sb.BatchJobSpec(cmd="true"),
        job_id=job_id,
        unit_count=1,
        job_ceiling=None,
        artifacts_dir=str(tmp_path / "out"),
        submit_token=token,
    )


def records(outdir: Path) -> list[dict]:
    """Every submit record under ``outdir``, by file name."""
    paths = sorted(Path(outdir).glob(sbr.record_filename("*")))
    return [json.loads(path.read_text()) for path in paths if path.is_file()]
