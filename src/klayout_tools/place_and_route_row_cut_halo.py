"""The row cut ``tapcell`` makes around a hard macro (issue #10203).

OpenROAD cuts every standard-cell row that meets a ``CLASS BLOCK`` instance
and, when ``-endcap_master`` is given, places one end cap at each cut end.
Without ``-halo_width_x``/``-halo_width_y`` the cut sits at the tool's own
2 um default (``Tapcell::defaultDistance``, verified live on the pinned
``26Q3-1510-g6cb3f2b704``: a macro whose left edge sits at x = 44.80 um left
the rows beside it ending at 42.56 um). The cut is then snapped *outward* to
the site grid (``odb::cutRows`` floors the left cut and ceils the right
one), so a row never ends closer to the macro than the requested halo.

``gf180mcu_fd_sc_mcu9t5v0__endcap`` draws its N-well (21/0) from x = -2.93
to 1.55 um in its own frame -- the reporter's library GDS at open_pdks
f6eeac7, and the LEF of the install the live regression ran on says the
same (``PIN VDD ... LAYER Nwell RECT -2.930 2.265 1.550 5.470``) -- so the well
reaches 2.93 um past the cell boundary, toward the macro an end cap at a
cut end faces. At the 2 um default the reporter's cut rows ended 2.11 and
2.24 um from the macro and the end caps' wells stood 0.82 and 0.69 um
*inside* the macro outline, where ``klt drc --deck gf180mcu`` reports
``nwell.space.1`` (0.60 um, ``NW.2a``) and ``nwell.enclosing.comp.1``
against a macro with wells or diffusion near that edge -- while ``klt
place-and-route`` itself answered ``status: "ok"``, ``route_drc_violation_
count: 0`` and ``warnings: []``. Neither ``macros[].halo`` (the PDN margin
and placement blockage) nor ``macros[].keepout`` (placement only) reaches
the row cut.

This module holds the request validator, the per-library default, the Tcl
suffix and :func:`_effective_row_cut_halo`, which resolves what a run
applies; :mod:`klayout_tools.place_and_route_well_overlap` measures the
merged GDS for what the default exists to prevent.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number
from .place_and_route_cell_libraries import _TAPCELL_CELLS, _tapcell_masters

#: The two axes of ``request.library.tapcell.row_cut_halo``, each the um
#: distance ``tapcell -halo_width_x``/``-halo_width_y`` keeps between the
#: macro outline and the cut row ends.
ROW_CUT_HALO_AXES = ("x_um", "y_um")

#: How far the default end-cap master's N-well reaches past its cell
#: boundary on the side that faces a cut end, per cell library (um).
ENDCAP_NWELL_OVERHANG_UM: dict[str, float] = {
    "gf180mcu_fd_sc_mcu9t5v0": 2.93,
}

#: Per-cell-library row-cut halo a run applies around a hard macro when the
#: request declares none (issue #10203): ``{"x_um": ..., "y_um": ...}``, an
#: axis left to OpenROAD's own default being ``None``. Applied only when the
#: run's effective end-cap master is the library's own
#: (:data:`klayout_tools.place_and_route_cell_libraries._TAPCELL_CELLS`),
#: since the value is derived from that master's well overhang; a macro-free
#: request, another end-cap master or ``endcap: null`` keeps OpenROAD's
#: default and byte-identical Tcl.
#:
#: - ``gf180mcu_fd_sc_mcu9t5v0`` -> ``x_um`` 4.0: the end cap's 2.93 um well
#:   overhang (:data:`ENDCAP_NWELL_OVERHANG_UM`) plus the curated deck's
#:   0.60 um ``nwell.space.1`` leave 3.53 um as the least clearance that
#:   keeps the well 0.60 um outside the macro outline, and the outward
#:   snapping above only adds to it. 4.0 um leaves 0.47 um of margin: the
#:   regression case (``tests/test_place_and_route_row_cut_halo_live.py``,
#:   a 22.4 x 25.2 um macro with its edges on the 0.56 um site grid) cuts
#:   its rows 4.48 um from each lateral edge, so the nearest well ends
#:   1.55 um outside the macro and both edge marker families disappear,
#:   where the 2 um default left 14. The pitch of the tapcells themselves
#:   is untouched (issue #9238).
#: - ``y_um`` stays ``None`` for it: the vertical halo only decides how far
#:   above and below a macro rows are cut, and no end-cap geometry depends
#:   on it.
#: - ``gf180mcu_fd_sc_mcu7t5v0`` has no entry: its end cap's overhang has
#:   not been measured, and this table records verified facts only.
ROW_CUT_HALO_DEFAULTS: dict[str, dict[str, float | None]] = {
    "gf180mcu_fd_sc_mcu9t5v0": {"x_um": 4.0, "y_um": None},
}


def _normalized(value: int | float) -> int | float:
    return int(value) if float(value).is_integer() else float(value)


def validate_row_cut_halo(raw: Any, error_cls: type[Exception]) -> dict:
    """``request.library.tapcell.row_cut_halo`` (issue #10203): the um
    distance between a macro outline and the cut row ends, as an object
    naming any of :data:`ROW_CUT_HALO_AXES`; each axis not named stays
    ``None``, i.e. OpenROAD's own default. An explicit object replaces
    the per-library default whole (an axis it leaves out is *not* filled
    from it). An empty object is rejected rather than read as "omitted",
    and every value must be a finite, nonnegative number -- a negative
    halo would mean letting rows end inside the macro."""
    where = "request.library.tapcell.row_cut_halo"
    axes = ", ".join(ROW_CUT_HALO_AXES)
    if not isinstance(raw, dict):
        raise error_cls(f"{where} must be a JSON object naming any of: {axes}")
    unknown = sorted(set(raw) - set(ROW_CUT_HALO_AXES))
    if unknown:
        raise error_cls(f"{where} has unknown key(s): {', '.join(unknown)}")
    if not raw:
        raise error_cls(f"{where} must name at least one of: {axes}")
    resolved: dict[str, int | float | None] = dict.fromkeys(ROW_CUT_HALO_AXES)
    for axis in ROW_CUT_HALO_AXES:
        if axis not in raw:
            continue
        value = raw[axis]
        if not is_finite_number(value) or value < 0:
            raise error_cls(f"{where}.{axis} must be a finite nonnegative number")
        resolved[axis] = _normalized(value)
    return resolved


def row_cut_halo_flags(halo: dict[str, Any] | None) -> str:
    """The ``-halo_width_x``/``-halo_width_y`` suffix of a ``tapcell`` call
    for a validated halo -- ``""`` for ``None`` and for an axis left to
    OpenROAD's own default."""
    if not halo:
        return ""
    flags = ""
    if halo.get("x_um") is not None:
        flags += f" -halo_width_x {halo['x_um']}"
    if halo.get("y_um") is not None:
        flags += f" -halo_width_y {halo['y_um']}"
    return flags


def _effective_row_cut_halo(
    cell_library: str, library: dict[str, Any] | None, macros: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The row-cut halo this run's ``tapcell`` call cuts rows with (issue
    #10203): ``request.library.tapcell.row_cut_halo`` when declared, else
    :data:`ROW_CUT_HALO_DEFAULTS` for the library's own end-cap master,
    else ``None`` (no flag; OpenROAD's own default). ``None`` for a
    macro-free request -- nothing to cut around -- for a tapless library --
    no ``tapcell`` call -- and for ``endcap: null`` or another end-cap
    master, whose well overhang the default was not derived from."""
    if not macros:
        return None
    tap_master, endcap_master, _ = _tapcell_masters(cell_library, library)
    if tap_master is None:
        return None
    declared = (
        library["tapcell"][3] if library is not None and "tapcell" in library else None
    )
    if declared is not None:
        return dict(declared)
    if endcap_master != _TAPCELL_CELLS.get(cell_library, (None, None))[1]:
        return None
    default = ROW_CUT_HALO_DEFAULTS.get(cell_library)
    return None if default is None else dict(default)
