"""Fleet launch errors and their evidence for simulation callers."""

from __future__ import annotations

import contextlib
import re
import shlex
from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any

from .sim_batch_contract import (
    BATCH_CONCURRENCY_CAP_CODE,
    BATCH_NO_CAPACITY_CODE,
    BatchError,
)
from .sim_errors import SimError

RETRYABLE_LAUNCH_CODES = frozenset({BATCH_NO_CAPACITY_CODE, BATCH_CONCURRENCY_CAP_CODE})
LAUNCH_UNKNOWN = "batch_launch_unknown"
_DESCRIPTIONS = {
    "spot_pools": "no instance from the Spot pools",
    "instance_cap": "fleet instance cap reached",
    "shared_vcpu_budget": "shared vCPU budget exceeded",
    "profile_vcpu_slice": "profile vCPU slice exceeded",
    "unidentified": "temporary refusal (limit unidentified)",
}


def capacity_limit(stderr: str, returncode: int) -> str | None:
    """Keep the provisioner's historical stderr precedence and exit-75 fallback."""
    if returncode == 76:  # A terminal launch-attempt limit takes precedence.
        return None
    if "no capacity in any of the" in stderr:
        return "spot_pools"
    if "exceeds BATCH_MAX_CONCURRENT_INSTANCES" in stderr:
        return "instance_cap"
    if "exceeds BATCH_MAX_VCPU" in stderr:
        return "shared_vcpu_budget"
    if returncode == 75:
        if re.search(r"exceeds the [\w-]+ slice BATCH_[A-Z0-9_]+_MAX_VCPU=", stderr):
            return "profile_vcpu_slice"
        return "unidentified"
    return None


def capacity_code(limit: str) -> str:
    return (
        BATCH_CONCURRENCY_CAP_CODE
        if limit == "instance_cap"
        else BATCH_NO_CAPACITY_CODE
    )


_POOL_ROW = re.compile(r"([A-Za-z][\w.-]*)\s+([\w.\-?]+)/(subnet-[\w-]+|\?)")


def _pool_error_counts(stdout: str) -> dict[str, int]:
    counts: Counter[str] = Counter()
    seen: set[tuple[str, str, str]] = set()
    in_rows = False
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("pools that refused"):
            in_rows = True
        elif in_rows:
            row = _POOL_ROW.fullmatch(line)
            if row is None:
                in_rows = False
                continue
            code, instance, subnet = row.groups()
            key = (code, instance, subnet)
            if key not in seen or "?" in (instance, subnet):
                counts[code] += 1
                seen.add(key)
    return dict(sorted(counts.items()))


def capacity_error(message: str, profile: str, limit: str, stdout: str) -> BatchError:
    counts = _pool_error_counts(stdout) if limit == "spot_pools" else {}
    message = re.sub(r"\bsubnet-[A-Za-z0-9-]+", "<subnet>", message)
    message += f" (image profile {profile}: {_DESCRIPTIONS[limit]}"
    if limit == "spot_pools":
        summary = ", ".join(f"{code}={count}" for code, count in counts.items())
        message += (
            f"; pool errors: {summary}"
            if counts
            else "; no per-pool error codes were printed"
        )
    return BatchError(
        message + ")",
        code=capacity_code(limit),
        refusal={"image_profile": profile, "limit": limit, "pool_error_counts": counts},
    )


class BatchLaunchUnknown(BatchError):
    """The paid launch may still allocate an instance for this job."""

    def __init__(self, job_id: str, detail: str) -> None:
        super().__init__(
            f"{detail}. Job {job_id} may still start.", code=LAUNCH_UNKNOWN
        )
        self.job_id = job_id
        self.attach_target = job_id

    def sim_recovery(
        self, request: str, attach_command: Callable[[str], str] | None
    ) -> str:
        command = shlex.join(["klt", "sim", request])
        job = shlex.quote(self.job_id)
        attach = (
            attach_command(self.attach_target)
            if attach_command
            else f"{command} --backend batch --attach {shlex.quote(self.attach_target)}"
        )
        return (
            f"Check `{command} --job-status {job}`, collect with `{attach}`, "
            f"or cancel with `{command} --cancel {job}`. "
            "Without a matching receipt or shard map, `--resume` can submit a new job."
        )


def unfinished_shard_cause(
    error: BatchError | SimError | None, state: str, job_id: str, manifest_path: str
) -> BatchError | SimError | None:
    """Why a shard is unfinished. A launch an earlier run left unconfirmed is
    unknown too, and every unknown launch attaches through the shard map."""
    if state == "launching" and error is None:
        error = BatchLaunchUnknown(job_id, "An earlier launch is unconfirmed")
    if isinstance(error, BatchLaunchUnknown):
        error.attach_target = manifest_path
    return error


@contextlib.contextmanager
def attach_through(manifest_path: str) -> Iterator[None]:
    """Have an unknown shard launch attach through the shard map: ``--attach``
    refuses a bare job ID with ``--hosts`` above 1."""
    try:
        yield
    except BatchLaunchUnknown as exc:
        exc.attach_target = manifest_path
        raise


def refusal_fields(exc: BaseException) -> dict[str, Any]:
    """The structured ``error`` fields of a sim refusal: whatever the refusal
    itself carries (``SimError.details``, issue #10833), with the launch
    evidence recovered across same-code budget, shard and sim wrappers over
    it."""
    fields: dict[str, Any] = dict(getattr(exc, "details", None) or {})
    cause: BaseException | None = exc
    code = getattr(exc, "code", None)
    if code in RETRYABLE_LAUNCH_CODES:
        while isinstance(cause, (SimError, BatchError)) and cause.code == code:
            if isinstance(cause, BatchError) and cause.refusal is not None:
                return {**fields, **cause.refusal}
            cause = cause.__cause__
    return fields


def sim_launch_error(
    exc: BaseException, request: str, attach_command: Callable[[str], str] | None = None
) -> tuple[str, dict[str, Any]]:
    """Return the recovery suffix and additional ``error`` fields for sim."""
    cause: BaseException | None = exc
    while isinstance(cause, (SimError, BatchError)) and cause.code == LAUNCH_UNKNOWN:
        if isinstance(cause, BatchLaunchUnknown):
            recovery = cause.sim_recovery(request, attach_command)
            return f" {recovery}", {**refusal_fields(exc), "job_id": cause.job_id}
        cause = cause.__cause__
    return "", refusal_fields(exc)
