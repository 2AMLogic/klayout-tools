"""How long one job's ``outputs/`` download may run (issue #12637)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from . import remote_transport
from .sim_batch_contract import (
    _BATCH_AWS_TIMEOUT_S,
    BatchClientInterrupted,
    BatchError,
)
from .sim_batch_transport import BatchCredentialError, _run_checked

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

#: Rate used to budget a download until it hits the ceiling. A 700 MB tree
#: gets 7900 s, where the fixed 900 s it replaces needed about 780 kB/s.
MIN_COLLECT_BYTES_PER_S = 100_000

#: The subprocess wait can pass the timeout to poll() in signed 32-bit
#: milliseconds. Leave headroom below its limit even for very large jobs.
MAX_COLLECT_TIMEOUT_S = 2_000_000


def _outputs_bytes(
    config: BatchConfig, job_id: str, run: remote_transport.CommandRunner
) -> int | None:
    """The total size of the job's ``outputs/`` objects, or ``None`` when the
    listing does not say. A credential failure has used up the retries the
    download would repeat, so it is raised, as is a client interrupt."""
    from .sim_batch import _aws_argv

    argv = _aws_argv(
        config,
        *("--output", "json", "s3api", "list-objects-v2"),
        *("--bucket", config.bucket),
        *("--prefix", f"{config.jobs_prefix}/{job_id}/outputs/"),
        *("--query", "Contents[].Size"),
    )
    try:
        result = _run_checked(
            run,
            argv,
            _BATCH_AWS_TIMEOUT_S,
            "aws s3api list-objects-v2 (outputs)",
            aws_transfer=True,
            redact=config.bucket,
        )
        sizes = json.loads(result.stdout)
    except (BatchClientInterrupted, BatchCredentialError):
        raise
    except (BatchError, TypeError, ValueError):
        return None
    if not isinstance(sizes, list) or any(
        type(size) is not int or size < 0 for size in sizes
    ):
        return None
    return sum(sizes)


def collect_timeout_s(
    config: BatchConfig, job_id: str, run: remote_transport.CommandRunner
) -> float:
    """The limit for the one ``aws s3 cp --recursive`` that downloads the
    job's outputs: the shared per-command limit, plus the whole seconds the
    listed bytes take at :data:`MIN_COLLECT_BYTES_PER_S`, capped at
    :data:`MAX_COLLECT_TIMEOUT_S`. An unreadable listing adds nothing."""
    size = _outputs_bytes(config, job_id, run) or 0
    seconds = int(_BATCH_AWS_TIMEOUT_S) + size // MIN_COLLECT_BYTES_PER_S
    return float(min(seconds, MAX_COLLECT_TIMEOUT_S))
