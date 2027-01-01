"""Text rendering of ``klt sim``'s batch-job output: ``--job-status`` (split
out of sim_cmd.py for the file-size ratchet, issue #5036) and the receipt of
a sharded ``--submit-only`` (issue #9977).

``--format text`` is a courtesy; the JSON envelope is the contract (see
``docs/json-contract.md``). Everything here only formats a receipt
:mod:`sim_cmd` has already obtained.
"""

import argparse
from typing import Any

from ..sim_batch_refusal import batch_attach_command, sim_launch_error


def print_job_status_text(status: dict) -> None:
    print(f"job: {status['job_id']}  state: {status['state']}")
    for key in (
        "detail",
        "elapsed_seconds",
        "running_seconds",
        "updated_at",
        "runner_klt_version",
        "submit_token",
        "request_sha256",
        "unit_count",
        "shard_index",
        "shard_count",
        "never_started",
        "unstarted_seconds",
        "diagnostic",
    ):
        if key in status:
            print(f"{key}: {status[key]}")
    for line in getattr(status, "terminal_lines", ()):
        print(line)
    instance = status.get("instance") or {}
    if instance:
        kind = instance.get("instance_type", "-")
        where = instance.get("region", "-")
        print(f"instance: {kind} ({instance.get('lifecycle', '-')}, {where})")


def attach_command(args: argparse.Namespace, manifest_path: str) -> str:
    """The command that collects a sharded submit (issue #9977)."""
    return batch_attach_command(
        args.request, manifest_path, {**vars(args), "artifacts_dir": args.outdir}
    )


def launch_recovery(exc: BaseException, args: argparse.Namespace) -> dict[str, Any]:
    """:func:`~klayout_tools.sim_batch_refusal.sim_launch_error` with the
    attach command built from this invocation's ``args`` (issue #10665), as
    ``emit_sim_error``'s ``recovery`` and ``details``."""
    recovery, details = sim_launch_error(
        exc, args.request, {**vars(args), "artifacts_dir": args.outdir}
    )
    return {"recovery": recovery, "details": details}


def print_sharded_submit_text(report: dict, *, args: argparse.Namespace) -> None:
    """A sharded ``--submit-only`` receipt: one line per shard (index, job id,
    job URI), the shard map, and the command that attaches to it. The request
    path and the split-selecting flags are read from ``args`` -- the JSON
    receipt carries neither (issue #9977)."""
    print(f"submitted: {report['unit_count']} units  shards: {len(report['shards'])}")
    for shard in report["shards"]:
        print(f"  shard {shard['index']}: {shard['job_id']}  {shard['job_uri']}")
    print(f"manifest: {report['manifest_path']}")
    print(f"attach with: {attach_command(args, report['manifest_path'])}")
