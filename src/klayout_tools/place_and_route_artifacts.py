"""Output artifacts a ``klt place-and-route`` report names beyond the ones the
flow builds inline, and the request's ``outputs`` object saying where they go.
"""

from __future__ import annotations

import os
from typing import Any

from ._digest import content_hash
from ._paths import reject_unknown_keys
from .place_and_route_base import PlaceAndRouteError

#: Keys allowed inside the optional request ``outputs`` object (issue #4231,
#: mirroring ``klt synthesize``'s ``outputs.dir``, issue #3795).
_ALLOWED_OUTPUTS_KEYS = frozenset({"dir"})


def _validate_outputs(request: dict[str, Any], request_path: str) -> None:
    """Reject a malformed ``outputs`` object before any engine work (#4231)."""
    if "outputs" not in request:
        return
    outputs = request["outputs"]
    if not isinstance(outputs, dict):
        raise PlaceAndRouteError("request.outputs must be an object")
    reject_unknown_keys(
        outputs, _ALLOWED_OUTPUTS_KEYS, request_path, "outputs", PlaceAndRouteError
    )
    if "dir" in outputs:
        out_dir = outputs["dir"]
        if not isinstance(out_dir, str) or not out_dir.strip():
            raise PlaceAndRouteError("request.outputs.dir must be a non-empty string")


def unrouted_def_path(
    output_dir: str, hdl_toplevel: str, target_stage: str
) -> str | None:
    """The pre-route DEF (issue #1826), populated only when ``target_stage``
    itself is ``"place"`` or ``"cts"`` -- the same "only when this is the
    actual, final target" convention ``def_path`` follows (never populated
    "along the way" to a later stage a caller didn't actually ask for).

    Points at the deterministic ``write_def`` path each of those two stages'
    own Tcl already writes unconditionally (``"place"`` since issue #785;
    ``"cts"`` newly added by #1826), so it is safe to recompute here rather
    than thread back out (see ``_stage_script_lines``'s own comments).
    ``None`` at ``"floorplan"`` (no DEF exists yet) and at ``"route"`` (the
    routed ``def_path`` is the right artifact there; this field never doubles
    up with it). This reuses the DEF the stage already writes instead of
    adding a from-scratch netlist-input mode to ``klt sta`` (issue #1825).
    """
    if target_stage not in ("place", "cts"):
        return None
    return os.path.join(output_dir, f"{hdl_toplevel}.{target_stage}.def")


def routed_odb_fields(
    checkpoint_path: str | None, target_stage: str
) -> dict[str, str | None]:
    """``odb_path`` and ``odb_content_hash`` (issue #11872): the routed
    database the run ends on -- the ``route`` stage's checkpoint, whether this
    run wrote it or ``--resume`` reused it -- and the SHA-256 of its bytes, in
    the form ``--eco`` records as ``eco.input.content_hash``. Both ``None``
    unless ``target_stage`` is ``"route"``: an earlier stage's checkpoint is
    not a routed database.
    """
    path = checkpoint_path if target_stage == "route" else None
    return {"odb_path": path, "odb_content_hash": content_hash(path)}
