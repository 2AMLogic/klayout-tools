"""The response's ``power`` echo for ``klt place-and-route`` (issue #1091).

Moved verbatim out of ``run_place_and_route``'s single-corner body (issue
#10203, to keep ``place_and_route.py`` under its size ceiling): what
``request.power`` drove -- masters, pitch, straps, connects, the preset name
-- plus the ``row_rail`` fallback's own echo (issue #1442), each field
documented where it is built. Nothing is measured here; the DEF audit that
fills ``power.placed`` is :mod:`klayout_tools.place_and_route_power_audit`.
"""

from __future__ import annotations

from typing import Any

from .place_and_route_cell_libraries import _ROW_RAIL_STRAP
from .place_and_route_pdn_script import _pdn_connects_applied
from .place_and_route_power_pins import rail_label_evidence
from .place_and_route_power_request import _effective_tapcell_distance
from .place_and_route_power_supplies import response_block as _supply_measurement
from .place_and_route_row_cut_halo import _effective_row_cut_halo
from .place_and_route_script import _filler_masters, _tapcell_masters


def row_rail_response_block(
    power: dict[str, Any] | None,
    cell_library: str,
    library: dict[str, Any] | None,
    target_stage: str,
) -> dict[str, Any]:
    """The response's ``power.row_rail`` block (issue #1442): the row-rail
    fallback the ``"route"`` stage emits without ``request.power``."""
    # `row_rail` (issue #1442): reports the separate, `request.power`-
    # independent fallback :func:`~klayout_tools.place_and_route_script._row_rail_lines`
    # may have emitted at the start of the `"route"` stage -- why it exists
    # and why it is never active when `power is not None` is in its own and
    # :data:`_ROW_RAIL_STRAP`'s docstrings. `emitted` is `True` only once a run both
    # omitted `request.power` *and* reached the `"route"` stage on a `cell_library`
    # with a verified :data:`_ROW_RAIL_STRAP` entry; its `filler_masters`
    # mirror `power.filler_masters` (the fallback drives that `"route"`-only
    # `filler_placement`, safe: its obstruction precedes `global_route`).
    row_rail_emitted = (
        power is None and target_stage == "route" and cell_library in _ROW_RAIL_STRAP
    )
    if row_rail_emitted:
        rail_layer, _w, _p, _o, rail_power_net, rail_ground_net = _ROW_RAIL_STRAP[
            cell_library
        ]
        row_rail_info: dict[str, Any] = {
            "emitted": True,
            "layer": rail_layer,
            "power_net": rail_power_net,
            "ground_net": rail_ground_net,
            "filler_masters": list(_filler_masters(cell_library, library)),
        }
    else:
        row_rail_info = {
            "emitted": False,
            "layer": None,
            "power_net": None,
            "ground_net": None,
            "filler_masters": [],
        }
    return row_rail_info


def power_response_block(
    power: dict[str, Any] | None,
    cell_library: str,
    library: dict[str, Any] | None,
    target_stage: str,
    macros: list[dict[str, Any]],
    stages: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(power_info, row_rail_info)``: the response's additive ``power``
    block -- what ``request.power`` drove -- and its ``row_rail`` member.
    Pure construction from the validated ``power``/``library`` inputs; the
    measured ``power.placed`` audit is attached by the caller.
    ``row_cut_halo_um`` (issue #10203) echoes the halo the ``tapcell`` call
    put on the row cut around ``macros``.

    ``global_connections`` (issue #10923) echoes the caller's own
    ``add_global_connection`` rules, normalized, in request order -- ``[]``
    when none were given or ``request.power`` was omitted. A rule that names
    a ``net`` (issue #12386) keeps it; the others target ``power_net`` or
    ``ground_net``.
    ``unconnected_supplies`` and ``crossed_supplies`` restate the floorplan
    stage's own measurements from ``stages`` (``None`` without one); like
    ``placed``, which the caller attaches, they are measured, not configured.
    """
    # Additive field (issue #1091): reports what `request.power` actually drove, so a
    # caller can tell a signal-only "route" result from a power-complete one without
    # parsing the DEF for a missing `SPECIALNETS` section. See "Power delivery" in
    # docs/cli/place-and-route.md. `pdn`/`global_connect` are `True` once
    # `request.power` is present (both run unconditionally together, at the end of the
    # `"floorplan"` stage -- every run reaches at least that stage).
    # `tapcell_master`/`endcap_master`/`filler_masters` name the per-library masters
    # :func:`_power_delivery_lines`/the `"route"` stage's own `filler_placement` call
    # actually used -- **not** a live placed-instance count (OpenROAD reports that only
    # via a `report_design_area`/`get_cells`-style query the flow does not yet thread
    # through its per-stage `-metrics` mechanism; see `place_and_route.py`'s docstring,
    # "Scope deliberately excluded"). `filler_masters` is `[]` unless this run actually
    # reached the `"route"` stage (the `"floorplan"`-stage `tapcell`/PDN Tcl always runs
    # first, but `filler_placement` is a `"route"`-stage-only call). Both master fields
    # are `None` on a `_NO_TAPCELL_LIBRARIES` library (issue #2441) even though
    # `request.power` ran and `pdn`/`global_connect` are `True` -- that library has no
    # tap/endcap masters to name, and naming one would be the invention the cell-library
    # tables' verified-not-guessed convention exists to avoid. `straps`/`connects`
    # (issue #1133) echo exactly what `_power_delivery_lines` actually put on each
    # `add_pdn_stripe`/`add_pdn_connect` call -- so a caller citing a real platform PDN
    # config (e.g. gf180's own `pdn_grid_strategy_9t_6M.cfg`) can tell whether its
    # request reproduced that config's `-spacing`/`-max_columns`/`-ongrid`/`-split_cuts`
    # or silently fell back to `place_and_route_script`'s plain defaults, without
    # re-deriving it from the request document itself. `connects` always lists one entry
    # per consecutive strap pair (built via :func:`_pdn_connects_applied`), whether
    # or not the caller supplied `power.connects[]` tuning for it. `split_cuts_drc`
    # (issue #9239, attached below by
    # :mod:`klayout_tools.place_and_route_split_cuts`) is the deck's split-cut rules
    # measured on `gds_path` (`null` unless a routed gf180mcu run split cuts).
    # `preset` (issue #2123) echoes the `request.power.preset` name
    # `straps`/`connects` came from (`None` for a hand-supplied block, and for a
    # `request.power`-less run). Because `straps`/`connects` are echoed identically
    # either way -- a preset resolves into the *same* validated values an explicit
    # request produces, before any Tcl is emitted
    # (:func:`~klayout_tools.place_and_route_power_request._resolve_pdn_preset`) --
    # this field is what tells a reader *which* of the two a given response
    # describes, keeping a preset auditable rather than opaque.
    row_rail_info = row_rail_response_block(power, cell_library, library, target_stage)
    if power is None:
        power_info: dict[str, Any] = {
            "preset": None,
            "connects_overridden": False,
            "pdn": False,
            "global_connect": False,
            "power_net": None,
            "ground_net": None,
            "tapcell_master": None,
            "tapless": False,
            "endcap_master": None,
            "tapcell_distance_um": None,
            "row_cut_halo_um": None,
            "filler_masters": [],
            "straps": [],
            "connects": [],
            "global_connections": [],
            "unconnected_supplies": _supply_measurement(stages or []),
            "crossed_supplies": _supply_measurement(stages or [], "crossed_supplies"),
            "row_rail": row_rail_info,
        }
    else:
        tap_master, endcap_master, table_distance_um = _tapcell_masters(
            cell_library, library
        )
        tapcell_distance_um = _effective_tapcell_distance(power, table_distance_um)
        power_info = {
            "preset": power["preset"],
            "connects_overridden": power["connects_overridden"],
            "pdn": True,
            "global_connect": True,
            "power_net": power["power_net"],
            "ground_net": power["ground_net"],
            "tapcell_master": tap_master,
            "tapless": tap_master is None,
            "endcap_master": endcap_master,
            "tapcell_distance_um": tapcell_distance_um,
            "row_cut_halo_um": _effective_row_cut_halo(cell_library, library, macros),
            "filler_masters": (
                list(_filler_masters(cell_library, library))
                if target_stage == "route"
                else []
            ),
            "straps": [dict(strap) for strap in power["straps"]],
            "connects": _pdn_connects_applied(power),
            "global_connections": [
                dict(rule) for rule in power.get("global_connections", ())
            ],
            "unconnected_supplies": _supply_measurement(stages or []),
            "crossed_supplies": _supply_measurement(stages or [], "crossed_supplies"),
            "row_rail": row_rail_info,
        }

        power_info.update(rail_label_evidence(power, cell_library, library))
    return power_info, row_rail_info
