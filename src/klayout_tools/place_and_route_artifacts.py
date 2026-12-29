"""Output artifacts a ``klt place-and-route`` report names beyond the ones the
flow builds inline.
"""

from __future__ import annotations

import os

from ._digest import content_hash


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
