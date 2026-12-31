"""Stage batch inputs and publish the worker contract and its object metadata."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Iterator
from functools import partial
from typing import TYPE_CHECKING, Any

from . import (
    remote_transport,
    sim_batch_ledger,
    sim_batch_observer,
    sim_batch_transport,
    sim_batch_upload_failure,
)
from .sim_batch_contract import (
    _BATCH_AWS_TIMEOUT_S,
    _BATCH_INPUTS_TIMEOUT_S,
    BatchError,
)
from .sim_batch_contract_spec import BatchJobSpec
from .sim_batch_job_identity import job_metadata, metadata_args
from .sim_errors import SimError
from .sim_report_destination import enable_error_report

if TYPE_CHECKING:
    from .sim_batch import BatchConfig


@contextlib.contextmanager
def staged_job(
    spec: BatchJobSpec, artifacts_dir: str | None, points: list[Any]
) -> Iterator[dict[str, Any]]:
    """Make a one-job submit's upload copy and yield the upload arguments of
    ``launch_prepared_job``. The completed run is discarded by its
    ``before_upload``, so any earlier local failure leaves it recoverable."""
    from .sim_batch_complete import discard_record

    with tempfile.TemporaryDirectory(prefix="klt-batch-submit-") as staging:
        try:
            root = sim_batch_transport.stage_job_inputs(spec, staging)
        except BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
        from .sim_batch import _units_digest

        yield {
            "submit_extra": {
                "staged_inputs_root": root,
                "units_sha256": _units_digest(points),
            },
            "before_upload": partial(discard_record, artifacts_dir),
        }


def submit_job(
    config: BatchConfig,
    job_id: str,
    spec: BatchJobSpec,
    *,
    runner: remote_transport.CommandRunner | None = None,
    progress: bool = True,
    staged_inputs_root: str | None = None,
    unit_count: int | None = None,
    shard: tuple[int, int] = (0, 1),
    submit_token: str | None = None,
    units_sha256: str | None = None,
) -> None:
    """Upload inputs, optionally pre-staged, then publish and register job.json.

    The run's request digest, ``unit_count``, ``shard`` and ``submit_token``
    are stored as the object's metadata, so a later status read can tie the
    job to its request (#11675) and to the caller's name for it (#10745); the
    body stays 2am's contract. With ``units_sha256``, the digest of the job's
    unit ids, the run's content identity goes there too (#12097), provided the
    staged files are the ones it was computed from."""
    from . import sim_batch

    sim_batch_observer.admit_dispatch()
    config.announce_held()  # before the first S3 write
    enable_error_report()  # a no-op in fleet shard threads
    run = runner if runner is not None else sim_batch._run_subprocess
    prefix = sim_batch.job_uri(config, job_id)
    if progress:
        destination = sim_batch.report_job_uri(config, job_id)
        sim_batch._progress(f"klt: batch job {job_id} submitting to {destination}")
    digest = config.request_listing_sha256
    with (
        sim_batch_transport.apply_sharded_metadata_env(),
        tempfile.TemporaryDirectory(prefix="klt-batch-") as staging,
    ):
        stage_inputs = sim_batch_transport.stage_job_inputs
        inputs_root = staged_inputs_root or stage_inputs(spec, staging)
        identity = None
        if units_sha256 is not None and config.run_input_identity is not None:
            identity = config.identity_of_upload(inputs_root)
            if identity is None:
                sim_batch._progress(
                    f"klt: batch job {job_id}: a staged model file changed while "
                    "the job was being prepared; --find-completed will not match it"
                )
        metadata = metadata_args(
            job_metadata(
                digest, unit_count, shard, submit_token, units_sha256, identity
            )
        )
        failures = partial(sim_batch_upload_failure.recording, job_id)
        if spec.inputs:
            copy = ("s3", "cp", inputs_root, f"{prefix}/inputs", "--recursive")
            with failures(sim_batch_upload_failure.INPUTS_STAGE):
                sim_batch._run_checked(
                    run,
                    sim_batch._aws_argv(config, *copy, "--only-show-errors"),
                    _BATCH_INPUTS_TIMEOUT_S,
                    f"aws s3 cp ({len(spec.inputs)} input(s))",
                    aws_transfer=True,
                    before_retry=sim_batch_observer.admit_dispatch,
                    redact=config.bucket,
                )
        job_json_path = os.path.join(staging, "job.json")
        with open(job_json_path, "w", encoding="utf-8") as handle:
            json.dump(config.job_document(spec), handle)
        spec_copy = ("s3", "cp", job_json_path, f"{prefix}/job.json", *metadata)
        with sim_batch_observer.publication(job_id):
            with failures(sim_batch_upload_failure.JOB_DOCUMENT_STAGE):
                sim_batch._run_checked(
                    run,
                    sim_batch._aws_argv(config, *spec_copy, "--only-show-errors"),
                    _BATCH_AWS_TIMEOUT_S,
                    "aws s3 cp (job.json)",
                    aws_transfer=True,
                    before_retry=sim_batch_observer.admit_dispatch,
                    redact=config.bucket,
                )
    sim_batch_ledger.published(job_id, unit_count)
