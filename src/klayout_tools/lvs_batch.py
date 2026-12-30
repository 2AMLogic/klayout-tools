"""``klt lvs --backend batch``: run one layout-form LVS compare on the batch
runner (issue #10076).

A host that must not run a long inline extraction itself passes ``--backend
batch`` (or sets ``KLT_LVS_BACKEND=batch``) and the compare is shipped to the
same S3 job contract ``klt extract``, ``klt drc`` and ``klt sim`` already
use. Like :mod:`klayout_tools.drc_batch`, **this module owns no transport of
its own**: submit, launch (and the capacity wait), poll, collect, the
runner-version preflight and the fleet-config / job-ceiling resolution are
all :mod:`klayout_tools.sim_batch`'s, and the git-tracked input tree is
:mod:`klayout_tools._batch_tree`'s. What is LVS-specific:

1. **What is uploaded.** One ``tree.tar.gz`` of the git-tracked files under
   the layout's repository (``--batch-root`` to narrow), plus a generated
   ``request.json`` -- the caller's request document, field for field, with
   every input path made root-relative. The route carries the
   inline-extraction ``layout.file`` form (with or without
   ``layout.abstract_cells``) on the ``klayout`` engine, against a SPICE,
   gate-level Verilog or composite reference
   (:mod:`klayout_tools.lvs_batch_reference`). ``layout.netlist``, the other
   engines and unknown reference forms are refused before any S3 write, as
   are ``reference.pdk_root`` and
   ``options.keep_extracted`` (a host path and a host-side output), and
   whatever the local request parser refuses -- it runs on this host first,
   so an unsupported option never costs an upload or a worker
   -- :mod:`klayout_tools.lvs_batch_job`.
2. **What runs.** ``klt lvs request.json`` on the runner under ``timeout``
   (``--batch-timeout-s``) with ``KLT_LVS_BACKEND=local`` so it cannot
   recurse. The mismatch (3) and inconclusive (4) verdicts finish the job
   ``done``: the verdict is in the report and the exit code is recomputed
   from it here. Any other non-zero exit fails the job.
3. **What comes back.** The runner's report becomes this run's report with
   its provenance bound to the caller's checkout -- ``layout`` /
   ``reference`` and the pin-order paths as a local run writes them, so
   ``klt lvs --check`` re-hashes the original stream
   (``provenance.input.content_hash``, role ``layout``) and ``klt signoff``
   verifies it, with no intermediate SPICE to commit. Before that, the
   report's input digests (the layout, the reference, each pin-order library
   and the files it ``.include``s), its deck binding and its whole
   request-side echo (the ``options`` block, the tops, the layout and
   reference echoes -- :mod:`klayout_tools.lvs_batch_echo`) are checked
   against the staged bytes and the staged request: a report that does not
   describe the uploaded inputs or the submitted request is refused
   (``batch_report_input_mismatch``), never returned as a verdict --
   :mod:`klayout_tools.lvs_batch_report`.
   ``environment.remote`` is added; it is transport metadata, so ``klt lvs
   --check --rerun`` leaves it out of the comparison.
4. **No fallback, ever.** Every batch failure is an :class:`LvsBatchError`
   (exit 1, a ``batch_*`` code where the transport assigns one) naming the
   job id; nothing here runs the compare on this host.

The run is split at the job (:class:`Submitted`, issue #11486):
:func:`run_lvs_batch` prepares, uploads, launches, waits and collects in one
call; :func:`submit_lvs_batch` stops after the launch; and
:mod:`klayout_tools.lvs_batch_attach` rebuilds :class:`Submitted` from the
job's own uploaded inputs and collects with the same
:func:`collect_report`. The job id is written to stderr as soon as the job
is uploaded, before any capacity wait or polling, so a session that ends
first keeps the one thing it needs to collect later.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import os
import tempfile
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from . import (
    _batch_collect,
    _batch_common,
    _batch_tree,
    remote_transport,
    sim_batch,
    sim_batch_job_timeout,
)
from ._broken_pipe import print_diagnostic
from .lvs_batch_job import (
    _NO_FALLBACK,
    BACKEND_ENV,
    BATCH_REQUEST_FILENAME,
    BATCH_TREE_FILENAME,
    DEFAULT_TIMEOUT_S,
    LvsBatchError,
    build_job_spec,
    build_tarball,
    package,
    stage,
)
from .lvs_batch_reference import refuse_included_netlist
from .lvs_batch_report import (
    BATCH_REPORT_INPUT_MISMATCH_CODE,
    bind_to_caller,
    pinned_members,
    staged_digests,
    upgrade_legacy_report,
    verify_staged_inputs,
)
from .sim_errors import SimError

#: ``--backend`` > ``$KLT_LVS_BACKEND`` > ``local``. A dedicated variable, as
#: for ``klt drc``/``klt extract``: a host's blanket sim default must not
#: reroute LVS.
SUPPORTED_BACKENDS = ("local", "batch")

#: Schema version of the ``--submit-only`` payload: a new document, so it
#: starts at 1 (as :data:`klayout_tools.sim_batch_async.ASYNC_SCHEMA_VERSION`).
ASYNC_SCHEMA_VERSION = 1


def resolve_backend(flag: str | None) -> str:
    """``--backend`` > ``$KLT_LVS_BACKEND`` > ``"local"``."""
    return _batch_common.resolve_backend_value(
        flag, BACKEND_ENV, SUPPORTED_BACKENDS, LvsBatchError
    )


def resolve_capacity_wait_s(flag: float | None, batch_spec: Any) -> float:
    """``--wait-for-capacity`` > the request's ``batch.capacity_wait_s`` >
    ``0``, validated by ``klt sim``'s own knob parser."""
    if batch_spec is not None and not isinstance(batch_spec, dict):
        raise LvsBatchError("`klt lvs` request field 'batch' must be a JSON object")
    spec = dict(batch_spec or {})
    unknown = sorted(set(spec) - {"capacity_wait_s"})
    if unknown:
        raise LvsBatchError(
            f"`klt lvs` request field 'batch' has unknown key(s) {', '.join(unknown)}"
            " (only capacity_wait_s is supported)"
        )
    if flag is not None:
        spec["capacity_wait_s"] = flag
    try:
        return sim_batch.resolve_capacity_wait_s(spec)
    except SimError as exc:
        raise LvsBatchError(
            str(exc).replace("request.batch", "--wait-for-capacity / batch")
        ) from exc


@dataclasses.dataclass(frozen=True)
class Submitted:
    """A batch LVS job with everything its collection needs: the fleet
    ``config`` and the ``job_id``; what was staged -- the ``request`` the
    runner answered, the input ``tree`` ``environment.remote`` describes, the
    ``pinned`` inputs, their uploaded ``staged`` digests and the caller's
    ``spellings`` of their paths; and the submit-side knobs ``timeout_s``,
    ``capacity_wait_s`` and ``ceiling`` the same block records. The blocking
    run holds it in memory between submit and collect; ``--attach`` rebuilds
    it from the job's uploaded inputs
    (:mod:`klayout_tools.lvs_batch_attach`)."""

    config: sim_batch.BatchConfig
    job_id: str
    request: dict[str, Any]
    tree: _batch_tree.TrackedTree
    spellings: dict[str, str]
    pinned: dict[str, Any]
    staged: dict[str, str]
    timeout_s: float
    capacity_wait_s: float
    ceiling: dict[str, Any]


def _collect(
    config: sim_batch.BatchConfig,
    job_id: str,
    status: dict[str, Any],
    collected: str,
    runner: remote_transport.CommandRunner | None,
) -> None:
    """Collect ``outputs/``. A job that did not finish ``done`` becomes an
    :class:`LvsBatchError` carrying the runner's own error, else the tail of
    its ``stderr.log``."""
    _batch_collect.collect(
        config,
        job_id,
        status,
        collected,
        runner=runner,
        err_cls=LvsBatchError,
        no_fallback=_NO_FALLBACK,
        job_failure=functools.partial(
            _batch_common.job_failure,
            err_cls=LvsBatchError,
            no_fallback=_NO_FALLBACK,
        ),
    )


def _prepare(
    request: dict[str, Any],
    base_dir: str,
    scratch: str,
    *,
    timeout_s: float,
    capacity_wait_s: float,
    batch_root: str | None,
    batch_include: Sequence[str],
    batch_exclude: Sequence[str],
    progress: bool | None,
) -> tuple[Submitted, sim_batch.BatchJobSpec]:
    """Stage the request, build the archive in ``scratch`` and read the
    uploaded bytes back from it: the half of a run that precedes any S3
    write."""
    if timeout_s <= 0:
        raise LvsBatchError(f"--batch-timeout-s must be positive (got {timeout_s})")
    tree, runner_request, spellings, pinned = stage(
        request,
        base_dir,
        batch_root=batch_root,
        include=batch_include,
        exclude=batch_exclude,
    )
    pdk = runner_request["reference"].get("pdk")
    config = _batch_common.resolve_batch_config(
        pdk or "", timeout_s, LvsBatchError, _NO_FALLBACK
    )
    config = dataclasses.replace(config, capacity_wait_s=capacity_wait_s)
    ceiling = sim_batch_job_timeout.check_single_unit_job_ceiling(
        config,
        timeout_s,
        verb="lvs",
        timeout_flag="--batch-timeout-s",
        err_cls=LvsBatchError,
        no_fallback=_NO_FALLBACK,
        enforce=True,
    )
    tarball = os.path.join(scratch, BATCH_TREE_FILENAME)
    build_tarball(tree, runner_request, tarball)
    staged = staged_digests(tarball, pinned_members(pinned), err_cls=LvsBatchError)
    refuse_included_netlist(
        tarball, pinned["reference"], runner_request["reference"], LvsBatchError
    )
    spec = build_job_spec(
        tarball_path=tarball,
        pdk=pdk,
        timeout_s=timeout_s,
        version_check=config.runner_version_check,
        progress=progress,
    )
    submitted = Submitted(
        config=config,
        job_id=_batch_common.make_job_id("lvs"),
        request=runner_request,
        tree=tree,
        spellings=spellings,
        pinned=pinned,
        staged=staged,
        timeout_s=timeout_s,
        capacity_wait_s=capacity_wait_s,
        ceiling=ceiling,
    )
    return submitted, spec


def _launch(
    submitted: Submitted,
    spec: sim_batch.BatchJobSpec,
    *,
    runner: remote_transport.CommandRunner | None,
    sleep: Callable[[float], None],
) -> None:
    """Upload ``spec`` and launch the job. The job id reaches stderr between
    the two, so it is on record before the capacity wait (issue #11486)."""
    config, job_id = submitted.config, submitted.job_id
    try:
        sim_batch.submit_job(config, job_id, spec, runner=runner, progress=False)
    except sim_batch.BatchError as exc:
        raise _batch_common.transport_error(
            job_id, exc, LvsBatchError, _NO_FALLBACK
        ) from exc
    print_diagnostic(
        f"klt lvs: batch job {job_id} submitted to "
        f"{sim_batch.report_job_uri(config, job_id)}"
    )
    try:
        sim_batch.launch_job(config, job_id, runner=runner, sleep=sleep)
    except sim_batch.BatchError as exc:
        raise _batch_common.transport_error(
            job_id, exc, LvsBatchError, _NO_FALLBACK
        ) from exc


def wait_for_job(
    submitted: Submitted,
    *,
    runner: remote_transport.CommandRunner | None,
    sleep: Callable[[float], None],
) -> dict[str, Any]:
    """Poll the job to a terminal state (:func:`klayout_tools.sim_batch.
    poll_status`): the wait a blocking run and ``--attach`` share."""
    try:
        return sim_batch.poll_status(
            submitted.config,
            submitted.job_id,
            runner=runner,
            sleep=sleep,
            progress=False,
        )
    except sim_batch.BatchError as exc:
        raise _batch_common.transport_error(
            submitted.job_id, exc, LvsBatchError, _NO_FALLBACK
        ) from exc


def collect_report(
    submitted: Submitted,
    status: dict[str, Any],
    *,
    runner: remote_transport.CommandRunner | None = None,
) -> dict[str, Any]:
    """The collected report of a job that reached ``status``: the runner's
    ``report.json``, its runner paths re-rooted at the caller's batch root,
    refused unless it describes the staged inputs, bound to the caller's
    checkout and carrying ``environment.remote``. Shared by the blocking run
    and ``--attach``."""
    config, job_id = submitted.config, submitted.job_id
    with tempfile.TemporaryDirectory(prefix="klt-lvs-collect-") as scratch:
        collected = os.path.join(scratch, "outputs")
        _collect(config, job_id, status, collected, runner)
        report = _batch_collect.read_collected_unit_report(
            collected,
            job_id,
            err_cls=LvsBatchError,
            no_fallback=_NO_FALLBACK,
            validate=lambda body: (
                isinstance(body.get("status"), str)
                and isinstance(body.get("provenance"), dict)
            ),
            what="a `klt lvs` report",
        )
        runner_roots = _batch_common.read_runner_roots(collected)
        report = _batch_common.rewrite_runner_paths(
            report, runner_roots, submitted.tree.root
        )
        report = upgrade_legacy_report(report, submitted.pinned)
        verify_staged_inputs(
            report,
            submitted.pinned,
            submitted.staged,
            submitted.tree.root,
            job_id=job_id,
        )
        report = bind_to_caller(
            report,
            layout=os.path.join(submitted.tree.root, submitted.pinned["layout"]),
            reference=os.path.join(submitted.tree.root, submitted.pinned["reference"]),
            spellings=submitted.spellings,
        )
        remote = {
            **sim_batch.batch_environment(config, job_id, status),
            **sim_batch.read_runner_identity(collected),
            "batch_root": submitted.tree.root,
            "input_files": len(submitted.tree.files),
            "input_bytes": submitted.tree.total_bytes,
            "timeout_s": submitted.timeout_s,
            "capacity_wait_s": submitted.capacity_wait_s,
            "job_ceiling": submitted.ceiling,
            "stderr_tail": _batch_collect.remote_stderr_tail(collected),
        }
    environment = report.get("environment")
    report["environment"] = {
        **(environment if isinstance(environment, dict) else {}),
        "remote": remote,
    }
    if remote["stderr_tail"]:
        print_diagnostic(f"klt lvs: runner stderr (tail):\n{remote['stderr_tail']}")
    return report


def run_lvs_batch(
    request: dict[str, Any],
    base_dir: str,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    capacity_wait_s: float = 0.0,
    batch_root: str | None = None,
    batch_include: Sequence[str] = (),
    batch_exclude: Sequence[str] = (),
    runner: remote_transport.CommandRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
    progress: bool | None = None,
) -> dict[str, Any]:
    """Run the LVS ``request`` describes on the batch runner; the same report
    a local ``klt lvs`` writes -- provenance bound to the caller's checkout
    -- plus ``environment.remote``. ``request`` may still carry the
    caller-side ``portable_paths`` and ``batch`` fields; both stay here
    (``batch.capacity_wait_s`` is the caller's ``capacity_wait_s``). A
    request naming no ``reference.pdk`` -- a pin-order library tracked in the
    checkout resolves none -- selects no runner PDK. An explicit ``progress``
    (``--progress`` / ``--no-progress``) is forwarded to the runner's ``klt
    lvs``."""
    with tempfile.TemporaryDirectory(prefix="klt-lvs-batch-") as scratch:
        submitted, spec = _prepare(
            request,
            base_dir,
            scratch,
            timeout_s=timeout_s,
            capacity_wait_s=capacity_wait_s,
            batch_root=batch_root,
            batch_include=batch_include,
            batch_exclude=batch_exclude,
            progress=progress,
        )
        _launch(submitted, spec, runner=runner, sleep=sleep)
        status = wait_for_job(submitted, runner=runner, sleep=sleep)
        return collect_report(submitted, status, runner=runner)


def submit_lvs_batch(
    request: dict[str, Any],
    base_dir: str,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    capacity_wait_s: float = 0.0,
    batch_root: str | None = None,
    batch_include: Sequence[str] = (),
    batch_exclude: Sequence[str] = (),
    runner: remote_transport.CommandRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
    progress: bool | None = None,
) -> dict[str, Any]:
    """:func:`run_lvs_batch` up to and including the launch, then the
    ``status: "submitted"`` payload (:func:`submitted_payload`) instead of a
    report: no polling, no collection (issue #11486)."""
    with tempfile.TemporaryDirectory(prefix="klt-lvs-batch-") as scratch:
        submitted, spec = _prepare(
            request,
            base_dir,
            scratch,
            timeout_s=timeout_s,
            capacity_wait_s=capacity_wait_s,
            batch_root=batch_root,
            batch_include=batch_include,
            batch_exclude=batch_exclude,
            progress=progress,
        )
        _launch(submitted, spec, runner=runner, sleep=sleep)
    return submitted_payload(submitted)


def submitted_payload(submitted: Submitted) -> dict[str, Any]:
    """What a ``--submit-only`` run prints: the job's identity, the fleet it
    went to and the ceiling it was assessed against, as ``klt sim``'s and
    ``klt place-and-route``'s payloads do. ``request_sha256`` hashes the
    ``request.json`` the job carries."""
    config, job_id = submitted.config, submitted.job_id
    encoded = _batch_tree.request_member_bytes(submitted.request)
    return {
        "schema_version": ASYNC_SCHEMA_VERSION,
        "status": "submitted",
        "job_id": job_id,
        "bucket": config.bucket,
        "region": config.region,
        "jobs_prefix": config.jobs_prefix,
        "job_uri": sim_batch.job_uri(config, job_id),
        "launched_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "request_sha256": hashlib.sha256(encoded).hexdigest(),
        "job_ceiling": submitted.ceiling,
    }


__all__ = [
    "ASYNC_SCHEMA_VERSION",
    "BACKEND_ENV",
    "BATCH_REPORT_INPUT_MISMATCH_CODE",
    "BATCH_TREE_FILENAME",
    "BATCH_REQUEST_FILENAME",
    "DEFAULT_TIMEOUT_S",
    "SUPPORTED_BACKENDS",
    "LvsBatchError",
    "Submitted",
    "bind_to_caller",
    "build_job_spec",
    "build_tarball",
    "collect_report",
    "package",
    "resolve_backend",
    "resolve_capacity_wait_s",
    "run_lvs_batch",
    "staged_digests",
    "submit_lvs_batch",
    "submitted_payload",
    "verify_staged_inputs",
    "wait_for_job",
]
