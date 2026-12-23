"""Digests of what a deck runs on: the files as they are now, and the files a
batch job was submitted with (issue #10669).

``--resume`` leaves a deck to a recorded job only when the job runs the same
inputs. A record written before issue #10669 has no digest per deck, only the
hash of the request document, and that stays the same when a deck file is
edited. :func:`submitted_digests` gets the missing digests from the inputs the
job uploaded, before anything is collected from it.
"""

from __future__ import annotations

import json
import os
import tempfile
from typing import Any

from . import remote_transport, sim_batch, sim_batch_shards, sim_decks
from .sim_errors import SimError


def input_digests(units: list[dict[str, Any]], request_dir: str) -> dict[str, str]:
    """Deck id -> digest of everything ``--resume`` compares for that deck."""
    return {
        unit["id"]: sim_batch_shards._canonical_sha256(
            sim_decks._unit_input_key(unit, staging_root=request_dir)
        )
        for unit in units
    }


def submitted_digests(config: sim_batch.BatchConfig, job_id: str) -> dict[str, str]:
    """:func:`input_digests` of the decks ``job_id`` was submitted with, from
    the ``inputs/`` it uploaded. Empty when those are not a complete deck-list
    job: nothing then shows that the job runs the current files. A download
    that fails raises :class:`~klayout_tools.sim_batch.BatchError`."""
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
        path = os.path.join(local_dir, remote_transport.REMOTE_REQUEST_FILENAME)
        try:
            with open(path, encoding="utf-8") as handle:
                worker_request = json.load(handle)
            units = sim_decks.plan_deck_units(worker_request, request_dir=local_dir)
        except (OSError, ValueError, AttributeError, SimError):
            return {}
        return input_digests(units, local_dir)
