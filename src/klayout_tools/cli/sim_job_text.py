"""Text rendering of ``klt sim``'s batch-job output: ``--job-status`` (split
out of sim_cmd.py for the file-size ratchet, issue #5036) and the receipt of
a sharded ``--submit-only`` (issue #9977).

``--format text`` is a courtesy; the JSON envelope is the contract (see
``docs/json-contract.md``). Everything here only formats a receipt
:mod:`sim_cmd` has already obtained.
"""

import argparse
import shlex
from functools import partial
from typing import Any

from ..sim_batch_refusal import sim_launch_error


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


#: Flags the attach command repeats after a sharded ``--submit-only``, as
#: ``(namespace field, flag)``. An override folded into the request document
#: is part of the ``request_sha256`` the shard map records, so an attach that
#: drops it is refused with ``differing request field(s)``. ``--hosts`` is not
#: compared on attach (the shard count comes from the map) but is what
#: ``--attach``'s help asks the caller to repeat; ``--backend`` selects the
#: batch backend again when the request file alone does not; ``-o`` is where
#: the collected report lands.
_ATTACH_FLAGS = (
    ("backend", "--backend"),
    ("hosts", "--hosts"),
    ("max_units_per_job", "--max-units-per-job"),
    ("capacity_retries", "--capacity-retries"),
    ("max_workers", "--max-workers"),
    ("budget_s", "--budget-s"),
    ("pdk_root", "--pdk-root"),
    ("timeout_s", "--timeout-s"),
    ("require_pdk_match", "--require-pdk-match"),
    ("outdir", "-o"),
)


def attach_command(args: argparse.Namespace, manifest_path: str) -> str:
    """The ``klt sim`` invocation that collects the shards a sharded
    ``--submit-only`` recorded in ``manifest_path`` (issue #9977): the request
    as submitted, the shard map, and the submit-time flags ``--attach`` needs.
    ``--wait-for-capacity`` is refused with ``--attach``, and
    ``--max-concurrent-jobs`` only steers submission (it is left out of the
    digest), so neither is repeated. ``manifest_path`` may instead be one job
    ID, which attaches only with one host: a ``--resume`` that raised
    ``--hosts`` can still be following that job (issue #10663).
    """
    argv = [args.request, "--attach", manifest_path]
    one_job = not manifest_path.endswith(".json")
    for field, flag in _ATTACH_FLAGS:
        value = getattr(args, field, None)
        if one_job and field == "hosts" and value is not None:
            value = 1
        if value is True:  # ``--require-pdk-match``: a bare switch
            argv.append(flag)
        elif value is not None:
            argv += [flag, str(value)]
    return shlex.join(["klt", "sim", *argv])


def launch_recovery(
    exc: BaseException, args: argparse.Namespace
) -> tuple[str, dict[str, Any]]:
    """:func:`~klayout_tools.sim_batch_refusal.sim_launch_error` with the
    attach command built from this invocation's ``args`` (issue #10665)."""
    return sim_launch_error(exc, args.request, partial(attach_command, args))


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
