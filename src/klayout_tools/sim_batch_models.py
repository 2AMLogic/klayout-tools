"""The batch backend's ``models.lib`` / ``models.pdk_root`` request
validators (issues #3296, #3917 and #4097).

Split out of :mod:`klayout_tools.sim_batch` (issue #11336) to keep that
module under its per-file size ratchet, the same behaviour-preserving move
as :mod:`klayout_tools.sim_batch_knobs`: the bodies are unchanged and
``sim_batch`` re-imports the three names its callers use.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from .sim_errors import SimError

#: ``SimError.code`` for an absolute host-path model library on the batch
#: backend (issue #3296).
BATCH_MODELS_LIB_HOST_PATH_CODE = "models_lib_host_path"


def _all_lib_refs(request: dict[str, Any]) -> list[tuple[str, str]]:
    """Every ``(where, ref)`` string model-library ref in ``request``:
    ``models.lib`` and each ``corners.process[].sections[]`` object's ``lib``."""
    refs: list[tuple[str, str]] = []
    models = request.get("models")
    if isinstance(models, dict) and isinstance(models.get("lib"), str):
        refs.append(("models.lib", models["lib"]))
    corners = request.get("corners")
    process = corners.get("process") if isinstance(corners, dict) else None
    for i, entry in enumerate(process if isinstance(process, list) else []):
        sections = entry.get("sections") if isinstance(entry, dict) else None
        for j, section in enumerate(sections if isinstance(sections, list) else []):
            if isinstance(section, dict) and isinstance(section.get("lib"), str):
                refs.append((f"corners.process[{i}].sections[{j}].lib", section["lib"]))
    return refs


def _host_path_lib_refs(request: dict[str, Any]) -> list[tuple[str, str]]:
    """Every ``(where, ref)`` model-library ref in ``request`` that is an
    absolute host path. A ref that names an environment variable
    (``$PDK_ROOT/...``) is left alone -- the runner expands it against its own
    environment (but see :func:`_unresolved_pdk_var_refs` for ``$PDK``) -- while
    a ``~`` is expanded on *this* host, so ``~/...`` is a host path too."""
    return [
        (where, ref)
        for where, ref in _all_lib_refs(request)
        if "$" not in ref and os.path.isabs(os.path.expanduser(ref))
    ]


#: ``$PDK`` / ``${PDK}`` but not ``$PDK_ROOT`` or ``$PDKS``.
_PDK_VAR_RE = re.compile(r"\$(?:PDK(?![A-Za-z0-9_])|\{PDK\})")

#: ``SimError.code`` for a ``$PDK`` model-library ref the runner cannot expand
#: (issue #3917).
BATCH_MODELS_LIB_PDK_VAR_CODE = "models_lib_pdk_unresolved"


def _unresolved_pdk_var_refs(request: dict[str, Any]) -> list[tuple[str, str]]:
    """Model-library refs naming ``$PDK`` / ``${PDK}`` when the request declares
    no ``models.pdk``: the runner exports ``PDK_ROOT`` always but ``PDK`` only
    from the declared variant, so the reference would reach ngspice unexpanded."""
    models = request.get("models")
    if isinstance(models, dict) and models.get("pdk"):
        return []
    return [(w, r) for w, r in _all_lib_refs(request) if _PDK_VAR_RE.search(r)]


def _pdk_relative_form(ref: str) -> str | None:
    """The ``{"pdk", "lib"}`` spelling of an absolute path laid out as
    ``<root>/<variant>/libs.tech/...``, or ``None`` when the path does not sit
    in a PDK variant directory."""
    parts = os.path.expanduser(ref).split(os.sep)
    if "libs.tech" not in parts:
        return None
    index = parts.index("libs.tech")
    if index < 2 or not parts[index - 1]:
        return None
    return json.dumps({"pdk": parts[index - 1], "lib": "/".join(parts[index:])})


def _validate_batch_models_lib(request: dict[str, Any]) -> None:
    """Refuse an absolute host-path model library **before** any S3 write
    (issue #3296), and an unexpandable ``$PDK`` ref (issue #3917).

    The runner resolves ``models.lib`` on its own box, where this host's
    ``/home/<user>/.volare/...`` does not exist, so the job would pay for an
    instance launch and then fail with ``model library not found``. Not
    refused: PDK-relative libs, ``$VAR`` forms (the runner expands them, except
    ``$PDK`` with no ``models.pdk``), and any request with
    ``options.stage_model_inputs: true`` (the library ships with the job).
    """
    from . import sim_staging

    if sim_staging.stage_model_inputs_requested(request):
        return
    pdk_var_refs = _unresolved_pdk_var_refs(request)
    if pdk_var_refs:
        raise SimError(
            "backend 'batch': the runner does not define $PDK unless the request "
            "declares models.pdk, so the model library would reach ngspice "
            "unexpanded ("
            + "; ".join(f"{where}={ref!r}" for where, ref in pdk_var_refs)
            + "). Declare models.pdk, or write the variant literally "
            '(or use {"pdk": "<variant>", "lib": "<path under the variant dir>"}); '
            "nothing was submitted",
            code=BATCH_MODELS_LIB_PDK_VAR_CODE,
        )
    refs = _host_path_lib_refs(request)
    if not refs:
        return
    details = []
    for where, ref in refs:
        relative = _pdk_relative_form(ref)
        hint = f" -- use {relative}" if relative else ""
        details.append(f"{where}={ref!r}{hint}")
    raise SimError(
        "backend 'batch': an absolute host-path model library does not exist "
        "on the runner (" + "; ".join(details) + "). Name the library PDK-relative "
        '({"pdk": "<variant>", "lib": "<path under the variant dir>"}) or set '
        "options.stage_model_inputs: true to ship it with the job",
        code=BATCH_MODELS_LIB_HOST_PATH_CODE,
    )


#: ``SimError.code`` for a ``models.pdk_root`` that is a directory on the
#: submitting host (issue #4097).
BATCH_MODELS_PDK_ROOT_HOST_PATH_CODE = "models_pdk_root_host_path"


def _validate_batch_pdk_root(request: dict[str, Any]) -> None:
    """Refuse a ``models.pdk_root`` that exists on this host **before** any S3
    write (issue #4097). The value is forwarded verbatim to the runner, where
    a submitter-local path is absent, so the job would launch and die with
    ``no supported-layout PDK install``. A path that is not a directory here
    is assumed runner-valid and passes; ``models.pdk``-only requests are
    unaffected."""
    models = request.get("models")
    root = models.get("pdk_root") if isinstance(models, dict) else None
    if not isinstance(root, str) or not root.strip() or "$" in root:
        return
    if not os.path.isdir(os.path.expanduser(root)):
        return
    raise SimError(
        f"backend 'batch': models.pdk_root {root!r} is a directory on the "
        "submitting host, but it is forwarded to the runner verbatim, where "
        "that path does not exist. Drop models.pdk_root, name the variant with "
        "models.pdk (the runner uses its own install) and pin this client's "
        "install with $PDK_ROOT if needed; nothing was submitted",
        code=BATCH_MODELS_PDK_ROOT_HOST_PATH_CODE,
    )
