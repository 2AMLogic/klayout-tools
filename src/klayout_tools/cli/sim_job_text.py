"""Text rendering of ``klt sim --job-status`` and of a sharded
``--submit-only`` receipt (split out of sim_cmd.py for the file-size
ratchet, issues #5036 and #9904)."""

import os
import shlex
from argparse import Namespace


def print_job_status_text(status: dict) -> None:
    print(f"job: {status['job_id']}  state: {status['state']}")
    for key in ("detail", "elapsed_seconds", "updated_at"):
        if key in status:
            print(f"{key}: {status[key]}")
    instance = status.get("instance") or {}
    if instance:
        kind = instance.get("instance_type", "-")
        where = instance.get("region", "-")
        print(f"instance: {kind} ({instance.get('lifecycle', '-')}, {where})")


def print_submitted_text(report: dict, *, args: Namespace | None = None) -> None:
    if report.get("sharded"):
        _print_sharded_submitted_text(report, args)
        return
    print(f"submitted: {report['job_id']}  units: {report['unit_count']}")
    print(f"job: {report['job_uri']}  launched_at: {report['launched_at']}")
    print(f"poll with: klt sim <request> --job-status {report['job_id']}")


def _print_sharded_submitted_text(report: dict, args: Namespace | None) -> None:
    """The sharded ``--submit-only`` receipt: one line per shard, then the
    shard map a later ``--attach`` collects (issue #9904)."""
    print(f"submitted: {len(report['shards'])} shards  units: {report['unit_count']}")
    for shard in report["shards"]:
        state = shard.get("state")
        note = f"  state: {state}" if state not in (None, "launched") else ""
        print(
            f"  shard {shard['index']}: {shard['job_id']}  "
            f"units: {shard['unit_count']}  job: {shard['job_uri']}{note}"
        )
    print(f"shard map: {report['manifest_path']}")
    print(f"collect with: {_attach_command(report['manifest_path'], args)}")


def _attach_command(manifest_path: str, args: Namespace | None) -> str:
    if args is None:
        return f"klt sim <request> --attach {shlex.quote(manifest_path)}"
    command = [
        "klt",
        "sim",
        os.path.abspath(args.request),
        "--backend",
        "batch",
        "--attach",
        manifest_path,
    ]
    # Replay overrides that select the shards, affect request identity, or
    # select where the attached run collects its outputs.
    for name in (
        "outdir",
        "hosts",
        "max_units_per_job",
        "max_workers",
        "budget_s",
        "timeout_s",
        "pdk_root",
        "capacity_retries",
    ):
        if (value := getattr(args, name, None)) is not None:
            command.extend((f"--{name.replace('_', '-')}", str(value)))
    if args.require_pdk_match:
        command.append("--require-pdk-match")
    return shlex.join(command)
