"""Verify direct-attach inputs that no corner row reports: the parameter file
and the OSDI preloads."""

from __future__ import annotations

import os
from collections.abc import Collection
from typing import Any

from . import sim_staging
from ._digest import sha256_file_required
from ._spice_text import spice_directive_text
from .sim_batch_contract import BatchError
from .sim_batch_failure import BATCH_REPORT_INVALID_CODE
from .sim_corner_point import CornerPoint
from .sim_netlist_includes import _NETLIST_INCLUDE_RE, _split_include_target
from .sim_osdi_pin import expand_pdk_root_literal, osdi_pdk_root_pin
from .sim_staging_directives import _LIB_RE


def pdk_context(
    lib: str | None, models: dict[str, Any]
) -> tuple[str | None, str | None] | None:
    """The variant and root used by ``resolve_lib_ref`` for a relative library,
    or ``None`` when the reference is independent of the PDK."""
    variant, root = models.get("pdk"), models.get("pdk_root")
    if lib is None or os.path.isabs(lib) or (variant is None and root is None):
        return None
    return (variant, root)


def _names_a_relative_file(path: str) -> bool:
    """Whether a directive in ``path`` names a file relative to where it is
    read from. Absolute and ``$VAR``/``~`` targets are the executing host's own
    files, like an unstaged ``models.lib``."""
    with open(path, "rb") as handle:
        lines = handle.read().decode("utf-8", "surrogateescape").split("\n")
    for line in lines:
        directive = spice_directive_text(line.rstrip("\r"))
        if include := _NETLIST_INCLUDE_RE.match(directive):
            target = _split_include_target(include)[1]
        elif library := _LIB_RE.match(directive):
            args = library["rest"].split()
            if len(args) < 2:
                continue  # a section definition names no file
            target = args[0].strip("\"'")
        else:
            continue
        if not target.startswith(("/", "$", "~")):
            return True
    return False


def require_param_file(
    job_id: str, points: list[CornerPoint], environment: Any
) -> None:
    """Raise unless an unstaged worker read this request's parameter file byte
    for byte, or neither has one. A receipt or map fingerprints only its path,
    and no row reports it. The worker hashes that file alone, so one naming a
    relative dependency cannot be confirmed."""
    path = points[0].param_file if points else None
    ran = (
        environment.get("models_param_file_sha256")
        if isinstance(environment, dict)
        else None
    )
    if ran != (None if path is None else sha256_file_required(path)):
        raise BatchError(
            f"job {job_id!r} does not confirm the requested models.param_file",
            code=BATCH_REPORT_INVALID_CODE,
        )
    if path is not None and _names_a_relative_file(path):
        raise BatchError(
            f"job {job_id!r} does not confirm the files the requested "
            "models.param_file includes by relative path: the worker recorded "
            "only the parameter file's own digest. options.stage_model_inputs "
            "records every dependency",
            code=BATCH_REPORT_INVALID_CODE,
        )


def require_runner_preloads(
    job_id: str,
    request: dict[str, Any],
    request_dir: str | None,
    submitted: dict[str, Any],
) -> None:
    """Raise unless the job was sent each preload the executing host resolves
    as requested. Its digest is reported under the requested spelling, and no
    staged file proves which object that was."""

    def sent(document: dict[str, Any]) -> list[Any]:
        return (document.get("options") or {}).get("osdi_preload") or []

    def selection(document: dict[str, Any], entry: Any) -> tuple[Any, ...]:
        if isinstance(entry, dict):
            return (
                entry,
                (document.get("models") or {}).get("pdk"),
                osdi_pdk_root_pin(document),
            )
        if isinstance(entry, str):
            return (entry, expand_pdk_root_literal(entry, osdi_pdk_root_pin(document)))
        return (entry,)

    try:
        mine, theirs = sent(request), sent(submitted)
        owned: Collection[int] = range(len(mine))
        if sim_staging.stage_model_inputs_requested(request):
            owned = sim_staging.runner_resolved_osdi(request, request_dir or ".")
        same = len(mine) == len(theirs) and all(
            selection(request, mine[i]) == selection(submitted, theirs[i])
            for i in owned
        )
    except (AttributeError, TypeError):
        same = False
    if not same:
        raise BatchError(
            f"job {job_id!r} was not sent the requested options.osdi_preload",
            code=BATCH_REPORT_INVALID_CODE,
        )


def param_file_selection(document: dict[str, Any]) -> tuple[Any, Any]:
    """The requested ``models.param_file`` and what it resolves under."""
    models = document.get("models") or {}
    ref = models.get("param_file")
    return (pdk_context(ref, models) if isinstance(ref, str) else None, ref)


def reads_unreported_inputs(request: dict[str, Any]) -> bool:
    """Whether ``request`` names inputs that no corner row reports."""
    return bool(
        (request.get("models") or {}).get("param_file")
        or (request.get("options") or {}).get("osdi_preload")
    )
