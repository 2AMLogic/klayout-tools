"""Collect a finished batch job whose staged model library is not on this
host (issue #12558).

``--attach <job id>`` submits nothing. A corner section library that the
request names by a path existing only where the job was submitted is therefore
not needed to collect the job: under ``options.stage_model_inputs`` the job ran
on its own uploaded copy. What this host cannot read it cannot vouch for
either, so the collection first confirms that the job's archived request
records that copy, and then reports the library as unverified instead of as a
local observation. A submit still refuses the missing file.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from . import sim_errors, sim_provenance, sim_staging
from ._batch_common import is_job_id
from .sim_batch_contract import BATCH_REQUEST_FILENAME, BatchError
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim import _ResolvedSimRequest

#: ``environment`` key listing the declared model inputs this collection could
#: not read on this host. Absent from every other report.
UNVERIFIED_KEY = "unverified_model_inputs"

#: Code of the report warning that accompanies :data:`UNVERIFIED_KEY`.
UNVERIFIED_CODE = "attach_model_inputs_unverified"

_LIBRARY_LABEL = "corner section library"


def _leave_to_the_job(what: str, path: str) -> None:
    """Refuse nothing yet: :func:`preflight` settles the file against the job
    before anything is collected."""


def _collected_job(
    request: dict[str, Any], backend: str, attach_job_id: str | None
) -> str | None:
    """The job id when this run only collects one batch job of a request that
    stages its model inputs; ``None`` for everything else."""
    if (
        backend == "batch"
        and attach_job_id is not None
        and is_job_id(attach_job_id)
        and not attach_job_id.endswith(".json")
        and sim_staging.stage_model_inputs_requested(request)
    ):
        return attach_job_id
    return None


def absent_library_policy(
    request: dict[str, Any], backend: str, attach_job_id: str | None
) -> Callable[[str, str], object]:
    """What a corner section library that is not on this host means.

    A refusal, except while ``--attach <job id>`` collects one batch job of a
    request that stages its model inputs: that job ran on its own copy, so the
    file is looked for there. A submit, a shard map and a request without
    ``options.stage_model_inputs`` keep the refusal."""
    if _collected_job(request, backend, attach_job_id) is None:
        return sim_errors.refuse_missing
    return _leave_to_the_job


def _absent_fields(resolved: _ResolvedSimRequest) -> Iterator[tuple[str, str]]:
    """``(request field, resolved path)`` of each declared corner section
    library that is not a file on this host, in declaration order."""
    from . import sim

    request = resolved.request
    models = sim._model_resolution_models(request, request.get("models") or {})
    for field, label, ref in sim_staging._declared_lib_refs(request):
        if label != _LIBRARY_LABEL or not isinstance(ref, str) or not ref:
            continue
        path = sim._resolve_lib_ref(ref, models, resolved.request_dir)
        if not os.path.isfile(path):
            yield field, path


def _job_staged_names(request: dict[str, Any], job_id: str) -> dict[str, Any] | str:
    """Each library field of the job's archived request with the name it was
    staged under, or the reason the job shows no staged model inputs."""
    from . import sim_batch
    from .sim_batch_find_completed import read_document

    config = sim_batch.resolve_batch_config(
        request,
        corner_count=0,
        timeout_s=0.0,
        check_runner=False,
        check_budget_ceiling=False,
    )
    name = f"inputs/{BATCH_REQUEST_FILENAME}"
    try:
        archived = read_document(config, job_id, name, sim_batch._run_subprocess)
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    unreadable = f"its archived request ({name}) is missing or unreadable"
    if not archived:
        return unreadable
    if archived.get(sim_staging.STAGED_MODEL_INPUTS_FIELD) is not True:
        return f"its archived request ({name}) records no staged model inputs"
    try:  # the document is read from the store, so its shape is not a given
        declared = list(sim_staging._declared_lib_refs(archived))
    except (AttributeError, TypeError):
        return unreadable
    return {field: ref for field, _, ref in declared}


def _is_staged_name(value: object) -> bool:
    """Whether ``value`` is a job-relative staged file name: the stager's
    names are flat, so a path is the submitter's own and was never uploaded."""
    return (
        isinstance(value, str)
        and value not in ("", ".", "..")
        and value == os.path.basename(value)
    )


def _require_staged_copies(
    request: dict[str, Any], job_id: str, absent: list[tuple[str, str]]
) -> dict[str, str]:
    """The staged name of every absent library, by request field. Raises the
    ordinary ``not found`` error, naming why the job does not stand in for the
    file, unless the job's archived request stages each of them."""
    staged = _job_staged_names(request, job_id)
    names: dict[str, str] = {}
    for field, path in absent:
        if isinstance(staged, str):
            reason = staged
        elif _is_staged_name(staged.get(field)):
            names[field] = staged[field]
            continue
        else:
            reason = f"its archived request stages no file for {field}"
        raise SimError(
            f"{_LIBRARY_LABEL} not found: {path} -- and batch job {job_id} does "
            f"not show it ran on a staged copy ({reason}), so --attach cannot "
            "collect it without the file",
            carried=(path,),
        )
    return names


def _unverified(
    absent: list[tuple[str, str]], names: dict[str, str]
) -> list[dict[str, Any]]:
    """The :data:`UNVERIFIED_KEY` entries. ``sha256`` is always ``None``:
    nothing on this host was hashed, and the worker's own digests stay under
    ``remote.worker_environment``."""
    return [
        {
            "field": field,
            "kind": "library",
            "name": os.path.basename(path),
            "local": "not_found",
            "sha256": None,
            "job_staged_name": names[field],
            "job_evidence": "archived_request",
        }
        for field, path in absent
    ]


def _warning(job_id: str, absent: list[tuple[str, str]], checked: bool) -> dict:
    fields = ", ".join(field for field, _ in absent)
    basis = (
        "its archived request records a staged copy of each"
        if checked
        else "a dry run does not read the job, so whether it holds a staged "
        "copy of each is checked only when the job is collected"
    )
    return {
        "severity": "warning",
        "code": UNVERIFIED_CODE,
        "message": (
            f"--attach {job_id}: not found on this host: {fields}; {basis}. No "
            "local digest of these files exists, so no client model input was "
            "compared with what the worker read"
        ),
    }


def preflight(
    resolved: _ResolvedSimRequest,
    backend: str,
    *,
    attach_job_id: str | None,
    dry_run: bool,
) -> dict[str, Any]:
    """``sim._preflight_staged_model_inputs`` for a run that may be collecting
    a job whose section library is not here: the additive ``environment`` keys
    of the staged job.

    With every library present this is that function, unchanged. Otherwise
    :func:`absent_library_policy` let an ``--attach <job id>`` through, and the
    model closure cannot be staged or hashed. Unless this is a dry run the job
    must then show a staged copy of each absent library (read-only: one head
    and one read of its archived request), or the missing file is refused as
    before. ``staged_model_inputs`` is left out, so the staged-model comparison
    reads ``not_comparable``; :data:`UNVERIFIED_KEY` and a report warning say
    which inputs went unverified. A dry run reads nothing from the job and
    gets the warning alone."""
    from . import sim

    request = resolved.request
    stage = {
        "request_dir": resolved.request_dir,
        "backend": backend,
        "dry_run": dry_run,
    }
    job_id = _collected_job(request, backend, attach_job_id)
    absent = [] if job_id is None else list(_absent_fields(resolved))
    if job_id is None or not absent:
        return sim._preflight_staged_model_inputs(
            request,
            resolved.netlist_path,
            enabled=resolved.stage_model_inputs,
            **stage,
        )
    names = None if dry_run else _require_staged_copies(request, job_id, absent)
    # The netlist closure is still staged for a dry run's preview and refusals.
    options = {**sim_errors.request_options(request), "stage_model_inputs": False}
    fields = sim._preflight_staged_model_inputs(
        {**request, "options": options}, resolved.netlist_path, enabled=False, **stage
    )
    resolved.report_warnings.append(_warning(job_id, absent, names is not None))
    if names is None:  # a dry run: its preview carries the warning alone
        return fields
    return {
        **fields,
        # Caller-asserted, so it does not depend on any file being here.
        **sim_provenance.pdk_revision_environment(request),
        UNVERIFIED_KEY: _unverified(absent, names),
    }
