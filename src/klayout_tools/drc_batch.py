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
   files under the root -- except a layout given as a digest-pinned URL, which
   the job fetches itself (:mod:`._drc_batch_release_input`, issue #12363).
   Host-path fields (``pdk_root``, ``klayout_binary``, ``keep_deck_artifacts``)
   are refused before any S3 write, naming the field.
   ``output`` stays a caller-side copy of the collected report, and
   ``portable_paths`` (issue #9007) is applied to it on this host, never
   sent: the extracted tree has no repository, so only the caller can write
   the repo-relative forms a local run does. One field is not forwarded as
   the caller left it: with ``engine`` ``klayout`` or ``both`` and no
   ``timeout_s`` stated, that budget is derived from ``--batch-timeout-s``
   (:func:`derived_deck_timeout_s`, issue #11420) rather than left to the
   runner's own local default.
2. **What runs.** ``klt drc request.json`` on the runner under ``timeout``
   (``--batch-timeout-s``), with ``KLT_DRC_BACKEND=local`` so it cannot
   recurse. Before it starts, the job command refuses a runner whose klt
   predates a request field's floor (:mod:`._drc_batch_runner_floor`, issue
   #11421) and checks a deck pin (``expect_deck_hash``) against the runner's
   own deck, on either engine (:mod:`._drc_batch_deck_pin`); the pin is
   asserted again on the report. Verdict exits (3 violations, 4 no verdict)
   finish the job; the report carries them. The job command and
   :class:`DrcBatchError` live in :mod:`._drc_batch_job`.
3. **What comes back.** The runner's report becomes this run's report, with
   runner scratch paths rewritten to the caller's root and
   ``environment.remote`` added; a ``portable_paths`` request is then applied
   to it on this host.
4. **No fallback, ever.** Every batch failure is a :class:`DrcBatchError`
   (exit 1, a ``batch_*`` code where the transport assigns one) naming the job
   id; nothing here runs DRC on this host.
5. **A stopped run keeps what it finished** (issue #9786). The runner's curated
   engine checkpoints each completed rule to ``drc-checkpoint.ndjson``
   (:mod:`klayout_tools.drc_checkpoint`); when the job fails -- ``timeout``
   killed ``klt drc``, or the fleet watchdog did -- the collected checkpoint
   becomes a ``klt.drc.partial/1`` artifact written beside ``--output`` (else
   to the temp dir), and ``error.details.partial_report`` names it. The error
   itself -- message, ``code``, exit 1 -- is the one the job always raised.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import os
import tempfile
import time
from collections.abc import Callable, Sequence
from typing import Any

from . import (
    _batch_collect,
    _batch_common,
    _batch_tree,
    _drc_batch_release_input,
    drc_checkpoint,
    remote_transport,
    sim_batch,
    sim_batch_job_timeout,
)
from ._batch_tree import BATCH_REQUEST_FILENAME as BATCH_REQUEST_FILENAME
from ._batch_tree import write_request_tarball as build_tarball
from ._broken_pipe import print_diagnostic
from ._drc_batch_job import (
    BACKEND_ENV,
    BATCH_TREE_FILENAME,
    DrcBatchError,
    build_job_spec,
)
from ._drc_batch_runner_floor import submit_refusal
from .sim_errors import SimError

SUPPORTED_BACKENDS = ("local", "batch")

#: Default ``--batch-timeout-s``: 50 minutes, so the default job (timeout plus
#: the batch overhead) fits the fleet's default 3600 s whole-job ceiling.
DEFAULT_TIMEOUT_S = 3000.0

#: The engines whose ``klayout`` subprocesses the request's ``timeout_s``
#: bounds; the curated engine ignores the field.
DECK_ENGINES = ("klayout", "both")

#: The share of ``--batch-timeout-s`` that bounds each ``klayout`` subprocess
#: when a batch request states no ``timeout_s`` (issue #11420). The parser's
#: default is ``None``, never the local 300 s, so an unstated budget is known
#: to be unstated here; the remainder is the runner's own ``klt drc`` work
#: around the deck (hashing the upload, resolving the PDK, writing the
#: report), so a slow deck meets its own actionable timeout before the job's
#: opaque kill. It bounds *each* subprocess: ``repeat``, ``negative_control``
#: and ``engine: both`` run several, and ``--batch-timeout-s`` still bounds
#: them all together.
DECK_TIMEOUT_SHARE = 0.9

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
#: Request fields applied on this host to the collected report, so never sent
#: to the runner: ``output`` is written here, ``omit_deck_output`` (#11117) is
#: applied here, and ``portable_paths`` (#9007) rewrites the report here once
#: its runner paths are re-rooted under the caller's checkout (its repository).
CALLER_SIDE_FIELDS = ("output", "portable_paths", "omit_deck_output")

_NO_FALLBACK = "(no local fallback: DRC was not run on this host)"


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


def derived_deck_timeout_s(batch_timeout_s: float) -> float:
    """Each ``klayout`` subprocess's budget for a request that states no
    ``timeout_s``: :data:`DECK_TIMEOUT_SHARE` of ``--batch-timeout-s`` --
    strictly below it, and following a non-default value."""
    return batch_timeout_s * DECK_TIMEOUT_SHARE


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
    (:data:`CALLER_SIDE_FIELDS`) dropped."""
    refused = [key for key in REFUSED_PATH_FIELDS if request.get(key) is not None]
    if refused:
        raise DrcBatchError(
            f"{', '.join(refused)} cannot apply to --backend batch: it names a "
            "path on this host, and only the report comes back from the "
            "runner; drop it, or use --backend local"
        )
    release, anchor, what = _drc_batch_release_input.resolve_layout(request, base_dir)
    root = _batch_tree.resolve_root(
        anchor, batch_root, what=what, err_cls=DrcBatchError
    )
    files = _batch_tree.tracked_files(root, err_cls=DrcBatchError)
    selected = _batch_tree.select_files(files, include, exclude)
    tracked, chosen = set(files), set(selected)

    runner_request = {
        key: value for key, value in request.items() if key not in CALLER_SIDE_FIELDS
    }
    for key in INPUT_FILE_FIELDS:
        if request.get(key) is None or (release and key == "file"):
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
        if key == "negative_control":  # the other layout stream the runner reads
            _batch_tree.require_layout(_abs(request[key], base_dir), DrcBatchError)
        runner_request[key] = rel

    tree = _batch_tree.measure_tree_within_cap(
        root, selected, err_cls=DrcBatchError, max_bytes=max_bytes
    )
    return tree, _drc_batch_release_input.runner_request(release, runner_request)


def _with_deck_timeout(
    runner_request: dict[str, Any], batch_timeout_s: float
) -> dict[str, Any]:
    """``runner_request`` with a ``timeout_s`` for the ``klayout`` engine
    when the caller stated none (issue #11420): derived from
    ``--batch-timeout-s``, instead of the runner's own local 300 s default --
    which used to cut a large layout off five minutes in, after the capacity
    wait. A stated value (``300`` included) and the curated engine, which
    ignores the field, pass through unchanged."""
    if runner_request.get("timeout_s") is not None:
        return runner_request
    if runner_request.get("engine") not in DECK_ENGINES:
        return runner_request
    return {
        **runner_request,
        "timeout_s": derived_deck_timeout_s(batch_timeout_s),
    }


# --------------------------------------------------------------------------- #
# Partial results of a stopped run (issue #9786)
# --------------------------------------------------------------------------- #


def _collect(
    config: sim_batch.BatchConfig,
    job_id: str,
    status: dict[str, Any],
    collected: str,
    request: dict[str, Any],
    base_dir: str,
    runner: remote_transport.CommandRunner | None,
) -> None:
    """Collect ``outputs/``. A job that did not finish ``done`` raises exactly
    the error it always did -- same message prefix, ``code`` and exit -- plus
    the partial artifact :func:`_with_partial` recovered, if any."""
    try:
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
    except DrcBatchError as exc:
        enriched = _with_partial(exc, collected, request, base_dir, job_id)
        if enriched is exc:
            raise
        raise enriched from exc


def _partial_path(request: dict[str, Any], base_dir: str, job_id: str) -> str:
    """Beside ``output`` as ``<stem>.partial.json``, else in the temp dir."""
    output = request.get("output")
    if isinstance(output, str) and output:
        return f"{os.path.splitext(_abs(output, base_dir))[0]}.partial.json"
    return os.path.join(tempfile.gettempdir(), f"klt-{job_id}.partial.json")


def _with_partial(
    exc: DrcBatchError,
    collected: str,
    request: dict[str, Any],
    base_dir: str,
    job_id: str,
) -> DrcBatchError:
    """``exc`` with the run's completed-rule findings attached, or ``exc``
    itself when there is nothing to recover: no rule had completed, or the
    engine is not the curated one (``klayout`` / ``both`` do not checkpoint).
    A timeout without a checkpoint may get :func:`_predating_runner`'s note. The
    artifact (:func:`drc_checkpoint.read_partial`) is written to
    :func:`_partial_path`; its path and a rule-count summary join
    ``error.details`` (``partial_report``, ``partial_rules``). A failure to
    write it is reported there too, never raised over the original error."""
    if request.get("engine") not in (None, "curated"):
        return exc
    artifact = drc_checkpoint.read_partial(
        os.path.join(collected, drc_checkpoint.CHECKPOINT_FILENAME),
        request={
            key: value
            for key, value in request.items()
            if key not in CALLER_SIDE_FIELDS
        },
        job_id=job_id,
    )
    if artifact is None:
        return _predating_runner(exc, collected, job_id)
    rules = artifact["rules"]
    details = {
        **exc.details,
        "partial_rules": {
            **{key: len(rules[key]) for key in ("completed", "skipped", "pending")},
            "interrupted": rules["interrupted"],
        },
    }
    path = _partial_path(request, base_dir, job_id)
    try:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(artifact, handle, indent=2)
            handle.write("\n")
    except OSError as err:
        details["partial_report_error"] = f"cannot write {path}: {err}"
        note = f"partial results were recovered but {details['partial_report_error']}"
    else:
        details["partial_report"] = path
        note = (
            f"partial results ({len(rules['completed']) + len(rules['skipped'])} "
            f"rules finished, {len(rules['pending'])} pending, "
            f"{artifact['violation_count']} violation(s)) saved to {path}; rerun "
            "the pending rules with --rules (continuation.rules in that file)"
        )
    return DrcBatchError(
        f"{exc}\n{note}", code=exc.code, job_id=job_id, details=details
    )


def _predating_runner(exc: DrcBatchError, collected: str, job_id: str) -> DrcBatchError:
    """Add the missing-checkpoint explanation only to a timeout from a runner
    known to predate the checkpoint. Return the original error otherwise."""
    if exc.code != _batch_common.BATCH_JOB_TIMEOUT_CODE:
        return exc
    runner = sim_batch.read_runner_identity(collected).get("runner_klt_version")
    if not drc_checkpoint.runner_predates(runner):
        return exc
    why = drc_checkpoint.predates_note(runner)
    return DrcBatchError(
        f"{exc}\nno partial results: {why}",
        code=exc.code,
        job_id=job_id,
        details={**exc.details, "partial_report_error": why},
    )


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
    runner_request = _with_deck_timeout(runner_request, timeout_s)
    config = _batch_common.resolve_batch_config(
        pdk, timeout_s, DrcBatchError, _NO_FALLBACK
    )
    if why := submit_refusal(request, config.runner_images):  # issue #11421
        raise DrcBatchError(
            f"backend 'batch' refused before submission: {why} {_NO_FALLBACK}",
            code=sim_batch.BATCH_RUNNER_FEATURE_CODE,
        )
    config = dataclasses.replace(config, capacity_wait_s=capacity_wait_s)
    ceiling = sim_batch_job_timeout.check_single_unit_job_ceiling(
        config,
        timeout_s,
        verb="drc",
        timeout_flag="--batch-timeout-s",
        err_cls=DrcBatchError,
        no_fallback=_NO_FALLBACK,
        enforce=True,
    )
    job_id = _batch_common.make_job_id("drc")
    release = _drc_batch_release_input.from_request(request)  # issue #12363

    with tempfile.TemporaryDirectory(prefix="klt-drc-batch-") as scratch:
        tarball = os.path.join(scratch, BATCH_TREE_FILENAME)
        build_tarball(tree, runner_request, tarball)
        spec = build_job_spec(
            tarball_path=tarball,
            pdk=pdk,
            timeout_s=timeout_s,
            version_check=config.runner_version_check,
            request=runner_request,
            release=release,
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
        _collect(config, job_id, status, collected, request, base_dir, runner)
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
        _drc_batch_release_input.record(release, report, remote, job_id)
    environment = report.get("environment")
    report["environment"] = {
        **(environment if isinstance(environment, dict) else {}),
        "remote": remote,
    }
    if remote["stderr_tail"]:
        print_diagnostic(f"klt drc: runner stderr (tail):\n{remote['stderr_tail']}")
    return report


__all__ = [
    "BACKEND_ENV",
    "DEFAULT_TIMEOUT_S",
    "DECK_ENGINES",
    "DECK_TIMEOUT_SHARE",
    "SUPPORTED_BACKENDS",
    "DrcBatchError",
    "build_job_spec",
    "build_tarball",
    "derived_deck_timeout_s",
    "package",
    "resolve_backend",
    "resolve_capacity_wait_s",
    "run_drc_batch",
]
