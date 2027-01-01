"""Digests of what a deck runs on: the files as they are now, and the files a
batch job was submitted with (issue #10669).

``--resume`` leaves a deck to a recorded job only when the job runs the same
inputs. A record written before issue #10669 has no digest per deck, only the
hash of the request document, and that stays the same when a deck file is
edited. :func:`submitted_digests` gets the missing digests from the inputs the
job uploaded, before anything is collected from it.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Iterator
from typing import Any

from . import (
    remote_transport,
    sim_batch,
    sim_batch_shards,
    sim_batch_transport,
    sim_decks,
    sim_decks_record,
)
from ._broken_pipe import print_diagnostic
from .sim_errors import SimError
from .sim_spiceinit import validate_ngspice_init


def worker_settings(request: dict[str, Any]) -> dict[str, Any]:
    """The request's settings that change what the worker computes for every
    deck. ``models.pdk_expect`` only grades a collected report."""
    options = request.get("options") or {}
    models = request.get("models") or {}
    return {
        "models": {k: v for k, v in models.items() if k != "pdk_expect"},
        "ngspice_binary": options.get("ngspice_binary"),
        "ngspice_init": list(validate_ngspice_init(options.get("ngspice_init"))),
        "threads_per_worker": options.get("threads_per_worker"),
    }


def input_digest(key: dict[str, Any], settings: dict[str, Any]) -> str:
    """Digest a unit input key with its worker settings, retaining its file hashes."""
    return sim_batch_shards._canonical_sha256(
        {**key, "timeout_s": float(key["timeout_s"]), "worker": settings}
    )


def input_digests(
    request: dict[str, Any], units: list[dict[str, Any]], request_dir: str
) -> dict[str, str]:
    """Deck id -> digest of everything ``--resume`` compares for that deck: its
    files, outputs and timeout, and the worker settings of ``request``.

    The digest is over JSON text, where ``120`` and ``120.0`` differ. The
    default timeout is an integer on the submitting host and a float once read
    back from the request a job uploaded, so it is always hashed as a float."""
    settings = worker_settings(request)
    digests = {}
    for unit in units:
        key = sim_decks_record.unit_input_key(
            unit, staging_root=request_dir, hash_host_resolved=False
        )
        digests[unit["id"]] = input_digest(key, settings)
    return digests


def staged_digests(root: str) -> dict[str, str]:
    """:func:`input_digests` of the decks in the upload tree ``root``."""
    path = os.path.join(root, remote_transport.REMOTE_REQUEST_FILENAME)
    with open(path, encoding="utf-8") as handle:
        worker_request = json.load(handle)
    units = sim_decks.plan_deck_units(worker_request, request_dir=root)
    return input_digests(worker_request, units, root)


@contextlib.contextmanager
def upload_snapshot(
    spec: sim_batch.BatchJobSpec,
) -> Iterator[tuple[str, dict[str, str]]]:
    """A job's inputs copied once, as ``(root, digests)``. The job is uploaded
    from ``root``, so the digests describe the bytes it runs even when a source
    file changes meanwhile."""
    with tempfile.TemporaryDirectory(prefix="klt-deck-upload-") as staging:
        root = sim_batch_transport.stage_job_inputs(spec, staging)
        yield root, staged_digests(root)


@contextlib.contextmanager
def downloaded_inputs(config: sim_batch.BatchConfig, job_id: str) -> Iterator[str]:
    """A temporary directory holding the ``inputs/`` that ``job_id`` uploaded.
    A download that fails raises :class:`~klayout_tools.sim_batch.BatchError`.
    One that finds nothing succeeds and leaves the directory empty, as the
    AWS CLI does."""
    with tempfile.TemporaryDirectory(prefix="klt-batch-inputs-") as local_dir:
        sim_batch._run_checked(
            sim_batch._run_subprocess,
            sim_batch._aws_argv(
                config,
                "s3",
                "cp",
                f"{sim_batch.job_uri(config, job_id)}/inputs/",
                local_dir,
                "--recursive",
                "--only-show-errors",
            ),
            sim_batch._BATCH_INPUTS_TIMEOUT_S,
            "aws s3 cp (submitted inputs)",
            aws_transfer=True,
            redact=config.bucket,
        )
        yield local_dir


def submitted_digests(
    config: sim_batch.BatchConfig, job_id: str, current: dict[str, str]
) -> dict[str, str] | None:
    """:func:`input_digests` of the decks ``job_id`` was submitted with, from
    the ``inputs/`` it uploaded. ``None`` when those are not a complete
    deck-list job: nothing then shows which files the job runs. A download
    that fails raises :class:`~klayout_tools.sim_batch.BatchError`. Decks that
    differ from ``current`` are reported on stderr, because they are paid for
    again."""
    with downloaded_inputs(config, job_id) as local_dir:
        try:
            ran = staged_digests(local_dir)
        except (OSError, ValueError, AttributeError, SimError):
            _notice(f"the uploaded inputs of batch job {job_id} are incomplete")
            return None
    differ = sum(ran.get(deck, digest) != digest for deck, digest in current.items())
    if differ:
        _notice(
            f"{differ} unfinished deck(s) differ from the inputs of batch job {job_id}"
        )
    return ran


def _notice(reason: str) -> None:
    print_diagnostic(
        f"klt sim: notice: {reason}; --resume does not take those results from it",
    )
