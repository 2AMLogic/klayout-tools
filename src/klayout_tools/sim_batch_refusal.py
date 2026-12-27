"""Capacity limits and per-pool evidence from a refused provisioner launch."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .sim_batch_contract import (
    BATCH_CONCURRENCY_CAP_CODE,
    BATCH_NO_CAPACITY_CODE,
    BatchError,
)
from .sim_errors import SimError

RETRYABLE_LAUNCH_CODES = frozenset({BATCH_NO_CAPACITY_CODE, BATCH_CONCURRENCY_CAP_CODE})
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


#: Longest provisioner reason one refusal line carries, in characters: room for
#: a message naming every pool, without letting one line fill a stderr pipe.
REASON_LIMIT = 2000


def one_line_reason(detail: str) -> str:
    """``detail`` as one bounded line a terminal can be given (issue #10649).

    The text is the provisioner's own, so each unprintable character (ESC,
    backspace, BEL) becomes a space and each run of whitespace one space. Past
    :data:`REASON_LIMIT` the middle is dropped and counted: the message opens
    with what failed and ends with the limit klt read it as."""
    text = "".join(char if char.isprintable() else " " for char in detail)
    reason = " ".join(text.split())
    omitted = len(reason) - REASON_LIMIT
    if omitted <= 0:
        return reason
    half = REASON_LIMIT // 2
    return f"{reason[:half]} ... [{omitted} characters omitted] ... {reason[-half:]}"


#: The shared-budget refusal names the hold its launch asked for: ``+ <want>
#: instance(s) of up to <largest configured vCPU> vCPU exceeds
#: BATCH_MAX_VCPU=<limit>`` (2am's ``cmd_launch``). The hold is what every
#: other launch counts while this one decides, so it is the room the fleet
#: needs before the same launch can be admitted.
_SHARED_BUDGET_HOLD = re.compile(
    r"\+ (\d+) instance\(s\) of up to (\d+) vCPU exceeds BATCH_MAX_VCPU="
)


def shared_budget_hold(exc: BatchError) -> int | None:
    """The vCPU a launch refused for the shared budget reserves, else ``None``.

    Read from the refusal's own message, for a refusal whose limit is
    ``shared_vcpu_budget`` (issue #11399): the fleet's own figure for this
    launch, which the client could not otherwise know -- the hold is the
    instance count times the largest type of the fleet's configured pool.
    ``None`` for any other refusal and for a shared-budget refusal worded
    without the figures: nothing is guessed then, and the capacity wait
    stays on its timer."""
    if refusal_fields(exc).get("limit") != "shared_vcpu_budget":
        return None
    hold = _SHARED_BUDGET_HOLD.search(exc.detail)
    if hold is None:
        return None
    return int(hold[1]) * int(hold[2])
