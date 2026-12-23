"""``klt extract --backend batch``: run a long extraction on the batch runner
(issue #4613).

A host that must not run a long whole-layout extraction itself passes
``--backend batch`` (or sets ``KLT_EXTRACT_BACKEND=batch``), and the run is
shipped to the same S3 job contract ``klt sim`` and ``klt netlist`` already
use. Like :mod:`klayout_tools.netlist_batch`, **this module owns no transport
of its own**: submit, launch, poll, collect, the runner-version preflight and
the fleet-config / job-ceiling resolution are all :mod:`klayout_tools.sim_batch`'s,
and the git-tracked input tree is :mod:`klayout_tools._batch_tree`'s. What is
extract-specific:

1. **What is uploaded.** One ``tree.tar.gz`` of the git-tracked files under
   the layout's repository (``--batch-root`` to narrow), plus a generated
   ``request.json`` -- a ``klt.extract.request/1`` document the runner executes
   verbatim. The layout and every input-file field (``def_pins``,
   ``def_net_connections``, ``net_names_from_lvs``, ``abstract_cell_lef``)
   must be tracked files under the root. A caller-supplied ``pdk_root`` and
   subcircuit slicing (``subcircuit``, ``subcircuit_output``) require the
   local backend. ``spef`` is accepted: the runner writes
   it to a fixed name beside the netlist and the client writes it to the
   caller's path.
2. **What runs.** ``klt extract request.json`` on the runner, wrapped in
   ``timeout`` for the request's extract timeout (``--timeout-s``), with
   ``progress`` forced on and ``KLT_EXTRACT_BACKEND=local`` so the runner
   cannot recurse. stderr (the ``--progress`` stage lines and heartbeat) is
   teed to ``stderr.log`` and returned.
3. **What comes back.** The netlist is written to ``-o``, the SPEF (when the
   request carries ``spef``) to the caller's ``spef`` path -- each checked
   against the hash the runner reported -- and the runner's report becomes
   this run's report, with runner scratch paths rewritten to the caller's
   root and ``environment.remote`` added.
4. **The ceiling is honest.** ``timeout_seconds`` is the extract timeout plus
   the batch overhead, never capped client-side; one above the fleet's
   ``max_job_seconds`` goes through
   :func:`klayout_tools.sim_batch_job_timeout.check_single_unit_job_ceiling`
   (``klt drc``'s check too) and is refused (or warned about) before any S3
   write, naming the setting to raise.
5. **No fallback, ever.** Every batch failure is an :class:`ExtractError`
   (exit 1) naming the job id; nothing here runs the extraction on this host.
"""

from __future__ import annotations

import functools
import math
import os
import tempfile
import time
from collections.abc import Callable, Sequence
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
from .extract_base import REQUEST_SCHEMA
from .extract_batch_files import (
    BATCH_NETLIST_FILENAME,
    BATCH_SPEF_FILENAME,
    checked_spef,
    spef_envelope,
    write_collected,
)
from .extract_netlist_target import default_output_path
from .extract_output_paths import scope_batch_report
from .extract_spef import ExtractError

#: ``--backend`` > ``$KLT_EXTRACT_BACKEND`` > ``local``. A dedicated variable,
#: not ``$KLT_SIM_BACKEND``: a dispatch host's blanket sim default would
#: otherwise reroute every short extraction (including ones with no ``--pdk``
#: or an untracked layout) to the fleet.
BACKEND_ENV = "KLT_EXTRACT_BACKEND"
SUPPORTED_BACKENDS = ("local", "batch")

#: Default ``--timeout-s``: 50 minutes, so the default job (timeout plus the
#: batch overhead) fits the fleet's default 3600 s whole-job ceiling.
DEFAULT_TIMEOUT_S = 3000.0

BATCH_TREE_FILENAME = "tree.tar.gz"
BATCH_REQUEST_FILENAME = "request.json"
BATCH_JOB_TOOL = "klayout"

#: Request fields that name an input file: must be git-tracked under the root.
_INPUT_FILE_FIELDS = ("def_net_connections", "def_pins", "net_names_from_lvs")
_INPUT_FILE_LIST_FIELDS = ("abstract_cell_lef",)
#: Request fields that require the local backend.
_LOCAL_ONLY_FIELDS = ("pdk_root", "subcircuit", "subcircuit_output")
#: Argv-form flags the batch backend forwards. Anything else set on the argv
#: form is refused: put it in a request document, which is forwarded whole.
ARGV_FORWARDED = ("file", "deck", "top", "pdk", "parasitics", "no_netlist")

_NO_FALLBACK = "(no local fallback: the extraction was not run on this host)"


def resolve_backend(flag: str | None) -> str:
    """``--backend`` > ``$KLT_EXTRACT_BACKEND`` > ``"local"``."""
    return _batch_common.resolve_backend_value(
        flag, BACKEND_ENV, SUPPORTED_BACKENDS, ExtractError
    )


# --------------------------------------------------------------------------- #
# Request and input tree
# --------------------------------------------------------------------------- #


def argv_request(args_values: dict[str, Any]) -> dict[str, Any]:
    """The runner request for an argv-form invocation (``file`` plus the
    :data:`ARGV_FORWARDED` flags and ``--deck-option`` pairs)."""

    request: dict[str, Any] = {"schema": REQUEST_SCHEMA}
    for key in ARGV_FORWARDED:
        value = args_values.get(key)
        if value not in (None, False):
            request[key] = value
    if args_values.get("deck_options"):
        request["deck_options"] = args_values["deck_options"]
    return request


def _abs(path: str, base_dir: str) -> str:
    return path if os.path.isabs(path) else os.path.join(base_dir, path)


def _checked_layout(request: dict[str, Any], base_dir: str) -> str:
    """Reject local-only fields and return the absolute path to the input layout."""
    refused = [key for key in _LOCAL_ONLY_FIELDS if request.get(key) is not None]
    if refused:
        raise ExtractError(
            f"{', '.join(refused)} cannot apply to --backend batch: the runner "
            "uses its own PDK and does not return a subcircuit deck. "
            "Omit the listed fields or use --backend local"
        )
    layout = request.get("file")
    if not isinstance(layout, str) or not layout:
        raise ExtractError("--backend batch requires an input layout file")
    layout = _abs(layout, base_dir)
    if not os.path.isfile(layout):
        raise ExtractError(f"layout file not found: {layout}", carried=(layout,))
    return layout


def _root_relative_request(
    request: dict[str, Any],
    base_dir: str,
    layout: str,
    root: str,
    tracked: set[str],
    selected: set[str],
) -> dict[str, Any]:
    """``request`` with the layout and every input-file field made
    root-relative; each must be a tracked, selected file under ``root``."""
    runner_request = dict(request)

    def _input(path: str, what: str) -> str:
        rel = _batch_tree.relative_tracked(
            _abs(path, base_dir),
            root,
            tracked,
            what=what,
            flag="",
            err_cls=ExtractError,
        )
        _batch_tree.require_selected(rel, selected, what=what, err_cls=ExtractError)
        return rel

    runner_request["file"] = _input(layout, "layout")
    for key in _INPUT_FILE_FIELDS:
        if request.get(key) is not None:
            runner_request[key] = _input(request[key], key)
    for key in _INPUT_FILE_LIST_FIELDS:
        if request.get(key):
            runner_request[key] = [_input(item, key) for item in request[key]]
    return runner_request


def package(
    request: dict[str, Any],
    base_dir: str,
    *,
    batch_root: str | None,
    include: Sequence[str],
    exclude: Sequence[str],
    max_bytes: int | None = None,
) -> tuple[_batch_tree.TrackedTree, dict[str, Any]]:
    """Validate ``request`` and select the input tree, **without** building
    the archive. Returns the tree and the runner request: ``request`` with
    every input path made root-relative, the output pinned to the runner's
    ``netlist.spice`` (or absent under ``no_netlist``), ``spef`` (when given)
    pinned to the runner's ``extract.spef`` and ``progress`` on. The caller's
    own ``spef`` path is never sent (see :func:`checked_spef`).
    """
    layout = _checked_layout(request, base_dir)
    root = _batch_tree.resolve_root(
        layout, batch_root, what="layout", err_cls=ExtractError
    )
    files = _batch_tree.tracked_files(root, err_cls=ExtractError)
    selected = _batch_tree.select_files(files, include, exclude)
    runner_request = _root_relative_request(
        request, base_dir, layout, root, set(files), set(selected)
    )

    runner_request.pop("output", None)
    if not request.get("no_netlist"):
        runner_request["output"] = BATCH_NETLIST_FILENAME
    runner_request.pop("spef", None)
    if request.get("spef") is not None:
        runner_request["spef"] = BATCH_SPEF_FILENAME
    runner_request["progress"] = True

    tree = _batch_tree.measure_tree_within_cap(
        root, selected, err_cls=ExtractError, max_bytes=max_bytes
    )
    return tree, runner_request


def build_tarball(
    tree: _batch_tree.TrackedTree, runner_request: dict[str, Any], path: str
) -> None:
    """The tracked files plus the generated ``request.json`` member."""
    _batch_tree.write_request_tarball(
        tree, runner_request, path, filename=BATCH_REQUEST_FILENAME
    )


# --------------------------------------------------------------------------- #
# job.json
# --------------------------------------------------------------------------- #


def build_job_spec(
    *,
    tarball_path: str,
    pdk: str,
    timeout_s: float,
    no_netlist: bool,
    spef: bool = False,
    client_version: str | None = None,
    version_check: str = "enforce",
) -> sim_batch.BatchJobSpec:
    """The extract job: runner-version preflight, extract the tree, run
    ``klt extract request.json`` there under ``timeout`` (report to
    ``report.json``, stderr teed to ``stderr.log``), then copy the netlist
    (unless ``no_netlist``) and the SPEF (when ``spef``) to
    ``$EDA_OUTPUT_DIR``."""
    copied = [] if no_netlist else [BATCH_NETLIST_FILENAME]
    if spef:
        copied.append(BATCH_SPEF_FILENAME)
    command = _batch_common.build_job_command(
        tree_member=BATCH_TREE_FILENAME,
        run=(
            f"{BACKEND_ENV}=local timeout --kill-after=30 "
            f"{int(math.ceil(timeout_s))} "
            f"klt extract {BATCH_REQUEST_FILENAME} --format json"
        ),
        err_cls=ExtractError,
        stdout_target=sim_batch.BATCH_REPORT_FILENAME,
        client_version=client_version,
        version_check=version_check,
        tree_root_subdir="",
        extra_tail="; ".join(
            f'if [ -f {name} ]; then cp {name} "$EDA_OUTPUT_DIR/{name}"; fi'
            for name in copied
        ),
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
# Config, ceiling and failures
# --------------------------------------------------------------------------- #


def _resolve_config(pdk: str, timeout_s: float) -> sim_batch.BatchConfig:
    return _batch_common.resolve_batch_config(
        pdk, timeout_s, ExtractError, _NO_FALLBACK
    )


def _transport_error(job_id: str, exc: sim_batch.BatchError) -> ExtractError:
    return _batch_common.transport_error(job_id, exc, ExtractError, _NO_FALLBACK)


def _collect(
    config: sim_batch.BatchConfig,
    job_id: str,
    status: dict[str, Any],
    collected: str,
    *,
    runner: remote_transport.CommandRunner | None,
) -> None:
    """Collect ``outputs/``. A job that did not finish ``done`` becomes an
    :class:`ExtractError` carrying the runner's own error, else the tail of
    its ``stderr.log`` (the ``--progress`` lines show how far it got)."""
    _batch_collect.collect(
        config,
        job_id,
        status,
        collected,
        runner=runner,
        err_cls=ExtractError,
        no_fallback=_NO_FALLBACK,
        job_failure=functools.partial(
            _batch_common.job_failure,
            err_cls=ExtractError,
            no_fallback=_NO_FALLBACK,
        ),
    )


# --------------------------------------------------------------------------- #
# Collected output
# --------------------------------------------------------------------------- #


def _read_report(collected: str, job_id: str) -> dict[str, Any]:
    report = _batch_collect.read_collected_unit_report(
        collected,
        job_id,
        err_cls=ExtractError,
        no_fallback=_NO_FALLBACK,
        validate=lambda report: "netlist_path" in report,
        what="a `klt extract` report",
    )
    version = report.get("schema_version")
    if type(version) is not int or version < 1:
        reason = "missing or invalid extract schema_version"
    elif version == 1 and report.get("parasitics") is not None:
        reason = (
            "schema-1 parasitics cannot be converted to the current resistor topology"
        )
    else:
        return report
    raise ExtractError(
        f"batch job {job_id}: {reason} {_NO_FALLBACK}",
        code=_batch_common.BATCH_JOB_FAILED_CODE,
        job_id=job_id,
    )


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def run_extract_batch(
    request: dict[str, Any],
    base_dir: str,
    *,
    output: str | None,
    timeout_s: float,
    batch_root: str | None = None,
    batch_include: Sequence[str] = (),
    batch_exclude: Sequence[str] = (),
    runner: remote_transport.CommandRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run the extraction ``request`` describes on the batch runner; same
    report as :func:`klayout_tools.extract.run_extract`, plus
    ``environment.remote``. ``output`` is the caller's netlist path (the
    request's own ``output`` / ``-o``), defaulting to next to the layout.
    """
    if timeout_s <= 0:
        raise ExtractError(f"--timeout-s must be positive (got {timeout_s})")
    pdk = request.get("pdk")
    if not pdk:
        raise ExtractError(
            "--backend batch requires --pdk (it selects the runner image and the "
            "runner's PDK, e.g. --pdk sky130A)"
        )
    spef = checked_spef(request, base_dir)
    tree, runner_request = package(
        request,
        base_dir,
        batch_root=batch_root,
        include=batch_include,
        exclude=batch_exclude,
    )
    no_netlist = bool(request.get("no_netlist"))
    if output is None and not no_netlist:
        output = default_output_path(_abs(request["file"], base_dir))
    config = _resolve_config(pdk, timeout_s)
    ceiling = sim_batch_job_timeout.check_single_unit_job_ceiling(
        config,
        timeout_s,
        verb="extract",
        timeout_flag="--timeout-s",
        err_cls=ExtractError,
        no_fallback=_NO_FALLBACK,
    )
    job_id = _batch_common.make_job_id("extract")

    with tempfile.TemporaryDirectory(prefix="klt-extract-batch-") as scratch:
        tarball = os.path.join(scratch, BATCH_TREE_FILENAME)
        build_tarball(tree, runner_request, tarball)
        spec = build_job_spec(
            tarball_path=tarball,
            pdk=pdk,
            timeout_s=timeout_s,
            no_netlist=no_netlist,
            spef=spef is not None,
            version_check=config.runner_version_check,
        )
        try:
            sim_batch.submit_job(config, job_id, spec, runner=runner, progress=False)
            sim_batch.launch_job(config, job_id, runner=runner, sleep=sleep)
            status = sim_batch.poll_status(
                config, job_id, runner=runner, sleep=sleep, progress=False
            )
        except sim_batch.BatchError as exc:
            raise _transport_error(job_id, exc) from exc
        collected = os.path.join(scratch, "outputs")
        _collect(config, job_id, status, collected, runner=runner)
        report = _read_report(collected, job_id)
        write_collected(
            collected,
            report,
            netlist=None if no_netlist else output,
            spef=spef,
            job_id=job_id,
            no_fallback=_NO_FALLBACK,
        )
        runner_roots = _batch_common.read_runner_roots(collected)
        report = _batch_common.rewrite_runner_paths(report, runner_roots, tree.root)
        report["netlist_path"] = None if no_netlist else output
        # Issues #9595/#9639: scope it, any LEF an abstracted cell names and
        # a `subcircuit` deck an already-collected runner report carries (a
        # request cannot ask for one, #9676) to the `{path, scope}` a local
        # run emits -- on this host, against the checkout containing the input
        # layout, so the shape and the no-absolute-path guarantee do not
        # depend on the runner's version (an envelope the runner already built
        # passes through unchanged).
        report = scope_batch_report(report, _abs(request["file"], base_dir))
        # The report documents `netlist_sha256: string | null`; a runner report
        # that omits the digest must still carry the key. `setdefault`, so a
        # digest the runner did supply is never overwritten.
        report.setdefault("netlist_sha256", None)
        report["spef_path"] = spef_envelope(spef, _abs(request["file"], base_dir))
        # Same documented shape as `netlist_sha256` above. A SPEF the runner
        # sent without a digest is accepted on existence alone, so this is
        # `null` with `spef_path` set; the key must still be present.
        report.setdefault("spef_sha256", None)
        # `spef_content_hash` (`sha256:<hex> | null`, `schema_version` 5, issue
        # #9586) is the same class: set only by the runner's `extract_assemble`,
        # so a runner that predates it (relaxed `runner_version_check`) omits it.
        # `null` exactly when `spef_path` is; the key must still be present.
        report.setdefault("spef_content_hash", None)
        # Documented ``string | null`` (docs/json-contract.md): a runner that
        # omits the digest (relaxed ``runner_version_check`` skew) still yields
        # the key. Set after ``write_collected`` so its digest verification
        # keeps seeing the runner's own report.
        report.setdefault("netlist_normalized_sha256", None)
        remote = {
            **sim_batch.batch_environment(config, job_id, status),
            **sim_batch.read_runner_identity(collected),
            "batch_root": tree.root,
            "input_files": len(tree.files),
            "input_bytes": tree.total_bytes,
            "timeout_s": timeout_s,
            "job_ceiling": ceiling,
            "stderr_tail": _batch_collect.remote_stderr_tail(collected),
        }
    environment = report.get("environment")
    report["environment"] = {
        **(environment if isinstance(environment, dict) else {}),
        "remote": remote,
    }
    tail = remote["stderr_tail"]
    if tail:
        print_diagnostic(f"klt extract: runner stderr (tail):\n{tail}")
    return report


__all__ = [
    "BACKEND_ENV",
    "DEFAULT_TIMEOUT_S",
    "SUPPORTED_BACKENDS",
    "argv_request",
    "build_job_spec",
    "build_tarball",
    "package",
    "resolve_backend",
    "run_extract_batch",
]
