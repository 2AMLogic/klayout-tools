"""``klt drc --backend batch``: run one layout's DRC on the batch runner
(issue #8360).

A host that must not run DRC itself passes ``--backend batch`` (or sets
``KLT_DRC_BACKEND=batch``) and the run is shipped to the same S3 job contract
``klt sim``, ``klt netlist`` and ``klt extract`` already use. Like
:mod:`klayout_tools.extract_batch`, **this module owns no transport of its
own**: submit, launch (and the capacity wait), poll, collect, the
runner-version preflight and the fleet-config / job-ceiling resolution are all
:mod:`klayout_tools.sim_batch`'s, and the git-tracked input tree is
:mod:`klayout_tools._batch_tree`'s. What is DRC-specific:

1. **What is uploaded.** One ``tree.tar.gz`` of the git-tracked files under
   the layout's repository (``--batch-root`` to narrow), plus a generated
   ``request.json`` -- a ``klt.drc.request/1`` document the runner executes
   verbatim, built from the caller's request field for field. The layout and
   every input-file field (``deck_file``, ``waivers_file``,
   ``negative_control``, ``expect_rule_categories_file``) must be tracked
   files under the root; host-path fields (``pdk_root``, ``klayout_binary``,
   ``keep_deck_artifacts``) are refused before any S3 write, naming the field.
   ``output`` stays a caller-side copy of the collected report.
2. **What runs.** ``klt drc request.json`` on the runner under ``timeout``
   (``--batch-timeout-s``), with ``KLT_DRC_BACKEND=local`` so it cannot
   recurse. The deck pin (``expect_deck_hash``) travels in the request, so a
   runner whose deck hashes differently fails with the deck-pin error itself.
   A verdict exit (3 violations, 4 no verdict) is a finished job: the verdict
   is in the report, and the exit code is recomputed from it here.
3. **What comes back.** The runner's report becomes this run's report, with
   runner scratch paths rewritten to the caller's root and
   ``environment.remote`` added.
4. **No fallback, ever.** Every batch failure is a :class:`DrcBatchError`
   (exit 1, a ``batch_*`` code where the transport assigns one) naming the job
   id; nothing here runs DRC on this host.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import math
import os
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from typing import Any

from . import (
    _batch_collect,
    _batch_common,
    _batch_tree,
    _warn,
    remote_transport,
    sim_batch,
)
from .drc import DrcError
from .sim_errors import SimError

#: ``--backend`` > ``$KLT_DRC_BACKEND`` > ``local``. A dedicated variable, as
#: for ``klt extract``: a host's blanket sim default must not reroute DRC.
BACKEND_ENV = "KLT_DRC_BACKEND"
SUPPORTED_BACKENDS = ("local", "batch")

#: Default ``--batch-timeout-s``: 50 minutes, so the default job (timeout plus
#: the batch overhead) fits the fleet's default 3600 s whole-job ceiling.
DEFAULT_TIMEOUT_S = 3000.0

BATCH_TREE_FILENAME = "tree.tar.gz"
BATCH_REQUEST_FILENAME = "request.json"
BATCH_JOB_TOOL = "klayout"

#: Request fields naming an input file: must be git-tracked under the root.
INPUT_FILE_FIELDS = (
    "file",
    "deck_file",
    "expect_rule_categories_file",
    "negative_control",
    "waivers_file",
)
#: Request fields naming a host path the runner cannot see or return.
REFUSED_PATH_FIELDS = ("keep_deck_artifacts", "klayout_binary", "pdk_root")
#: Request fields applied on this host to the collected report.
CALLER_SIDE_FIELDS = ("output",)

_NO_FALLBACK = "(no local fallback: DRC was not run on this host)"


class DrcBatchError(DrcError):
    """A :class:`~klayout_tools.drc.DrcError` that also carries the batch
    job id and the transport's ``details``, as :class:`ExtractError` does on
    the extract batch path. ``code`` becomes the envelope's ``error.code``."""

    def __init__(
        self,
        message: str = "",
        code: str | None = None,
        job_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code)
        self.job_id = job_id
        self.details = {**(details or {}), **({"job_id": job_id} if job_id else {})}


def resolve_backend(flag: str | None) -> str:
    """``--backend`` > ``$KLT_DRC_BACKEND`` > ``"local"``."""
    return _batch_common.resolve_backend_value(
        flag, BACKEND_ENV, SUPPORTED_BACKENDS, DrcBatchError
    )


def resolve_capacity_wait_s(flag: float | None, batch_spec: Any) -> float:
    """``--wait-for-capacity`` > the request's ``batch.capacity_wait_s`` >
    ``0``, validated by ``klt sim``'s own knob parser."""
    if batch_spec is not None and not isinstance(batch_spec, dict):
        raise DrcBatchError("`klt drc` request field 'batch' must be a JSON object")
    spec = dict(batch_spec or {})
    unknown = sorted(set(spec) - {"capacity_wait_s"})
    if unknown:
        raise DrcBatchError(
            f"`klt drc` request field 'batch' has unknown key(s) {', '.join(unknown)}"
            " (only capacity_wait_s is supported)"
        )
    if flag is not None:
        spec["capacity_wait_s"] = flag
    try:
        return sim_batch.resolve_capacity_wait_s(spec)
    except SimError as exc:
        raise DrcBatchError(
            str(exc).replace("request.batch", "--wait-for-capacity / batch")
        ) from exc


# --------------------------------------------------------------------------- #
# Request and input tree
# --------------------------------------------------------------------------- #


def _abs(path: str, base_dir: str) -> str:
    return path if os.path.isabs(path) else os.path.join(base_dir, path)


def package(
    request: dict[str, Any],
    base_dir: str,
    *,
    batch_root: str | None,
    include: Sequence[str],
    exclude: Sequence[str],
    max_bytes: int | None = None,
) -> tuple[_batch_tree.TrackedTree, dict[str, Any]]:
    """Validate ``request`` (a ``klt.drc.request/1`` body) and select the input
    tree, **without** building the archive. Returns the tree and the runner
    request: every input path made root-relative, caller-side fields
    dropped."""
    refused = [key for key in REFUSED_PATH_FIELDS if request.get(key) is not None]
    if refused:
        raise DrcBatchError(
            f"{', '.join(refused)} cannot apply to --backend batch: it names a "
            "path on this host, and only the report comes back from the "
            "runner; drop it, or use --backend local"
        )
    layout = request.get("file")
    if not isinstance(layout, str) or not layout:
        raise DrcBatchError("--backend batch requires an input layout file")
    layout = _abs(layout, base_dir)
    if not os.path.isfile(layout):
        raise DrcBatchError(f"layout file not found: {layout}")
    root = _batch_tree.resolve_root(
        layout, batch_root, what="layout", err_cls=DrcBatchError
    )
    files = _batch_tree.tracked_files(root, err_cls=DrcBatchError)
    selected = _batch_tree.select_files(files, include, exclude)
    tracked, chosen = set(files), set(selected)

    runner_request = {
        key: value for key, value in request.items() if key not in CALLER_SIDE_FIELDS
    }
    for key in INPUT_FILE_FIELDS:
        if request.get(key) is None:
            continue
        rel = _batch_tree.relative_tracked(
            _abs(request[key], base_dir),
            root,
            tracked,
            what=key,
            flag="",
            err_cls=DrcBatchError,
        )
        _batch_tree.require_selected(rel, chosen, what=key, err_cls=DrcBatchError)
        runner_request[key] = rel

    tree = _batch_tree.measure_tree(root, selected)
    cap = max_bytes if max_bytes is not None else _batch_tree.MAX_BATCH_TREE_BYTES
    if tree.total_bytes > cap:
        raise DrcBatchError(
            f"--backend batch input tree under {root} is {tree.total_bytes} bytes "
            f"uncompressed across {len(tree.files)} git-tracked files, above the "
            f"{cap}-byte cap; pass a narrower --batch-root, or select the "
            "needed files with --batch-include <glob> / --batch-exclude <glob>",
            code=_batch_tree.BATCH_INPUT_TOO_LARGE_CODE,
        )
    return tree, runner_request


def build_tarball(
    tree: _batch_tree.TrackedTree, runner_request: dict[str, Any], path: str
) -> None:
    """The tracked files plus the generated ``request.json`` member."""
    body = json.dumps(runner_request, indent=2, sort_keys=True).encode("utf-8")
    _batch_tree.write_tarball(
        tree.root, tree.files, path, extra_members={BATCH_REQUEST_FILENAME: body}
    )


def build_job_spec(
    *,
    tarball_path: str,
    pdk: str,
    timeout_s: float,
    client_version: str | None = None,
    version_check: str = "enforce",
) -> sim_batch.BatchJobSpec:
    """The DRC job: runner-version preflight, extract the tree, run ``klt drc
    request.json`` there under ``timeout`` (report to ``report.json``, stderr
    teed to ``stderr.log``). Exit 3/4 are verdicts carried by the report, so
    they finish the job ``done``; any other non-zero exit fails it."""
    command = _batch_common.build_job_command(
        tree_member=BATCH_TREE_FILENAME,
        run=(
            f"{BACKEND_ENV}=local timeout --kill-after=30 "
            f"{int(math.ceil(timeout_s))} "
            f"klt drc {BATCH_REQUEST_FILENAME} --format json"
        ),
        err_cls=DrcBatchError,
        stdout_target=sim_batch.BATCH_REPORT_FILENAME,
        client_version=client_version,
        version_check=version_check,
        tree_root_subdir="",
        extra_tail="case $rc in 3|4) rc=0;; esac",
    )
    return _batch_common.build_job_spec(
        cmd=command,
        tool=BATCH_JOB_TOOL,
        pdk_variant=pdk,
        tree_member=BATCH_TREE_FILENAME,
        tree_label="layout tree",
        tarball_path=tarball_path,
        timeout_s=timeout_s,
    )


# --------------------------------------------------------------------------- #
# Config and ceiling
# --------------------------------------------------------------------------- #


def _check_ceiling(config: sim_batch.BatchConfig, timeout_s: float) -> dict[str, Any]:
    """``sim_batch``'s pre-submit whole-job ceiling assessment, acted on before
    any S3 write: refused under ``job_ceiling_check: enforce``, else warned."""
    assessment = sim_batch._assess_job_ceiling(
        unit_count=1, per_unit_timeout_s=timeout_s, config=config
    )
    if not assessment["exceeds_ceiling"]:
        return assessment
    ceiling = assessment["max_job_seconds"]
    message = (
        f"drc job bound {assessment['job_bound_s']:g}s (--batch-timeout-s "
        f"{timeout_s:g} + {assessment['overhead_s']:g}s overhead) exceeds the "
        f"fleet's whole-job ceiling of {ceiling:g}s (max_job_seconds from "
        f"{assessment['max_job_seconds_source']}); a job still running at the "
        f"ceiling is killed. Raise the fleet's max_job_seconds "
        f"(${sim_batch.MAX_JOB_SECONDS_ENV}), or lower --batch-timeout-s to at "
        f"most {max(0.0, ceiling - assessment['overhead_s']):g}"
    )
    if assessment["check"] == "enforce":
        raise DrcBatchError(
            f"backend 'batch' refused before submission: {message} {_NO_FALLBACK}",
            code=sim_batch.BATCH_JOB_CEILING_CODE,
        )
    _warn.warn(f"klt drc: warning: {message}")
    return assessment


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def run_drc_batch(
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
) -> dict[str, Any]:
    """Run the DRC ``request`` describes on the batch runner; the same report
    a local ``klt drc`` writes, plus ``environment.remote``."""
    if timeout_s <= 0:
        raise DrcBatchError(f"--batch-timeout-s must be positive (got {timeout_s})")
    pdk = request.get("pdk")
    if not pdk:
        raise DrcBatchError(
            "--backend batch requires --pdk (it selects the runner image and the "
            "runner's PDK, e.g. --pdk sky130A)"
        )
    tree, runner_request = package(
        request,
        base_dir,
        batch_root=batch_root,
        include=batch_include,
        exclude=batch_exclude,
    )
    config = _batch_common.resolve_batch_config(
        pdk, timeout_s, DrcBatchError, _NO_FALLBACK
    )
    config = dataclasses.replace(config, capacity_wait_s=capacity_wait_s)
    ceiling = _check_ceiling(config, timeout_s)
    job_id = _batch_common.make_job_id("drc")

    with tempfile.TemporaryDirectory(prefix="klt-drc-batch-") as scratch:
        tarball = os.path.join(scratch, BATCH_TREE_FILENAME)
        build_tarball(tree, runner_request, tarball)
        spec = build_job_spec(
            tarball_path=tarball,
            pdk=pdk,
            timeout_s=timeout_s,
            version_check=config.runner_version_check,
        )
        try:
            sim_batch.submit_job(config, job_id, spec, runner=runner, progress=False)
            sim_batch.launch_job(config, job_id, runner=runner, sleep=sleep)
            status = sim_batch.poll_status(
                config, job_id, runner=runner, sleep=sleep, progress=False
            )
        except sim_batch.BatchError as exc:
            raise _batch_common.transport_error(
                job_id, exc, DrcBatchError, _NO_FALLBACK
            ) from exc
        collected = os.path.join(scratch, "outputs")
        _batch_collect.collect(
            config,
            job_id,
            status,
            collected,
            runner=runner,
            err_cls=DrcBatchError,
            no_fallback=_NO_FALLBACK,
            job_failure=functools.partial(
                _batch_common.job_failure,
                err_cls=DrcBatchError,
                no_fallback=_NO_FALLBACK,
            ),
        )
        report = _batch_collect.read_collected_unit_report(
            collected,
            job_id,
            err_cls=DrcBatchError,
            no_fallback=_NO_FALLBACK,
            validate=lambda body: isinstance(body.get("status"), str),
            what="a `klt drc` report",
        )
        runner_roots = _batch_common.read_runner_roots(collected)
        report = _batch_common.rewrite_runner_paths(report, runner_roots, tree.root)
        remote = {
            **sim_batch._batch_environment(config, job_id, status),
            **sim_batch._read_runner_identity(collected),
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
        print(
            f"klt drc: runner stderr (tail):\n{remote['stderr_tail']}", file=sys.stderr
        )
    return report


__all__ = [
    "BACKEND_ENV",
    "DEFAULT_TIMEOUT_S",
    "SUPPORTED_BACKENDS",
    "DrcBatchError",
    "build_job_spec",
    "build_tarball",
    "package",
    "resolve_backend",
    "resolve_capacity_wait_s",
    "run_drc_batch",
]
