"""Read the fleet provisioner's instance inventory for `klt sim --list-jobs`."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from typing import Any

from . import remote_transport, sim_batch
from ._jsonnum import is_int
from .sim_batch_contract import BatchClientInterrupted, BatchError
from .sim_batch_job_identity import annotate_jobs, mark_own_jobs
from .sim_errors import SimError

_UNREADABLE = "batch_fleet_status_unreadable"
_INSTANCE_FIELDS = ("id", "type", "az", "state", "lifecycle", "launch_time")
_RESERVATION_FIELDS = (
    "vcpus_reserved",
    "reservation_count",
    "oldest_reservation_at",
    "vcpus_waiting",
    "waiting_launch_count",
)
_COUNTED_FIELDS = (
    "vcpus_reserved",
    "reservation_count",
    "vcpus_waiting",
    "waiting_launch_count",
)
_WAITING_PARTS = (
    ("vcpus_waiting", "vcpus_reserved"),
    ("waiting_launch_count", "reservation_count"),
)
_HOLD_STRINGS = ("id", "kind", "job_id")
# Present on every row but possibly null; `gate` may also be omitted.
_HOLD_NULLABLE = ("written_at", "job_state")
_HOLD_FIELDS = (*_HOLD_STRINGS, "vcpu", "waiting", *_HOLD_NULLABLE, "gate")


def _counter(inventory: dict, name: str) -> int:
    value = inventory.get(name)
    if not is_int(value) or value < 0:
        raise ValueError(f"expected a nonnegative integer for {name}")
    return value


def _instant(value: str) -> datetime:
    """Compare UTC instants across the ISO timestamp spellings used by AWS."""
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("expected a timestamp with a UTC offset")
    return stamp


def _hold(row: Any) -> dict:
    """One per-hold row, keeping the known fields the provisioner sent."""
    if not isinstance(row, dict):
        raise ValueError("expected a reservation row")
    for field in _HOLD_STRINGS:
        if not isinstance(row.get(field), str) or not row[field]:
            raise ValueError(f"missing or invalid reservation {field}")
    _counter(row, "vcpu")
    if not isinstance(row.get("waiting"), bool):
        raise ValueError("missing or invalid reservation waiting")
    for field in (*_HOLD_NULLABLE, "gate"):
        if field not in row:
            if field == "gate":
                continue  # not sent by every provisioner
            raise ValueError(f"missing or invalid reservation {field}")
        if row[field] is not None and not (isinstance(row[field], str) and row[field]):
            raise ValueError(f"missing or invalid reservation {field}")
    if row["written_at"] is not None:
        _instant(row["written_at"])
    return {key: value for key, value in row.items() if key in _HOLD_FIELDS}


def _holds(inventory: dict) -> list[dict] | None:
    """The per-hold rows, or None where the provisioner omits or nulls them.

    Beside a known total they are exactly the holds counted."""
    rows = inventory.get("reservations")
    if rows is None:
        return None
    if not isinstance(rows, list):
        raise ValueError("expected a reservations array")
    if inventory.get("vcpus_reserved") is not None and len(rows) != inventory.get(
        "reservation_count"
    ):
        raise ValueError("reservation_count disagrees with the reservation rows")
    return [_hold(row) for row in rows]


def _reservation_status(inventory: dict, stderr: str) -> str:
    """Classify the provisioner's report without forwarding paths or AWS errors."""
    if "vcpus_reserved" not in inventory:
        return "omitted"
    if inventory["vcpus_reserved"] is not None:
        return "reported"
    for line in stderr.splitlines():
        if line.startswith("WARNING: cannot read the launch reservations under "):
            if "(not all were checked within " in line:
                return "timeout"
            return "read_failed"
    return "unavailable"


def _reservations(inventory: dict) -> dict:
    """Return the launch reservation fields, all null if the vCPU held is unknown.

    A provisioner that does not report reservations omits the fields, and one
    that could not read them sends null. Neither means that no vCPU is held.
    `vcpus_waiting` and `waiting_launch_count` are the share of that held by
    launches still waiting for admission; a provisioner older than the split
    omits both, so they are null there too. `reservations` lists the holds one
    by one; it is null, never `[]`, where they are not listed.
    """
    held = {name: inventory.get(name) for name in _RESERVATION_FIELDS}
    for name in _COUNTED_FIELDS:
        if held[name] is not None:
            _counter(inventory, name)
    oldest = held["oldest_reservation_at"]
    if oldest is not None:
        if not isinstance(oldest, str):
            raise ValueError("invalid oldest_reservation_at")
        _instant(oldest)
    holds = _holds(inventory)
    if held["vcpus_reserved"] is None:
        return dict.fromkeys((*_RESERVATION_FIELDS, "reservations"))
    if _counter(inventory, "reservation_count") == 0 and (
        held["vcpus_reserved"] or oldest is not None
    ):
        raise ValueError("reservation_count is 0 but a reservation is described")
    if (held["vcpus_waiting"] is None) != (held["waiting_launch_count"] is None):
        raise ValueError("only one of vcpus_waiting and waiting_launch_count is given")
    for part, total in _WAITING_PARTS:
        value = held[part]
        if value is not None and value > held[total]:
            raise ValueError(f"{part} is larger than {total}")
    return {**held, "reservations": holds}


def _group_jobs(rows: list) -> list[dict]:
    by_job: dict[str | None, list[dict]] = defaultdict(list)
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("expected an instance row")
        for field in _INSTANCE_FIELDS:
            if not isinstance(row.get(field), str) or not row[field]:
                raise ValueError(f"missing or invalid instance {field}")
        # A missing tag has an explicit null value in the fleet contract.
        for tag in ("job_id", "image_profile"):
            if tag not in row or (
                row[tag] is not None and not isinstance(row[tag], str)
            ):
                raise ValueError(f"missing or invalid instance {tag}")
        by_job[row["job_id"]].append(
            {key: row[key] for key in (*_INSTANCE_FIELDS, "image_profile")}
        )

    jobs = []
    for job_id, instances in by_job.items():
        instances.sort(key=lambda row: (_instant(row["launch_time"]), row["id"]))
        jobs.append(
            {
                "job_id": job_id,
                "instance_count": len(instances),
                "launched_at": instances[0]["launch_time"],
                "instances": instances,
            }
        )
    return sorted(
        jobs,
        key=lambda job: (
            _instant(job["launched_at"]),
            job["job_id"] is None,
            job["job_id"],
        ),
    )


def _inventory_payload(inventory: Any, stderr: str) -> dict:
    if not isinstance(inventory, dict) or not isinstance(
        inventory.get("instances"), list
    ):
        raise ValueError("expected an inventory object with an instances array")
    rows = inventory["instances"]
    count = _counter(inventory, "instance_count")
    if len(rows) != count:
        raise ValueError("instance_count disagrees with the number of instance rows")
    if (
        not isinstance(inventory.get("observed_at"), str)
        or not inventory["observed_at"]
    ):
        raise ValueError("missing or invalid observed_at")
    _instant(inventory["observed_at"])
    cap = _counter(inventory, "instance_cap")
    used = _counter(inventory, "vcpus_in_use")
    budget = (
        None if inventory["vcpu_budget"] is None else _counter(inventory, "vcpu_budget")
    )
    held = _reservations(inventory)
    reserved = held["vcpus_reserved"]
    # A hold can cover several instances. Even a complete list of holds
    # gives the number of reserved instances only when the ledger is empty.
    no_holds = held["reservation_count"] == 0
    return {
        "schema_version": 3,
        "observed_at": inventory["observed_at"],
        "fleet": {
            "instance_count": count,
            "instance_cap": cap,
            "instance_headroom": cap - count if no_holds else None,
            "vcpus_in_use": used,
            "reservation_status": _reservation_status(inventory, stderr),
            **held,
            "vcpu_budget": budget,
            "vcpu_headroom": (
                None if budget is None or reserved is None else budget - used - reserved
            ),
        },
        "jobs": _group_jobs(rows),
    }


def list_fleet_jobs(
    request: dict[str, Any],
    *,
    runner: remote_transport.CommandRunner | None = None,
    request_sha256: str | None = None,
) -> dict:
    """Use the configured profile and region for a single read-only fleet command.

    Every listed job then carries the identity its ``job.json`` was staged
    with (issue #11675), read from the fleet. ``request_sha256`` is the digest
    of the request the caller gave; with it the payload names that digest and
    each job says whether it is that request's (``own_request``)."""
    try:
        config = sim_batch.resolve_batch_config(
            request,
            corner_count=0,
            timeout_s=0.0,
            check_runner=False,
            check_budget_ceiling=False,
        )
    except SimError as exc:
        raise SimError(str(exc), code=exc.code or _UNREADABLE) from exc
    payload = read_fleet_inventory(config, runner=runner)
    run = runner if runner is not None else sim_batch._run_subprocess
    annotate_jobs(config, payload["jobs"], run)
    if request_sha256 is not None:
        payload["request_sha256"] = request_sha256
        mark_own_jobs(payload["jobs"], request_sha256)
    return payload


def read_fleet_inventory(
    config: sim_batch.BatchConfig,
    *,
    runner: remote_transport.CommandRunner | None = None,
    within_s: float | None = None,
) -> dict:
    """Read live instances using an already resolved batch destination.
    ``within_s`` shortens the command's timeout for a caller with less left."""
    argv = [config.provision_script, "status", "--json", "--profile", config.profile]
    if config.region:
        argv.extend(["--region", config.region])
    try:
        result = sim_batch._run_checked(
            runner if runner is not None else sim_batch._run_subprocess,
            argv,
            90.0 if within_s is None else min(90.0, within_s),
            "batch-fleet-provision.sh status --json",
            redact=config.bucket,
        )
    except BatchClientInterrupted:
        raise  # a signal, not an unreadable fleet (issue #11158)
    except (BatchError, UnicodeError) as exc:
        raise SimError(
            str(exc).replace(config.bucket, "<bucket>"), code=_UNREADABLE
        ) from exc
    try:
        return _inventory_payload(json.loads(result.stdout), result.stderr or "")
    except (ValueError, KeyError) as exc:
        detail = (result.stderr or "").strip().replace(config.bucket, "<bucket>")
        message = f"invalid batch fleet inventory: {exc}"
        raise SimError(
            f"{message}: {detail}" if detail else message, code=_UNREADABLE
        ) from exc
