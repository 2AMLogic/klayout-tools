"""``klt lvs --backend batch --attach JOB_ID``: collect a submitted job by
id once the submitting client is gone (issue #11486).

The blocking run (:func:`klayout_tools.lvs_batch.run_lvs_batch`) keeps what
its collection needs -- the pinned inputs, their uploaded digests, the
caller's path spellings, the batch root -- in memory, so a session that ends
before the job does lost the result. Everything that collection checks
against is also in the job: its uploaded ``inputs/tree.tar.gz`` holds the
very bytes the runner compared and, as ``request.json``, the request it
answered. :func:`attach_lvs_batch` rebuilds
:class:`klayout_tools.lvs_batch.Submitted` from that archive and the
caller's request document, then collects exactly as the blocking run does
(:func:`klayout_tools.lvs_batch.collect_report`).

So the report binds the *submitted* digests however the checkout has changed
since -- an edited layout is drift for ``klt lvs --check``, never bound to
the old verdict -- and the checkout is read only to locate the batch root,
never hashed. A job that is not the one this request was submitted from
(another request, another verb's job, a job whose inputs did not survive)
is refused with :data:`ATTACH_MISMATCH_CODE` before anything is polled; an
unknown or expired id with ``batch_unknown_job``. Nothing is uploaded and no
job is launched, whatever the job's state.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import tarfile
import tempfile
import time
from collections.abc import Callable
from typing import Any

from . import (
    _batch_common,
    _batch_tree,
    remote_transport,
    sim_batch,
    sim_batch_job_timeout,
    sim_batch_read,
)
from .lvs_base import LvsError
from .lvs_batch import (
    _NO_FALLBACK,
    Submitted,
    collect_report,
    wait_for_job,
)
from .lvs_batch_echo import expected_echo
from .lvs_batch_job import (
    BATCH_JOB_TOOL,
    BATCH_REQUEST_FILENAME,
    BATCH_TREE_FILENAME,
    LvsBatchError,
    _check_shape,
    _Inputs,
    pinned_inputs,
    rewrite_paths,
    runner_request_of,
)
from .lvs_batch_reference import refuse_included_netlist
from .lvs_batch_report import pinned_members, staged_digests
from .sim_batch_async import BATCH_JOB_ID_INVALID_CODE
from .sim_errors import SimError

#: ``error.code`` for a job id that is not the job the given request was
#: submitted from: the same code ``klt sim``'s deck-list ``--attach`` uses
#: (:data:`klayout_tools.sim_decks_attach.ATTACH_MISMATCH_CODE`).
ATTACH_MISMATCH_CODE = "attach_request_mismatch"

#: ``sim_batch_async.new_job_id``'s alphabet: the only ids that can name a job.
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

#: The AWS CLI's own report of an S3 object that is not there.
_MISSING_OBJECT = re.compile(r"An error occurred \((?:404|NotFound|NoSuchKey)\)")


def attach_lvs_batch(
    request: dict[str, Any],
    base_dir: str,
    *,
    job_id: str,
    batch_root: str | None = None,
    runner: remote_transport.CommandRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Collect the batch LVS job ``job_id`` as the blocking run that
    submitted it from ``request`` would have: the same report, bound to the
    batch root the layout's checkout resolves to here (``batch_root`` to
    name it), after waiting for the job to end under the submitting run's
    poll budget (the job's own bound plus the provisioning slack, counted
    from the start of this wait). The request is checked
    against the job's own uploaded ``request.json`` first, so a job
    submitted from another request is refused, by id, before anything is
    polled. ``portable_paths`` and ``batch`` are caller-side and take no
    part in that check."""
    if not _JOB_ID_RE.fullmatch(job_id):
        raise LvsBatchError(
            f"--attach: invalid batch job id {job_id!r} "
            "(allowed: letters, digits, '.', '_', '-')",
            code=BATCH_JOB_ID_INVALID_CODE,
            job_id=job_id,
        )
    _check_shape(request)
    pdk = request["reference"].get("pdk") or ""
    config = _fleet_config(pdk)
    _require_job(config, job_id, runner)
    timeout_s = _submitted_timeout_s(config, job_id, runner)
    # The config above was resolved before the job's bound was known, so its
    # poll budget is a zero-second job's.
    config = dataclasses.replace(
        config,
        poll_timeout_s=sim_batch_job_timeout.caller_poll_timeout_s(
            _batch_common.job_timeout_seconds(timeout_s)
        ),
    )
    with tempfile.TemporaryDirectory(prefix="klt-lvs-attach-") as scratch:
        submitted = _recover(
            config,
            job_id,
            request,
            base_dir,
            batch_root=batch_root,
            timeout_s=timeout_s,
            scratch=scratch,
            runner=runner,
        )
        status = wait_for_job(submitted, runner=runner, sleep=sleep)
        return collect_report(submitted, status, runner=runner)


def _fleet_config(pdk: str) -> sim_batch.BatchConfig:
    """The fleet configuration the job is read through: a submit's
    resolution (:func:`klayout_tools._batch_common.resolve_batch_config`),
    minus the checks that are about a job about to be launched (the
    runner-version preflight and the budget ceiling)."""
    try:
        return sim_batch.resolve_batch_config(
            {"models": {"pdk": pdk}},
            corner_count=1,
            timeout_s=0.0,
            image_profiles=None,
            check_runner=False,
            check_budget_ceiling=False,
        )
    except (SimError, sim_batch.BatchError) as exc:
        raise LvsBatchError(
            f"batch backend: {exc} {_NO_FALLBACK}", code=getattr(exc, "code", None)
        ) from exc


def _require_job(
    config: sim_batch.BatchConfig,
    job_id: str,
    runner: remote_transport.CommandRunner | None,
) -> None:
    """Refuse an id with no ``job.json`` (never submitted, wrong
    bucket/profile/region, or expired) before anything is read from it."""
    try:
        exists = sim_batch.job_exists(config, job_id, runner=runner)
    except sim_batch.BatchError as exc:
        raise _batch_common.transport_error(
            job_id, exc, LvsBatchError, _NO_FALLBACK
        ) from exc
    if not exists:
        raise LvsBatchError(
            f"--attach: no batch job {job_id!r} in the configured bucket under "
            f"prefix {config.jobs_prefix!r} (never submitted, wrong "
            "bucket/profile/region, or expired)",
            code=sim_batch.BATCH_UNKNOWN_JOB_CODE,
            job_id=job_id,
        )


def _submitted_timeout_s(
    config: sim_batch.BatchConfig,
    job_id: str,
    runner: remote_transport.CommandRunner | None,
) -> float:
    """The ``--batch-timeout-s`` the job was submitted with: its own
    ``job.json``'s ``timeout_seconds`` less the batch overhead, read once the
    job is known to exist; a ``job.json`` that is not a ``klt lvs`` job's is
    refused first, by its ``tool``."""
    try:
        result = sim_batch_read.read_job_object(
            config,
            job_id,
            "job.json",
            "-",
            runner=runner,
            label="aws s3 cp (submitted job.json)",
        )
    except sim_batch.BatchError as exc:
        raise _batch_common.transport_error(
            job_id, exc, LvsBatchError, _NO_FALLBACK
        ) from exc
    try:
        spec = json.loads(result.stdout or "")
    except ValueError as exc:
        raise _mismatch(job_id, f"its job.json is not JSON ({exc})") from exc
    if not isinstance(spec, dict):
        raise _mismatch(job_id, "its job.json is not a JSON object")
    tool = spec.get("tool")
    if tool != BATCH_JOB_TOOL:
        raise _mismatch(
            job_id, f"it is a {tool!r} job, not a `klt lvs --backend batch` job"
        )
    overhead_s = _batch_common.job_timeout_seconds(0.0)
    seconds = spec.get("timeout_seconds")
    if not isinstance(seconds, (int, float)) or seconds <= overhead_s:
        raise _mismatch(
            job_id, f"its job.json records no usable timeout_seconds ({seconds!r})"
        )
    return float(seconds) - overhead_s


def _mismatch(job_id: str, why: str) -> LvsBatchError:
    return LvsBatchError(
        f"--attach: batch job {job_id} is not the job this request was submitted "
        f"from: {why}",
        code=ATTACH_MISMATCH_CODE,
        job_id=job_id,
    )


def _download(
    config: sim_batch.BatchConfig,
    job_id: str,
    destination: str,
    runner: remote_transport.CommandRunner | None,
) -> None:
    """Fetch the job's uploaded ``inputs/tree.tar.gz`` to ``destination``. A
    job without one is refused as a mismatch; any other failure is the
    transport's own error, naming the job."""
    try:
        sim_batch_read.read_job_object(
            config,
            job_id,
            f"inputs/{BATCH_TREE_FILENAME}",
            destination,
            runner=runner,
        )
    except sim_batch.BatchError as exc:
        if _MISSING_OBJECT.search(str(exc)):
            raise _mismatch(
                job_id,
                f"it has no uploaded inputs/{BATCH_TREE_FILENAME}, so it is not "
                "a `klt lvs --backend batch` job",
            ) from exc
        raise _batch_common.transport_error(
            job_id, exc, LvsBatchError, _NO_FALLBACK
        ) from exc


def _extract(tree_dir: str, tarball: str, job_id: str) -> tuple[list[str], int]:
    """Extract the archive to ``tree_dir``: the root-relative names of its
    regular members other than ``request.json``, and their total bytes -- the
    ``files`` / ``total_bytes`` the submit-side tree measured."""
    try:
        with tarfile.open(tarball, "r:gz") as archive:
            members = archive.getmembers()
            archive.extractall(tree_dir, filter="data")
    except (tarfile.TarError, OSError, ValueError) as exc:
        raise _mismatch(
            job_id,
            f"its uploaded inputs/{BATCH_TREE_FILENAME} is not a `klt lvs --backend "
            f"batch` input tree ({exc})",
        ) from exc
    files = [m for m in members if m.isreg() and m.name != BATCH_REQUEST_FILENAME]
    return sorted(m.name for m in files), sum(m.size for m in files)


def _uploaded_request(tree_dir: str, job_id: str) -> dict[str, Any]:
    """The ``request.json`` the runner answered, refused unless it has the
    one shape the route carries (:func:`klayout_tools.lvs_batch_job.
    _check_shape`'s, read loosely: a ``layout.file`` against a
    ``reference.netlist``)."""
    try:
        with open(
            os.path.join(tree_dir, BATCH_REQUEST_FILENAME), encoding="utf-8"
        ) as handle:
            uploaded = json.load(handle)
    except (OSError, ValueError) as exc:
        raise _mismatch(
            job_id, f"its uploaded {BATCH_REQUEST_FILENAME} cannot be read ({exc})"
        ) from exc
    layout = uploaded.get("layout") if isinstance(uploaded, dict) else None
    reference = uploaded.get("reference") if isinstance(uploaded, dict) else None
    if not (
        isinstance(layout, dict)
        and isinstance(layout.get("file"), str)
        and isinstance(reference, dict)
        and isinstance(reference.get("netlist"), str)
        and isinstance(reference.get("top"), str)
    ):
        raise _mismatch(
            job_id,
            f"its uploaded {BATCH_REQUEST_FILENAME} is not a `klt lvs` layout.file "
            "request",
        )
    return uploaded


def _differences(given: dict[str, Any], uploaded: dict[str, Any]) -> list[str]:
    """``"<key>: <submitted> submitted, <given> given`` per top-level key (and
    per sub-key of a differing section) of two runner requests."""
    found: list[str] = []
    for key in sorted(set(given) | set(uploaded)):
        was, now = uploaded.get(key), given.get(key)
        if was == now:
            continue
        if isinstance(was, dict) and isinstance(now, dict):
            found.extend(
                f"{key}.{sub}: {was.get(sub)!r} submitted, {now.get(sub)!r} given"
                for sub in sorted(set(was) | set(now))
                if was.get(sub) != now.get(sub)
            )
        else:
            found.append(f"{key}: {was!r} submitted, {now!r} given")
    return found


def _recover(
    config: sim_batch.BatchConfig,
    job_id: str,
    request: dict[str, Any],
    base_dir: str,
    *,
    batch_root: str | None,
    timeout_s: float,
    scratch: str,
    runner: remote_transport.CommandRunner | None,
) -> Submitted:
    """The job as the submitting client held it, rebuilt from its uploaded
    inputs: the tree, the request, the pinned inputs with their digests read
    back from the archive, the caller's spellings and the batch root."""
    tarball = os.path.join(scratch, BATCH_TREE_FILENAME)
    _download(config, job_id, tarball, runner)
    tree_dir = os.path.join(scratch, "tree")
    files, total_bytes = _extract(tree_dir, tarball, job_id)
    uploaded = _uploaded_request(tree_dir, job_id)
    root = _batch_tree.resolve_root(
        _batch_tree.request_path(request["layout"]["file"], base_dir),
        batch_root,
        what="layout",
        err_cls=LvsBatchError,
    )
    runner_request = runner_request_of(request)
    inputs = _Inputs(base_dir, root, set(files), set(files))
    try:
        spellings = rewrite_paths(request, runner_request, inputs)
    except LvsBatchError as exc:
        raise _mismatch(
            job_id,
            "this request names an input the job did not upload "
            f"({exc}); attach with the request the job was submitted from",
        ) from exc
    if runner_request != uploaded:
        raise _mismatch(
            job_id,
            "it was submitted from another request ("
            + "; ".join(_differences(runner_request, uploaded))
            + "); attach with the request the job was submitted from",
        )
    includes = _includes(
        _Inputs(base_dir, tree_dir, set(files), set(files)), uploaded, job_id
    )
    try:
        echo = expected_echo(uploaded, root)
    except LvsError as exc:
        raise _mismatch(
            job_id,
            f"its uploaded {BATCH_REQUEST_FILENAME} is not a `klt lvs` request ({exc})",
        ) from exc
    pinned = pinned_inputs(uploaded, includes, echo)
    staged = staged_digests(tarball, pinned_members(pinned), err_cls=LvsBatchError)
    refuse_included_netlist(
        tarball, pinned["reference"], uploaded["reference"], LvsBatchError
    )
    ceiling = {
        **sim_batch.assess_job_ceiling(
            unit_count=1, per_unit_timeout_s=timeout_s, config=config
        ),
        "check": "enforce",
    }
    return Submitted(
        config=config,
        job_id=job_id,
        request=uploaded,
        tree=_batch_tree.TrackedTree(
            root=root, files=tuple(files), total_bytes=total_bytes
        ),
        spellings=spellings,
        pinned=pinned,
        staged=staged,
        timeout_s=timeout_s,
        capacity_wait_s=0.0,
        ceiling=ceiling,
    )


def _includes(
    inputs: _Inputs, uploaded: dict[str, Any], job_id: str
) -> dict[str, tuple[str, ...]]:
    """Each pin-order library's include closure, read from the extracted
    upload -- what the runner read, not the checkout's current files."""
    try:
        return {
            rel: inputs.closure(rel)
            for rel in uploaded["reference"].get("pin_order_files") or ()
        }
    except LvsBatchError as exc:
        raise LvsBatchError(str(exc), job_id=job_id) from exc


__all__ = [
    "ATTACH_MISMATCH_CODE",
    "attach_lvs_batch",
]
