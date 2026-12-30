"""The "incomplete, resumable" signal of a ``klt sim`` batch run that ended
with units that never ran (issues #5364 and #10998).

Two producers add the same additive ``environment.remote`` fields, so an
unattended caller can tell "incomplete, rerun with ``--resume`` and the same
outdir" from a real failure:

* :func:`_batch_common.resumable` -- shards submitted but never launched;
* :func:`with_unrun_signal` / :func:`apply_unrun_signal` here -- corners that
  never ran: the ones the batch backend reported as unrun (``lost_shard``,
  ``batch_job_interrupted``, ...) and, since #10998, the ones the *worker*
  skipped itself (``budget_exceeded``, ``orphaned``,
  ``timeout_budget_unreachable``).

``unrun_units`` counts every corner that never ran, both kinds together;
``corners[].diagnostics[].code`` says which is which. The stderr hint this
module prints is not deferred under ``--format json`` (see
``docs/json-contract.md``, "Warning delivery").

``--resume`` refuses the shard map of a deck the worker partly reads for
itself. There the signal also names the command that does work (issue #12042).
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from typing import Any

from ._batch_common import repo_relative_str
from ._broken_pipe import print_diagnostic
from .sim_batch_shard_nonce import CLOSURE_KEY, WORKER_LIBRARIES_KEY, host_resolved

#: ``environment.remote.recovery_action`` when lost shards are behind a map
#: ``--resume`` refuses; the only value, and the field is otherwise absent.
ATTACH_SHARD_MAP = "attach_shard_map"

#: The request option to raise before resuming past each worker skip; under
#: the same limit a skipped corner is skipped again.
_SKIP_LIMIT_OPTIONS = {
    "budget_exceeded": "options.wall_clock_budget_s",
    "timeout_budget_unreachable": "options.timeout_s",
}


def resume_refused_inputs(map_path: str) -> tuple[str, ...]:
    """What the worker reads for itself, as the shard map at ``map_path``
    records it: the targets of its ``.include`` lines (issue #11581) and its
    ``.lib`` files (#10632). ``--resume`` refuses such a map and ``--attach
    <map>`` takes it. Empty for any other map, or one that cannot be read."""
    try:
        with open(map_path, encoding="utf-8") as handle:
            document = json.load(handle)
        includes = host_resolved(document.get(CLOSURE_KEY))
        libraries = document.get(WORKER_LIBRARIES_KEY, [])
        return (*(entry["target"] for entry in includes), *libraries)
    except (OSError, ValueError, AttributeError, TypeError):
        return ()


def attach_advice(map_path: str, inputs: Sequence[str], effect: str) -> str:
    """The stderr remedy for a map ``--resume`` refuses over ``inputs``.
    ``effect`` says what the plain attach does about this run's units."""
    return (
        "--resume cannot verify what the worker reads for itself "
        f"({', '.join(inputs)}), so it refuses this shard map. To finish the run, "
        "rerun the same request and -o directory with "
        f"`--attach {map_path}` in place of --resume: {effect} Drop "
        "--wait-for-capacity, which --attach rejects (batch.capacity_wait_s in "
        f"the request still applies). `--attach {map_path} --collect-partial` "
        "only collects finished jobs; it launches nothing."
    )


def unlaunched_remedy(map_path: str) -> str:
    """How to launch the shards of the map at ``map_path`` that were submitted
    but never launched: ``--resume``, or a plain ``--attach`` of the map when
    ``--resume`` refuses it (issue #12042)."""
    inputs = resume_refused_inputs(map_path)
    if not inputs:
        return (
            "For verifiable inputs, rerun with --resume and the same outdir to "
            f"launch them (shard map: {map_path})"
        )
    return attach_advice(
        map_path,
        inputs,
        "it launches them under their recorded job ids and collects the finished jobs.",
    )


def with_unrun_signal(
    environment: dict[str, Any] | None, unrun: int, state_path: str | None
) -> tuple[dict[str, Any] | None, bool]:
    """``environment`` plus the additive "incomplete, resumable" signal for
    corners that never ran (``lost_shard``, ``batch_job_interrupted``, ...;
    issue #5364): ``unrun_units`` (count), ``resumable: true`` and -- unless
    ``_batch_common.resumable`` already set it -- ``shard_map``
    (``state_path``, the retained shard map or checkpoint, repo-relative when
    it lies inside a git repo; issue #5542). Returns ``(environment,
    hint_needed)``; ``hint_needed`` is False when the unlaunched-shard hint
    already covers the rerun. Unchanged for ``unrun == 0`` or no retained
    state."""
    if not unrun or not state_path or environment is None:
        return environment, False
    out = {**environment, "unrun_units": unrun, "resumable": True}
    out.setdefault("shard_map", repo_relative_str(state_path))
    return out, "unlaunched_shards" not in environment


def _unrun_hint_parts(unrun: int, worker_skips: Sequence[str]) -> tuple[str, list[str]]:
    """``(reason, limits)`` for the rerun hint: why the units never ran and
    the request options to raise first (issue #10998). With no worker skip
    the reason reads exactly as before #10998."""
    codes = sorted(set(worker_skips))
    limits = [
        _SKIP_LIMIT_OPTIONS[code] for code in codes if code in _SKIP_LIMIT_OPTIONS
    ]
    lost = "lost or interrupted batch shard"
    if not codes:
        return lost, limits
    skipped = f"skipped by the worker: {', '.join(codes)}"
    return (
        f"{unrun} {lost}; {len(worker_skips)} {skipped}" if unrun else skipped
    ), limits


def apply_unrun_signal(
    environment: dict[str, Any] | None,
    unrun: int,
    artifacts_dir: str,
    checkpoint_path: str | None,
    *,
    worker_skips: Sequence[str] = (),
) -> dict[str, Any] | None:
    """Issue #5364 wiring for ``run_sim``: when ``unrun`` corners never ran
    (only a ``batch`` run synthesizes them), pick the retained resume state
    (the shard map in ``artifacts_dir``, else ``checkpoint_path``; ``None``
    when no checkpoint was retained; the completion record when no checkpoint
    file was ever written), add the :func:`with_unrun_signal`
    fields and print the rerun hint to stderr once. Returns ``environment``
    unchanged when nothing applies.

    Lost units of a map ``--resume`` refuses add ``recovery_action``, and the
    hint names a plain ``--attach`` instead (issue #12042).

    ``worker_skips`` (issue #10998) names the diagnostic code of each corner
    the worker skipped itself (``budget_exceeded``, ``orphaned``,
    ``timeout_budget_unreachable``). Those units count towards
    ``unrun_units`` like the synthesized ones, and the one hint names the
    option to raise before the rerun."""
    if not unrun and not worker_skips:
        return environment
    from .sim_batch import BATCH_SHARDS_FILENAME  # circular at import time
    from .sim_batch_complete import record_path

    manifest = os.path.join(artifacts_dir, BATCH_SHARDS_FILENAME)
    state = manifest if os.path.exists(manifest) else checkpoint_path
    # With no corner to checkpoint, only an older completion record holds them.
    record = record_path(artifacts_dir)
    if state == checkpoint_path and state and not os.path.exists(state):
        state = record if os.path.exists(record) else state
    total = unrun + len(worker_skips)
    environment, hint = with_unrun_signal(environment, total, state)
    # Not for worker skips alone: an attach collects the same skipped corners.
    inputs = resume_refused_inputs(manifest) if unrun else ()
    if inputs and environment is not None:
        environment = {**environment, "recovery_action": ATTACH_SHARD_MAP}
    if hint:
        reason, limits = _unrun_hint_parts(unrun, worker_skips)
        head = f"klt sim: {total} unit(s) never ran ({reason})."
        if inputs:
            raising = f", after raising {' or '.join(limits)}" if limits else ""
            effect = (
                "it waits for running jobs and collects finished ones, but never "
                "replaces a job; run units still unmeasured afterwards from a "
                f"request narrowed to them{raising}."
            )
            print_diagnostic(f"{head} {attach_advice(manifest, inputs, effect)}")
            return environment
        collect = (
            f" Collect finished jobs with --attach {manifest} --collect-partial."
            if state == manifest
            else ""
        )
        remedy = (
            f"raise {' or '.join(limits)} and rerun with --resume"
            if limits
            else "rerun with --resume"
        )
        print_diagnostic(
            f"{head} For verifiable inputs, {remedy} and the same outdir to "
            f"finish them (state: {state}).{collect}"
        )
    return environment
