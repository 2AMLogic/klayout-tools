"""Merge DEF and cell GDS views, validate the result, and apply post-route repairs.

KLayout reads each GDS view at a consistent DBU. The single-pin net pass
runs on the merged hierarchy before the cell and DIEAREA checks. Metal and
via repairs then operate on the validated geometry before writing the GDS.

The merge and every repair run at the tech LEF's DBU, where those rules are
measured; only the finished stream is rescaled onto the DBU it is written
at (issue #11211).
"""

from __future__ import annotations

import os
import tempfile
from functools import cache
from typing import Any

from ._c_stdout import native_stdout_to_stderr, read_layout
from ._layout import write_layout
from .gen_compose_dbu import (
    MAX_DBU_FACTOR,
    DbuReconcileError,
    assert_scale_fits,
    dbu_matches,
    exact_dbu_factor,
    rescale_stream,
)
from .pdk_output_dbu import required_stream_dbu
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_def_syntax import _reject_def_empty_statements
from .place_and_route_gds_cells import resolve_shared_cells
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
    kdb: Any,
    main_layout: Any,
    gds_path: str,
    *,
    provides: frozenset[str] | None = None,
    sources: dict[str, str] | None = None,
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

    ``provides`` marks a macro view (the standard-cell view, read first,
    passes none): its cells are first settled against those the stream
    already defines (:func:`~klayout_tools.place_and_route_gds_cells.
    resolve_shared_cells`, issue #11290), so ``Layout.read`` never lays one
    definition over another.
    """
    scratch = kdb.Layout()
    read_layout(scratch, gds_path)
    if scratch.dbu != main_layout.dbu:
        scratch.transform(kdb.ICplxTrans(scratch.dbu / main_layout.dbu))
        scratch.dbu = main_layout.dbu
    if provides is not None:
        resolve_shared_cells(
            kdb,
            main_layout,
            scratch,
            gds_path=gds_path,
            provides=provides,
            sources={} if sources is None else sources,
        )

    # Temp-file round trip rather than ``Layout.write_bytes``/``read_bytes``:
    # the in-memory byte API is 0.30-only (issue #5768).
    with tempfile.TemporaryDirectory() as tmp:
        scratch_path = os.path.join(tmp, "scratch.gds")
        write_layout(scratch, scratch_path, PlaceAndRouteError)
        with native_stdout_to_stderr():
            main_layout.read(scratch_path, kdb.LoadLayoutOptions())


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
    # path is the one imported, and views stay in declaration order.
    imported: set[str] = set()
    sources: dict[str, str] = {}
    for macro in macros:
        gds = macro["gds"]
        if gds is None:
            continue
        canonical = os.path.realpath(gds)
        if canonical in imported:
            continue
        imported.add(canonical)
        provides = frozenset(
            other["cell_name"]
            for other in macros
            if other.get("cell_name")
            and other["gds"] is not None
            and os.path.realpath(other["gds"]) == canonical
        )
        merge_view(gds, "macro", provides=provides, sources=sources)


def _output_dbu_step(current_dbu_um: float, output_dbu_um: float | None) -> int:
    """Signed integer step from the merged GDS's native dbu to the dbu it is
    written at (issues #4482, #11211).

    ``0`` keeps the native dbu, ``n > 0`` refines by ``n``, and ``-n``
    coarsens by ``n``. Either conversion then checks the finished geometry."""
    if output_dbu_um is None or dbu_matches(current_dbu_um, output_dbu_um):
        return 0
    try:
        step = exact_dbu_factor(current_dbu_um, output_dbu_um)
        if step is None:
            raise DbuReconcileError("the dbus must be related by a whole number")
        if step > MAX_DBU_FACTOR:
            raise DbuReconcileError(
                f"factor {step} exceeds KLayout's database-unit range"
            )
    except DbuReconcileError as exc:
        raise PlaceAndRouteError(
            f"cannot convert the merged GDS from native dbu {current_dbu_um} um "
            f"to output dbu {output_dbu_um} um: {exc}"
        ) from exc
    return -step if output_dbu_um > current_dbu_um else step


def _refine_dbu(layout: Any, top: Any, factor: int, base_dbu: float) -> None:
    """Lossless integer dbu refinement: every coordinate scales by ``factor``
    and the dbu shrinks by the same factor, so micron geometry is unchanged.
    Refused, before anything is scaled, when a result would not fit."""
    if factor > 1:
        try:
            assert_scale_fits(layout, top, factor)
        except DbuReconcileError as exc:
            raise PlaceAndRouteError(f"the merged GDS {exc}") from exc
        layout.scale_and_snap(top, 1, factor, 1)
        layout.dbu = base_dbu / factor


def _coarsen_dbu(layout: Any, target_dbu: float) -> None:
    """Exact dbu coarsening of the finished merge (issue #11211) through
    ``klt rescale``'s check (:func:`rescale_stream`), which names an
    off-grid value and refuses before touching the layout."""
    native_dbu = layout.dbu
    try:
        rescale_stream(layout, target_dbu)
    except DbuReconcileError as exc:
        raise PlaceAndRouteError(
            f"the merged GDS {exc} (its native dbu is {native_dbu} um; "
            f"request.output_dbu_um {native_dbu} writes it at that dbu instead)"
        ) from exc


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

    ``output_dbu_um`` names the dbu the GDS is written at: the request's own
    value when given, else the family's declared stream dbu
    (:func:`~klayout_tools.pdk_output_dbu.required_stream_dbu`, ``0.001`` on
    gf180mcu, whose native deck's ``DBU`` rule rejects the tech LEF's own
    ``0.0005``), else the tech LEF's (issue #11211).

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

        # Issues #4482/#11211: resolve the output dbu before any further work
        # so a non-integer request fails fast with no output written. An
        # explicit `output_dbu_um` wins; without one, a family declaring a
        # required stream dbu (gf180mcu: 0.001, which its native deck's `DBU`
        # rule demands) gets it, as `klt gen` and `klt gen-compose` write it.
        target_dbu = (
            output_dbu_um
            if output_dbu_um is not None
            else required_stream_dbu(pdk_info)
        ) or main_layout.dbu
        dbu_step = _output_dbu_step(main_layout.dbu, target_dbu)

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
            coarsen_grid=-dbu_step if dbu_step < 0 else None,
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
    # The repairs above measure their rules at the tech LEF's dbu, so the
    # stream is converted only here (issue #11211): exactly, or refused.
    with post_route_pass("dbu_refine", note=_SILENT_UNTIL_IT_RETURNS):
        if dbu_step < 0:
            _coarsen_dbu(top_only, target_dbu)
        else:
            _refine_dbu(top_only, top, dbu_step, main_layout.dbu)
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
