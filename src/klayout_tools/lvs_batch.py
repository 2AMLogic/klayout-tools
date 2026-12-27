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
   every input path made root-relative. The first route carries the shape
   the issue reported: the inline-extraction ``layout.file`` form (with or
   without ``layout.abstract_cells``) against a
   ``reference.form: "gate-level-verilog"`` reference, on the ``klayout``
   engine. ``layout.netlist``, the other engines and the other reference
   forms are refused before any S3 write, as are ``reference.pdk_root`` and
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
"""

from __future__ import annotations

import dataclasses
import functools
import os
import tempfile
import time
from collections.abc import Callable, Sequence
from typing import Any

from . import (
    _batch_collect,
    _batch_common,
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
from .lvs_batch_report import (
    BATCH_REPORT_INPUT_MISMATCH_CODE,
    bind_to_caller,
    staged_digests,
    upgrade_legacy_report,
    verify_staged_inputs,
)
from .sim_errors import SimError

#: ``--backend`` > ``$KLT_LVS_BACKEND`` > ``local``. A dedicated variable, as
#: for ``klt drc``/``klt extract``: a host's blanket sim default must not
#: reroute LVS.
SUPPORTED_BACKENDS = ("local", "batch")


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
    job_id = _batch_common.make_job_id("lvs")

    with tempfile.TemporaryDirectory(prefix="klt-lvs-batch-") as scratch:
        tarball = os.path.join(scratch, BATCH_TREE_FILENAME)
        build_tarball(tree, runner_request, tarball)
        staged = staged_digests(
            tarball,
            [
                pinned["layout"],
                pinned["reference"],
                *pinned["verilog"],
                *pinned["pin_order_files"],
                *(
                    m
                    for members in pinned["pin_order_includes"].values()
                    for m in members
                ),
            ],
            err_cls=LvsBatchError,
        )
        spec = build_job_spec(
            tarball_path=tarball,
            pdk=pdk,
            timeout_s=timeout_s,
            version_check=config.runner_version_check,
            progress=progress,
        )
        try:
            sim_batch.submit_job(config, job_id, spec, runner=runner, progress=False)
            sim_batch.launch_job(config, job_id, runner=runner, sleep=sleep)
            status = sim_batch.poll_status(
                config, job_id, runner=runner, sleep=sleep, progress=False
            )
        except sim_batch.BatchError as exc:
            raise _batch_common.transport_error(
                job_id, exc, LvsBatchError, _NO_FALLBACK
            ) from exc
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
        report = _batch_common.rewrite_runner_paths(report, runner_roots, tree.root)
        report = upgrade_legacy_report(report, pinned)
        verify_staged_inputs(report, pinned, staged, tree.root, job_id=job_id)
        report = bind_to_caller(
            report,
            layout=os.path.join(tree.root, pinned["layout"]),
            reference=os.path.join(tree.root, pinned["reference"]),
            spellings=spellings,
        )
        remote = {
            **sim_batch.batch_environment(config, job_id, status),
            **sim_batch.read_runner_identity(collected),
            "batch_root": tree.root,
            "input_files": len(tree.files),
            "input_bytes": tree.total_bytes,
            "timeout_s": timeout_s,
            "capacity_wait_s": capacity_wait_s,
            "job_ceiling": ceiling,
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


__all__ = [
    "BACKEND_ENV",
    "BATCH_REPORT_INPUT_MISMATCH_CODE",
    "BATCH_TREE_FILENAME",
    "BATCH_REQUEST_FILENAME",
    "DEFAULT_TIMEOUT_S",
    "SUPPORTED_BACKENDS",
    "LvsBatchError",
    "bind_to_caller",
    "build_job_spec",
    "build_tarball",
    "package",
    "resolve_backend",
    "resolve_capacity_wait_s",
    "run_lvs_batch",
    "staged_digests",
    "verify_staged_inputs",
]
