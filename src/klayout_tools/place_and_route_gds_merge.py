"""Merge DEF and cell GDS views, validate the result, and apply post-route repairs.

KLayout reads each GDS view at a consistent DBU. The single-pin net pass
runs on the merged hierarchy before the cell and DIEAREA checks. Metal and
via repairs then operate on the validated geometry before writing the GDS.
"""

from __future__ import annotations

import os
import tempfile
from functools import cache
from typing import Any

from ._c_stdout import native_stdout_to_stderr, read_layout
from ._layout import write_layout
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_def_syntax import _reject_def_empty_statements
from .place_and_route_m4_grid import repair_m4_grid
from .place_and_route_merge_checks import (
    check_die_area_bounds,
    check_empty_and_orphan_cells,
)
from .place_and_route_min_area import repair_min_area
from .place_and_route_pin_conductor import (
    _lef_net_layer_gds_map,
    _stage_pin_conductor_layer_map,
)
from .place_and_route_post_route import (
    narrated,
    post_route_pass,
    post_route_step,
    require_artifact,
)
from .place_and_route_power_stack import repair_power_stack
from .place_and_route_single_pin_nets import (
    _DEF_INSTANCE_NAME_PROPERTY_ID as _DEF_INSTANCE_NAME_PROPERTY_ID,
)
from .place_and_route_single_pin_nets import stamp_single_pin_def_net_names
from .place_and_route_via_pad import trim_via_pads


def _merge_gds_view(
    kdb: Any, main_layout: Any, gds_path: str, *, skip_populated: bool = False
) -> None:
    """Merge a GDS view (the standard-cell library GDS, or a macro's own
    declared ``gds``) into ``main_layout``, preserving ``main_layout``'s own
    DBU regardless of ``gds_path``'s own declared DBU (issue #1090).

    A plain ``main_layout.read(gds_path)`` on an existing, non-empty
    ``Layout`` silently *adopts* the incoming GDS stream's own DBU whenever
    it differs from ``main_layout.dbu``, without rescaling geometry already
    present: every DEF-derived shape (correct at the DEF's own DBU, itself
    resolved from the tech LEF per #1032) then gets silently *reinterpreted*
    at the GDS's own DBU, doubling (or halving) every DEF-derived coordinate
    in real microns while the standard-cell/macro geometry from this same
    read stays correct -- a plausible-looking but wrong merged GDS that
    passes the "empty (unmatched) cells"/"orphan cells" checks below.

    Reading the incoming view into its own scratch ``Layout``, rescaling it
    (only when its DBU differs) to ``main_layout.dbu``, and re-serializing
    it via a temp file keeps both sides in one coordinate system: the
    DBU-adoption above then only ever applies to the scratch layout's own
    (already-rescaled) content, never to ``main_layout``'s existing geometry.

    A Magic view is refused (issue #10749) through the shared guarded reader.

    With ``skip_populated``, a cell the view shares with ``main_layout``
    that already carries geometry or instances there is emptied in the
    scratch copy first, so the read adds nothing to it: the earlier view's
    definition stands and the instances reaching it from this view are kept.
    The standard-cell view needs neither (it is read first); a macro view
    does (issue #11290) -- a routed block used as a hard macro carries the
    library masters it placed, and ``Layout.read`` would otherwise lay a
    second copy of each onto the library's own.
    """
    scratch = kdb.Layout()
    read_layout(scratch, gds_path)
    if scratch.dbu != main_layout.dbu:
        scratch.transform(kdb.ICplxTrans(scratch.dbu / main_layout.dbu))
        scratch.dbu = main_layout.dbu
    if skip_populated:
        _drop_populated(main_layout, scratch)

    # Temp-file round trip rather than ``Layout.write_bytes``/``read_bytes``:
    # the in-memory byte API is 0.30-only (issue #5768).
    with tempfile.TemporaryDirectory() as tmp:
        scratch_path = os.path.join(tmp, "scratch.gds")
        write_layout(scratch, scratch_path, PlaceAndRouteError)
        with native_stdout_to_stderr():
            main_layout.read(scratch_path, kdb.LoadLayoutOptions())


def _drop_populated(main_layout: Any, scratch: Any) -> None:
    """Empty every ``scratch`` cell whose name ``main_layout`` already holds
    with shapes or child instances. The empty cells a DEF/LEF read leaves for
    masters are not populated, so a macro view still fills its own master's
    placeholder."""
    populated = {
        cell.name
        for cell in main_layout.each_cell()
        if cell.child_instances()
        or any(cell.shapes(index).size() for index in main_layout.layer_indexes())
    }
    for cell in scratch.each_cell():
        if cell.name in populated:
            for index in scratch.layer_indexes():
                cell.shapes(index).clear()
            cell.clear_insts()


def _merge_library_views(
    kdb: Any, layout: Any, cell_gds: str, macros: list[dict[str, Any]]
) -> None:
    def merge_view(path: str, kind: str, **options: Any) -> None:
        try:
            _merge_gds_view(kdb, layout, path, **options)
        except Exception as exc:
            raise PlaceAndRouteError(
                f"could not read {kind} GDS view '{path}' for GDS merge: {exc}"
            ) from exc

    merge_view(cell_gds, "standard-cell")
    # Every placement of a shared hard-macro master may declare the same GDS.
    # KLayout merges same-named cells on read, so importing one file once per
    # placement piles its geometry into the shared master again each time
    # (issue #9682). Key on the canonical path so a relative, absolute or
    # symlinked spelling of one file counts once; the first declaration's own
    # path is the one imported, and views stay in declaration order. Each
    # view leaves alone the cells an earlier view already populated.
    imported: set[str] = set()
    for macro in macros:
        gds = macro["gds"]
        if gds is None:
            continue
        canonical = os.path.realpath(gds)
        if canonical in imported:
            continue
        imported.add(canonical)
        merge_view(gds, "macro", skip_populated=True)


def _output_dbu_factor(current_dbu_um: float, output_dbu_um: float | None) -> int:
    """Integer factor by which to refine the merged GDS's dbu (issue #4482).

    ``1`` when ``output_dbu_um`` is unset or equals the current dbu. Raises
    :class:`PlaceAndRouteError` for a coarsening or non-integer ratio rather
    than snapping geometry."""
    if output_dbu_um is None:
        return 1
    ratio = current_dbu_um / output_dbu_um
    factor = round(ratio)
    if factor < 1 or abs(ratio - factor) > 1e-6 * factor:
        raise PlaceAndRouteError(
            f"request.output_dbu_um {output_dbu_um} um must divide the merged "
            f"GDS's native dbu {current_dbu_um} um by a whole number (a "
            "lossless refinement); coarsening or a non-integer ratio would "
            "snap geometry"
        )
    return factor


def _refine_dbu(layout: Any, top: Any, factor: int, base_dbu: float) -> None:
    """Lossless integer dbu refinement: every coordinate scales by ``factor``
    and the dbu shrinks by the same factor, so micron geometry is unchanged."""
    if factor > 1:
        layout.scale_and_snap(top, 1, factor, 1)
        layout.dbu = base_dbu / factor


def read_routed_def(
    def_path: str,
    lef_files: list[str],
    layer_map_path: str | None,
    database_microns: int | None,
    *,
    routes_only: bool = False,
    read_lef_with_def: bool = True,
) -> tuple[Any, dict[str, Any]]:
    """Read the DEF with its physical layer map and technology database unit."""
    import klayout.db as kdb

    opts = kdb.LoadLayoutOptions()
    lefdef_config = opts.lefdef_config
    lefdef_config.lef_files = lef_files
    lefdef_config.read_lef_with_def = read_lef_with_def
    if database_microns is not None:
        lefdef_config.dbu = 1.0 / database_microns

    if routes_only:
        # Read only wires and via masters. The placed source owns every device
        # and the caller binds its formal ports on physical conductors.
        lefdef_config.produce_pins = False
        lefdef_config.produce_labels = False
        lefdef_config.produce_lef_pins = False
        lefdef_config.produce_lef_labels = False
        lefdef_config.produce_obstructions = False
        lefdef_config.produce_cell_outlines = False
        lefdef_config.produce_blockages = False
        lefdef_config.produce_placement_blockages = False
        lefdef_config.produce_fills = False
        lefdef_config.produce_regions = False

    main_layout = kdb.Layout()
    _reject_def_empty_statements(def_path)
    try:
        # Keep the PDK map unchanged; the derived map lives only for the read.
        with tempfile.TemporaryDirectory(prefix="klt-pin-conductor-") as tmp:
            staged_path = os.path.join(tmp, "layer.map")
            pin_conductor_info = _stage_pin_conductor_layer_map(
                layer_map_path, staged_path
            )
            if layer_map_path is not None:
                lefdef_config.map_file = (
                    staged_path
                    if pin_conductor_info["status"] == "staged"
                    else layer_map_path
                )
            with native_stdout_to_stderr():
                main_layout.read(def_path, opts)
    except Exception as exc:  # klayout raises RuntimeError for bad/unknown streams
        raise PlaceAndRouteError(
            f"could not read DEF '{def_path}' for GDS merge: {exc}"
        ) from exc

    return main_layout, pin_conductor_info


#: ``note`` on the ``started`` line of a pass made of native KLayout calls.
#: They hold the interpreter lock, so the heartbeat thread prints nothing
#: while one runs (as for ``klt extract``, issue #8469): the silence is
#: expected, and a ``finished`` line that never comes is the hang signal.
_SILENT_UNTIL_IT_RETURNS = (
    "the heartbeat may stay silent until it returns: "
    "KLayout calls hold the interpreter lock"
)


@narrated
def _merge_def_to_gds(
    *,
    def_path: str,
    tech_lef: str,
    cell_lef: str,
    pdk_info: dict[str, Any],
    cell_library: str,
    hdl_toplevel: str,
    macros: list[dict[str, Any]],
    out_path: str,
    output_dbu_um: float | None = None,
) -> dict[str, Any]:
    """Merge the routed DEF with the resolved standard-cell GDS view into a
    single GDS -- ported directly from ORFS's ``def2stream.py`` (survey
    section 4) onto this repo's ``klayout.db`` package, in-process. Never
    shells out to a ``klayout`` binary (matching ``klt drc``'s existing
    in-process ``pya`` posture).

    ``macros`` (issue #438) additionally merges each hard macro's own GDS
    view (when its request entry declared one via ``gds``) alongside the
    standard-cell GDS view -- once per distinct file, however many placements
    declare it (issue #9682) -- keyed by the macro's own LEF ``MACRO`` name
    (``macro["cell_name"]``, resolved once at request-validation time via
    :func:`klayout_tools.lef_header.read_lef_header` -- the DEF reader
    creates one cell per distinct macro reference, named after its LEF
    ``MACRO``, exactly like a standard cell). A macro with no declared
    ``gds`` is exempted from the "missing (unmatched) cell" check below
    instead -- an abstract-only macro instance (this issue's own DEF-level
    placement/obstruction verification does not need a real GDS view) is
    expected to stay empty, not an error.

    Returns ``{"path": <str | None>, "resolution": <str>, "def_net_names":
    {...}, "min_area_repair": {...}}``. ``path``/``resolution`` describe the
    :func:`~klayout_tools.pdk.resolve_klayout_layer_map` result actually
    applied (or not) to this merge, so the caller can surface it in the
    response envelope's ``layer_map`` field (issue #1029) -- a caller has no
    other way to tell whether the merged GDS's routing shapes got a
    guaranteed-matching layer/datatype assignment. ``def_net_names`` is
    the single-pin stamping report (issue #1488), which the caller surfaces
    as the sibling ``def_net_names`` response field.
    ``min_area_repair`` is
    :func:`~klayout_tools.place_and_route_min_area.repair_min_area`'s own
    report (issue #2139) -- what the post-route minimum-area repair pass
    drew, and what it could **not** repair safely -- surfaced as the sibling
    ``min_area_repair`` response field for the same reason: a caller has no
    other way to tell whether the merged GDS it just got back really clears
    the PDK's own ``*.area.*`` rules. ``via_pad_trim`` is
    :func:`~klayout_tools.place_and_route_via_pad.trim_via_pads`'s report
    (issue #4495), surfaced as the sibling ``via_pad_trim`` response field.
    ``power_stack_repair`` is
    :func:`~klayout_tools.place_and_route_power_stack.repair_power_stack`'s
    report (issue #6909), surfaced as the sibling ``power_stack_repair``
    response field. ``m4_grid_repair`` is
    :func:`~klayout_tools.place_and_route_m4_grid.repair_m4_grid`'s report
    (issue #7817), surfaced as the sibling ``m4_grid_repair`` response field.
    ``pin_conductor`` reports derived-map staging (issue #5700).

    Every pass -- the reads and checks around the repair ones included --
    announces itself on stderr and in the record file beside ``out_path``
    (:mod:`~klayout_tools.place_and_route_post_route`, issue #10927).
    """
    # Deferred import: `place_and_route.py` imports this function back at
    # module scope (to preserve `klayout_tools.place_and_route.
    # _merge_def_to_gds` as a working import/monkeypatch path), so importing
    # these names from there at *this* module's own top level would be a
    # circular import. Mirrors `place_and_route_sta.py`'s identical pattern
    # for the reverse dependency. `read_lef_header` is included here (rather
    # than imported directly from `lef_header.py`, like
    # `read_lef_macro_pin_ports` at this module's own top level) because the
    # test suite monkeypatches `place_and_route.read_lef_header` expecting
    # this function to observe it -- only a deferred, looked-up-by-name
    # import makes that visible.
    import klayout.db as kdb

    from .pdk import resolve_klayout_layer_map
    from .place_and_route import _resolve_gds_view, read_lef_header

    cell_gds = _resolve_gds_view(pdk_info, cell_library)
    layer_map_path, layer_map_resolution = resolve_klayout_layer_map(pdk_info)

    tech_lef_header = read_lef_header(tech_lef)
    with post_route_pass("def_read", note=_SILENT_UNTIL_IT_RETURNS):
        main_layout, pin_conductor_info = read_routed_def(
            def_path,
            [tech_lef, cell_lef, *(macro["lef"] for macro in macros)],
            layer_map_path,
            tech_lef_header["database_microns"],
        )

    top_cell = main_layout.cell(hdl_toplevel)
    if top_cell is None:
        raise PlaceAndRouteError(
            f"DEF '{def_path}' does not define top cell '{hdl_toplevel}'"
        )
    top_cell_index = top_cell.cell_index()

    # Clear every non-top cell except LEF-via cells (KLayout prepends
    # "VIA_" when reading a DEF that instantiates a LEF via) and DEF fill
    # cells -- matching def2stream.py's own orphan-cell handling exactly.
    for cell in main_layout.each_cell():
        if cell.cell_index() != top_cell_index:
            if not cell.name.startswith("VIA_") and not cell.name.endswith("_DEF_FILL"):
                cell.clear()

    with post_route_pass("library_merge", note=_SILENT_UNTIL_IT_RETURNS):
        _merge_library_views(kdb, main_layout, cell_gds, macros)

        # Issue #4482: resolve the opt-in output dbu before any further work
        # so a non-integer / coarsening request fails fast with no output
        # written.
        dbu_factor = _output_dbu_factor(main_layout.dbu, output_dbu_um)

        top_only = kdb.Layout()
        top_only.dbu = main_layout.dbu
        top = top_only.create_cell(hdl_toplevel)
        top.copy_tree(main_layout.cell(hdl_toplevel))

    # Some invalid layouts fail before any pass needs the map. Cache the NET
    # result only for this merge so a later invocation sees a changed map.
    @cache
    def net_layers() -> dict[str, tuple[int, int]]:
        return _lef_net_layer_gds_map(layer_map_path)

    # Issue #1488: give each *unrouted single-pin* DEF net a shape carrying
    # its own DEF net name, since the reader only ever stamped
    # `net_property_name` onto routed geometry. Runs on the merged
    # `top_only`/`top` pair (not `main_layout`: the coverage guard inside
    # needs the cell GDS view's real drawn conductor), before the checks
    # below so everything they verify covers the final, as-written geometry.
    with post_route_pass("single_pin_nets"):
        def_net_names_info = stamp_single_pin_def_net_names(
            kdb,
            layout=top_only,
            top_cell=top,
            def_path=def_path,
            lef_paths=[cell_lef, *(macro["lef"] for macro in macros)],
            net_layers=net_layers,
        )

    with post_route_pass("merge_checks"):
        check_empty_and_orphan_cells(top_only, hdl_toplevel, macros)
        die_area_um = check_die_area_bounds(
            def_path, top_only, top, tech_lef_header, cell_lef, read_lef_header
        )

    # Issue #2139: floor every routed-metal polygon against its own layer's
    # minimum-*area* rule before writing. The tech LEF's own via cells
    # (sky130's `L1M1_PR_MR`/`M2M3_PR`) and OpenROAD's PDN via patches draw
    # metal legal in isolation but below the `*.area.*` floor once it is the
    # whole merged polygon -- the `place-and-route` half of the gap #2075
    # fixed for `gen-compose`'s landing pads. Runs last, on the final
    # `top_only`/`top` geometry: after the DIEAREA guard above (which must
    # judge the *merge's* extent, not this pass's patches, and whose parsed
    # die box is reused to keep every patch inside it) and after the #1488
    # marker pass (drawn inside existing conductor, so no merged polygon's
    # area changes).
    with post_route_step("min_area_repair"):  # issue #9493: failures name the pass
        min_area_info = repair_min_area(
            kdb,
            layout=top_only,
            top_cell=top,
            variant=pdk_info["variant"],
            routing_layers=set(net_layers().values()),
            die_area_um=die_area_um,
        )

    # Issue #6909: repair the pdngen M2 -> M5 power stack's deck-measured
    # V4 enclosure (V4.M4.EN.1 / V4.M5.EN.2) and M3 stub tip-to-side
    # (M3.S.2) violations on the merged geometry -- ASAP7-only, a
    # documented no-op everywhere else. After the min-area pass (whose area
    # floors these patches can only grow) and BEFORE the via-pad trim, so
    # that trim's tip_check measures the geometry this pass leaves behind.
    net_via_layers = _lef_net_layer_gds_map(layer_map_path, ("NET", "VIA"))
    with post_route_step("power_stack_repair"):
        power_stack_info = repair_power_stack(
            kdb,
            layout=top_only,
            top_cell=top,
            variant=pdk_info["variant"],
            lef_to_gds=net_via_layers,
        )

    # Issue #7817: repair the router's own off-grid M4 (M4.AUX.1/AUX.2
    # track-grid, M4.W.3 even-multiple width) on the merged geometry --
    # ASAP7-only, a no-op elsewhere. After repair_power_stack, before the
    # via-pad trim (whose tip_check measures what this pass leaves).
    with post_route_step("m4_grid_repair"):
        m4_grid_info = repair_m4_grid(
            kdb,
            layout=top_only,
            top_cell=top,
            variant=pdk_info["variant"],
            lef_to_gds=net_via_layers,
        )

    # Issue #4495: ASAP7-only trim of redundant VIA_* M1 landing pads (a
    # documented no-op, GDS untouched, for every other PDK family). Runs
    # after the min-area pass; the dropped pads are wire-covered, so the
    # repair's areas are unchanged. #5740: the routed DEF rides along too.
    with post_route_step("via_pad_trim"):
        via_pad_info = trim_via_pads(
            kdb,
            layout=top_only,
            top_cell=top,
            variant=pdk_info["variant"],
            lef_to_gds=net_layers(),
            def_path=def_path,
        )

    # write_layout() (see _layout.py, #320) always disables KLayout's default
    # wall-clock GDS2 BGNLIB/BGNSTR timestamps, so re-running an identical
    # place-and-route request twice produces a byte-identical merged GDS --
    # not just a byte-identical DEF (#1367).
    with post_route_pass("dbu_refine", note=_SILENT_UNTIL_IT_RETURNS):
        _refine_dbu(top_only, top, dbu_factor, main_layout.dbu)
    with post_route_pass("gds_write", note=_SILENT_UNTIL_IT_RETURNS):
        write_layout(top_only, out_path, PlaceAndRouteError)
        require_artifact("GDS", out_path)

    return {
        "output_dbu_um": top_only.dbu,
        "path": layer_map_path,
        "resolution": layer_map_resolution,
        "def_net_names": def_net_names_info,
        "min_area_repair": min_area_info,
        "power_stack_repair": power_stack_info,
        "m4_grid_repair": m4_grid_info,
        "via_pad_trim": via_pad_info,
        "pin_conductor": pin_conductor_info,
    }


# Issue #9493: the flow's entry to the merge -- the same function, with any
# failure named `def_to_gds_merge` (``place_and_route`` imports this as
# `_merge_def_to_gds`). `--from-def` calls `_merge_def_to_gds` directly, so its
# input-validation messages (a stray `;` in the user's DEF, ...) stay as they
# were; the repair passes inside are named on both paths.
merge_def_to_gds_step = post_route_step("def_to_gds_merge")(_merge_def_to_gds)
