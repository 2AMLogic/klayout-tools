"""Shape-insertion helpers for the ``mos_array`` PCell (split out of
``mos_array.py`` for the file-size ratchet).

The optional shape-insertion helpers (``_insert_sd_implant`` through
``_insert_npc_marks``) type their PCell argument as ``_MosArrayAttrs`` --
the typing-only mixin declaring every dynamic ``self.param(...)`` attribute,
so ``mypy`` keeps checking the parameter reads moved here -- and take the
drawing targets (``cell``, ``layout``) separately, the mixin declaring
neither. ``klayout.db`` and ``klayout_tools.gen`` are imported lazily inside
the helpers, so importing this module loads neither."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._mos_array_ring_mv import ring_well_box_um
from ._ring_shapes import _draw_composed_guard_ring

if TYPE_CHECKING:
    from ._mos_array_attrs import _MosArrayAttrs


def _mos_cap_enabled(pcell: Any) -> bool:
    """``pcell.mos_cap`` (the PCell params are dynamic attributes)."""
    return bool(pcell.mos_cap)


def _mos_cap_mark_box_um(info: dict[str, Any]) -> tuple[float, float, float, float]:
    """The MOS-capacitor marker box: the footprint of every unit device (real
    and dummy), with no margin (issue #6170).

    Deliberately *not* the ``voltage_flavor`` marker box, which is grown by a
    margin to clear that marker's own enclosure rules and so also covers the
    guard ring's COMP. gf180mcu ``DF.1c`` measures the width of ``COMP`` under
    the capacitor marker, and the 0.42 um ring is no capacitor, so a marker
    reaching it reports four ring-wide violations on every array."""
    unit = info["unit"]
    cells = [*info["cells"], *info["dummy_cells"]]
    return (
        min(c["x0_um"] for c in cells),
        min(c["y0_um"] for c in cells),
        max(c["x0_um"] + unit["total_len_um"] for c in cells),
        max(c["y0_um"] + unit["bbox_height_um"] for c in cells),
    )


def _insert_mos_cap_mark(pcell: Any, info: dict[str, Any], dbu: float) -> None:
    """Draw the MOS-capacitor marker (issue #3283) when ``pcell.mos_cap`` is
    set: one box over every unit device (:func:`_mos_cap_mark_box_um`)."""
    if not _mos_cap_enabled(pcell):
        return
    from klayout_tools.gen import _insert_boxes

    _insert_boxes(
        pcell.cell,
        pcell.layout.layer(pcell.mos_cap_mark_layer),
        dbu,
        [_mos_cap_mark_box_um(info)],
    )


def _mirror_boxes(
    boxes: list[tuple[float, float, float, float]], total_len_um: float
) -> list[tuple[float, float, float, float]]:
    """Flip unit-local boxes about the unit's vertical axis (issue #3552)."""
    return [(total_len_um - x1, y0, total_len_um - x0, y1) for x0, y0, x1, y1 in boxes]


def _unit_role_boxes(
    unit_boxes: dict[str, list[tuple[float, float, float, float]]],
    role: str,
    total_len_um: float,
    mirrored: bool,
) -> list[tuple[float, float, float, float]]:
    """One role's unit-local boxes, flipped for a ``mirrored`` cell."""
    boxes = unit_boxes[role]
    return _mirror_boxes(boxes, total_len_um) if mirrored else boxes


def _insert_unit_shapes(
    cell: Any,
    dbu: float,
    role_layers: list[tuple[str, int]],
    unit_boxes: dict[str, list[tuple[float, float, float, float]]],
    placements: list[dict[str, Any]],
    share_sd: bool,
    total_len_um: float,
) -> None:
    """Draw each placed unit's per-role boxes (issue #3551).

    Under ``share_sd`` adjacent units draw the shared S/D segment's
    active/contact/metal at identical coordinates; insert each distinct shape
    once rather than as stacked duplicates. A placement with ``mirrored`` set
    (issue #3552) draws its boxes flipped about the unit's vertical axis."""
    from klayout_tools.gen import _insert_boxes

    drawn: set[tuple[str, int, int, int, int]] = set()
    for c in placements:
        for role, li in role_layers:
            boxes = _unit_role_boxes(
                unit_boxes, role, total_len_um, c.get("mirrored", False)
            )
            if not share_sd:
                _insert_boxes(cell, li, dbu, boxes, c["x0_um"], c["y0_um"])
                continue
            for x0, y0, x1, y1 in boxes:
                ox, oy = c["x0_um"], c["y0_um"]
                shifted = (x0 + ox, y0 + oy, x1 + ox, y1 + oy)
                key = (
                    role,
                    int(round(shifted[0] / dbu)),
                    int(round(shifted[1] / dbu)),
                    int(round(shifted[2] / dbu)),
                    int(round(shifted[3] / dbu)),
                )
                if key not in drawn:
                    drawn.add(key)
                    _insert_boxes(cell, li, dbu, [shifted])


def _insert_sd_implant(
    pcell: _MosArrayAttrs,
    cell: Any,
    layout: Any,
    info: dict[str, Any],
    unit_boxes: dict[str, list[tuple[float, float, float, float]]],
    dbu: float,
) -> None:
    """Source/drain implant (issue #1577): drawn over every real *and* dummy
    unit device's own active body -- DF.12-style coverage rules apply to
    every drawn Comp shape, dummy columns included."""
    if not pcell.sd_implant_present:
        return
    from klayout_tools.gen import _close_implant_gaps, _insert_boxes

    li_sd_implant = layout.layer(pcell.sd_implant_layer)
    for c in info["cells"] + info["dummy_cells"]:
        _insert_boxes(
            cell,
            li_sd_implant,
            dbu,
            _unit_role_boxes(
                unit_boxes,
                "sd_implant",
                info["unit"]["total_len_um"],
                c.get("mirrored", False),
            ),
            c["x0_um"],
            c["y0_um"],
        )
    _close_implant_gaps(cell, li_sd_implant, dbu, pcell.sd_implant_min_space_um)


def _insert_well_tap(
    pcell: _MosArrayAttrs,
    cell: Any,
    layout: Any,
    info: dict[str, Any],
    draw_well_tap: bool,
    li_active: int,
    li_contact: int,
    li_metal: int,
    dbu: float,
) -> None:
    """The well-tie tap pad (issue #1473): its active/contact/metal boxes, an
    implant box coincident with the pad's own active, and -- on a family with
    a metal label layer -- the fixed net-name label."""
    well_tap = info["well_tap"]
    if not draw_well_tap or well_tap is None:
        return
    from klayout_tools.gen import _MOS_ARRAY_WELL_TAP_NET_LABEL, _insert_boxes

    _insert_boxes(cell, li_active, dbu, [well_tap["active"]])
    _insert_boxes(cell, li_contact, dbu, [well_tap["contact"]])
    _insert_boxes(cell, li_metal, dbu, [well_tap["metal"]])
    # Exactly coincident with the tap pad's own active box --
    # never a blanket over anything else -- so only the tap pad
    # itself is n+ implanted, mirroring `well_island`'s own
    # `well_tap_implant` ring precedent.
    _insert_boxes(
        cell,
        layout.layer(pcell.well_tap_implant_layer),
        dbu,
        [well_tap["active"]],
    )
    # Fixed net-name label (issue #1473, see
    # `_MOS_ARRAY_WELL_TAP_NET_LABEL`'s own docstring): without
    # *some* drawn label, `klt extract` always synthesizes an
    # anonymous `$<n>` net for this tie regardless of how well it
    # is physically connected, so `unbiased_pmos_body_nets[]`
    # would still fire even though the well is genuinely tied.
    if pcell.metal_label_present:
        import klayout.db as kdb

        tap_cx, tap_cy = well_tap["xy"]
        cell.shapes(layout.layer(pcell.metal_label_layer)).insert(
            kdb.Text(
                _MOS_ARRAY_WELL_TAP_NET_LABEL,
                kdb.Trans(
                    kdb.Vector(int(round(tap_cx / dbu)), int(round(tap_cy / dbu)))
                ),
            )
        )


def _insert_guard_ring(
    pcell: _MosArrayAttrs,
    cell: Any,
    layout: Any,
    info: dict[str, Any],
    li_metal: int,
    li_contact: int,
    dbu: float,
) -> tuple[float, float, float, float] | None:
    """The automatically-sized tap/guard ring (issue #1493): composed the
    same way `diff_pair`/`esd_device`/`bjt_array` already compose
    `_ring_layout`, sized off `well_box_um` (the array's own shared-footprint
    box, computed by `_mos_array_layout` regardless of `flavor`). Returns the
    ring's own well-tie box, or ``None`` when none is drawn."""
    if info["ring"] is None or not pcell.add_guard_ring:
        return None
    from klayout_tools.gen import _insert_boxes

    ring_well_mark_box: tuple[float, float, float, float] | None = None
    # The ring's own well tie (independent of the device-array well the
    # caller draws first, which already merges with it on the same
    # `well_layer` -- mirrors `_diff_pair_layout`'s identical
    # "both land on the same layer, so they simply merge" ring
    # well-tie composition): only for `flavor == 'pfet'`, so the
    # default `flavor='nfet'` case never encloses an NMOS array
    # in a well the way #421's diff_pair regression test guards
    # against.
    if pcell.well_present and pcell.flavor == "pfet":
        ox, oy = info["ring_offset_um"]
        ring_well_mark_box = ring_well_box_um(pcell, info["ring"], ox, oy, dbu)
        _insert_boxes(cell, layout.layer(pcell.well_layer), dbu, [ring_well_mark_box])
    _draw_composed_guard_ring(
        pcell,
        layout.layer(pcell.tap_layer),
        li_metal,
        li_contact,
        dbu,
        info,
    )
    return ring_well_mark_box


def _insert_dummy_markers(
    pcell: _MosArrayAttrs,
    cell: Any,
    layout: Any,
    info: dict[str, Any],
    unit_boxes: dict[str, list[tuple[float, float, float, float]]],
    dbu: float,
) -> None:
    """Dummy-device marker (issue #491): drawn only over dummy_cells' gate
    footprint (unit_boxes["poly"], the exact geometry `klt extract`'s
    nfet_gate/pfet_gate regions are built from) -- never over a real cell --
    so the deck's existing dummy-suppression guards (#295/#462) drop these
    gates from the extracted netlist instead of reporting them as unmatched
    devices under `klt lvs`."""
    if not pcell.dummy_present or not info["dummy_cells"]:
        return
    from klayout_tools.gen import _insert_boxes

    li_dummy = layout.layer(pcell.dummy_layer)
    for c in info["dummy_cells"]:
        _insert_boxes(cell, li_dummy, dbu, unit_boxes["poly"], c["x0_um"], c["y0_um"])


def _insert_npc_marks(
    pcell: _MosArrayAttrs,
    cell: Any,
    layout: Any,
    li_contact: int,
    li_poly: int,
    dbu: float,
) -> None:
    """NPC over the poly contacts (issue #2934), on a family that resolves
    an NPC layer (``npc_present``)."""
    if not pcell.npc_present:
        return
    from klayout_tools.gen import _draw_npc_over_poly_contacts

    _draw_npc_over_poly_contacts(
        cell,
        layout.layer(pcell.npc_layer),
        li_contact,
        li_poly,
        dbu,
        pcell.npc_margin_um,
        pcell.npc_min_space_um,
    )
