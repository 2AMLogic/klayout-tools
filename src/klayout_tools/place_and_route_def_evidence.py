"""``klt place-and-route --from-def``'s T1 item-11 evidence for a committed
routed stream (issue #11569).

An RTL-flow digital block routed by a standalone OpenROAD script can hold a
routed DEF and a merged GDS, a passing supply-ERC run and a matching
gate-level LVS with ``power_connectivity.status: "match"`` -- and still have
no supported way to satisfy T1 item 11 ("Power delivery (structural)") for
that GDS, because the item's PDN facts came only from a native ``klt
place-and-route`` response's ``power`` echo, which describes a run this
build drove. Re-routing to obtain one is exactly what the evidence set must
not need.

This module collects the same facts from the artifacts that already exist:

- :func:`routed_def_power_block` measures them from the routed DEF itself
  through the existing DEF audit
  (:func:`~klayout_tools.place_and_route_power_audit.audit_power_delivery`):
  whether a grid is drawn (straps and layer-to-layer vias on every graded
  supply net), the strap layers, and whether the library's tap master is
  placed -- measured counts, never a configured echo, so a tap-less DEF on a
  tapped library cannot read as a ``tapcell_master`` named.
- :func:`def_gds_correspondence` shows that the DEF describes the committed
  GDS: the DEF's ``COMPONENTS`` (read through the same KLayout LEF/DEF reader
  the merge uses, so orientation and LEF origin resolve identically) against
  the GDS top cell's child-cell instances, as ``(master, placement)``
  multisets. ``klt signoff`` accepts the PDN facts only for a GDS that is the
  one the cited ERC and LVS reports hashed, so this is the fact that lets an
  *existing* GDS -- one no ``klt`` run merged -- carry the claim. The
  comparison also checks special routing and verifies, per supply, a strap
  run joined through a via cut to the grid on the committed stream. Signal
  routing is outside this comparison.

Nothing here writes to the caller's DEF or GDS: both are read, hashed and
reported; the merge's own output keeps its ``_from_def`` name.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections import Counter
from collections.abc import Iterator
from typing import Any

from ._provenance import content_hash_required
from .erc_errors import ErcError
from .erc_strap_supplies import supply_bound_nets
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_cell_libraries import (
    _NO_TAPCELL_LIBRARIES,
    _audit_filler_masters,
    _audit_tapcell_masters,
)
from .place_and_route_def_continuity import compare_grid
from .place_and_route_def_drcfill import (
    _DEF_UNITS_RE,
    _ITEM_SHAPE_RE,
    _SPECIALNETS_BEGIN_RE,
    _SPECIALNETS_END_RE,
    _halves,
    _item_points,
    _item_width,
    _records,
    _segment_boxes,
    _wire_items,
)
from .place_and_route_def_syntax import def_statement_lines
from .place_and_route_power_audit import EVIDENCE_DEF, audit_power_delivery
from .place_and_route_power_request import _validate_power_net_names
from .place_and_route_request import _validate_library
from .place_and_route_single_pin_nets import _DEF_INSTANCE_NAME_PROPERTY_ID

#: How many unmatched placements each side of a non-corresponding pair names.
_EXAMPLE_LIMIT = 5

#: KLayout's own orientation names, indexed by its ``Trans`` rotation code
#: (0-3 plain, 4-7 mirrored) -- the spelling ``def_only[]``/``gds_only[]``
#: and a reader of either file's instances recognise.
_ORIENTATIONS = ("r0", "r90", "r180", "r270", "m0", "m45", "m90", "m135")

_Placement = tuple[str, str, int, int]

#: The DEF sections besides ``SPECIALNETS`` that the reader can draw into the
#: top cell: regular routing, top-level pins and blockages. Like
#: ``_SPECIAL_SECTION``, it reads :func:`def_statement_lines` text.
_NON_GRID_SECTIONS = re.compile(
    r"^[ \t]*(NETS|PINS|BLOCKAGES)[ \t]+\d+[ \t]*;.*?^[ \t]*END[ \t]+\1\b",
    re.M | re.S,
)


def _special_records(text: str) -> dict[str, str]:
    records = _records(text, _SPECIALNETS_BEGIN_RE, _SPECIALNETS_END_RE)
    result = {}
    for record in records:
        fields = record.split(maxsplit=2)
        if len(fields) >= 2 and fields[0] == "-":
            result[fields[1]] = record
    return result


def _runs(
    record: str, kind: str = "STRIPE"
) -> Iterator[tuple[str, tuple[int, int, int, int, bool]]]:
    """Yield the ``kind``-shaped positive-width runs between distinct DEF
    points.

    The native audit counts wiring statements, including a one-point
    STRIPE that merely attaches a via. Reuse the DRCFILL reader's point
    and wildcard handling to distinguish a run from that attachment.
    """
    for item in _wire_items(record):
        shape = _ITEM_SHAPE_RE.search(item)
        width = _item_width(item)
        if not shape or shape.group(1) != kind or not width:
            continue
        boxes, _ = _segment_boxes(_item_points(item), _halves(width))
        for box in boxes:
            yield item.split()[0], box


def _placed_masters(merged_gds: str, hdl_toplevel: str) -> Counter[str]:
    """Instances per master actually placed in the merge of the DEF: an
    ``UNPLACED`` component record draws none."""
    layout = _read_layout(merged_gds, "the merged")
    masters: Counter[str] = Counter()
    top = layout.cell(hdl_toplevel)
    for (name, *_), count in _placement_multiset(layout, top, layout.dbu).items():
        masters[name] += count
    return masters


def routed_def_power_block(
    request: dict[str, Any],
    def_path: str,
    cell_library: str,
    *,
    merged_gds: str,
    hdl_toplevel: str,
) -> dict[str, Any]:
    """The ``power`` block of a ``--from-def`` response: the PDN facts T1
    item 11 grades, **measured** from the routed DEF at ``def_path``.

    The supply nets are ``request.power.power_net``/``ground_net`` when the
    request declares a ``power`` block (validated by the native flow's own
    rule; the only two ``power`` fields ``--from-def`` reads), else every
    ``SPECIALNETS`` entry the DEF carries is graded -- the audit's own
    fallback, which never invents a net name. The tap, endcap and filler
    masters are the library's: ``request.library`` when it names them, else
    the built-in tables (:func:`_audit_tapcell_masters`).

    ``pdn`` is ``True`` only when every graded supply net is present in
    ``SPECIALNETS`` and carries a positive-width ``STRIPE`` run and one PDN
    via -- the structure ``pdngen`` leaves; a rail-only DEF (the row-rail
    fallback) is ``False``. ``tapcell_master`` is the library's master only
    when ``merged_gds``, this run's merge of the DEF, places instances of it
    (a component record alone is not one), so the native item-11 rule
    (``no_tapcell_master``) reads a measured absence; ``tapless`` is ``True``
    only for a library documented tapless. ``straps[]`` lists the stripe
    layers in the DEF's own order.
    """
    library = _validate_library(request.get("library"), cell_library)
    tap_master, endcap_master = _audit_tapcell_masters(cell_library, library)
    power = request.get("power")
    power_net, ground_net = (
        _validate_power_net_names(power) if isinstance(power, dict) else (None, None)
    )
    placed = audit_power_delivery(
        def_path=def_path,
        unavailable_reason=None,
        tapcell_master=tap_master,
        endcap_master=endcap_master,
        filler_masters=_audit_filler_masters(cell_library, library),
        power_net=power_net,
        ground_net=ground_net,
        expect_fillers=True,
        placed_masters=_placed_masters(merged_gds, hdl_toplevel),
    )
    special_nets = placed["special_nets"] or []
    with open(def_path, encoding="utf-8", errors="surrogateescape") as handle:
        records = _special_records(def_statement_lines(handle.read()))
    runs = {
        name: list(dict.fromkeys(layer for layer, _ in _runs(record)))
        for name, record in records.items()
    }
    expected = [name for name in (power_net, ground_net) if name]
    by_name = {net["name"]: net for net in special_nets}
    found = [by_name[name] for name in expected if name in by_name]
    graded = found if expected else special_nets
    pdn = (
        placed["evidence"] == EVIDENCE_DEF
        and bool(graded)
        and len(found) == len(expected)
        and all(runs.get(net["name"]) and net["vias"] > 0 for net in graded)
    )
    return {
        "evidence": placed["evidence"],
        "pdn": pdn,
        "power_net": power_net,
        "ground_net": ground_net,
        "tapcell_master": tap_master if placed["tapcells"] else None,
        "tapless": tap_master is None and _tapless_library(cell_library, library),
        "endcap_master": endcap_master if placed["endcaps"] else None,
        "straps": [
            {"layer": layer}
            for layer in dict.fromkeys(
                layer for net in graded for layer in runs.get(net["name"], [])
            )
        ],
        "placed": placed,
    }


def _tapless_library(cell_library: str, library: dict[str, Any] | None) -> bool:
    """Whether the library verifiably ships no tap/endcap masters: an explicit
    ``request.library.tapcell: null``, else :data:`_NO_TAPCELL_LIBRARIES`. A
    library in neither is *unverified*, not tapless -- naming no master there
    is the honest result, not an exemption."""
    if library is not None and "tapcell" in library:
        return library["tapcell"][0] is None
    return cell_library in _NO_TAPCELL_LIBRARIES


_SPECIAL_SECTION = re.compile(
    r"^[ \t]*SPECIALNETS[ \t]+\d+[ \t]*;.*?^[ \t]*END[ \t]+SPECIALNETS\b", re.M | re.S
)


#: One special net: its name, isolated layout, the technology's cut layers,
#: and its STRIPE runs and FOLLOWPIN rails by layer.
_SpecialNet = tuple[str, Any, set[str], dict[str, Any], dict[str, Any]]


def _run_regions(record: str, kind: str, scale: Any) -> dict[str, Any]:
    import klayout.db as kdb

    regions: dict[str, Any] = {}
    for layer, (x1, y1, x2, y2, _) in _runs(record, kind):
        regions.setdefault(layer, kdb.Region()).insert(
            kdb.Box(x1, y1, x2, y2).transformed(scale)
        )
    return regions


def read_special_routing(
    def_path: str, tech_lef: str, lefs: list[str], pdk_info: dict[str, Any]
) -> Iterator[_SpecialNet]:
    """Read one special net at a time so a via on one supply cannot
    stand in for another. KLayout's via instances carry no net name.
    Remove NETS, PINS and BLOCKAGES: a layer map draws them despite
    routes_only, and they are not grid geometry.
    """
    import klayout.db as kdb

    from .pdk import resolve_klayout_layer_map
    from .place_and_route import read_lef_header
    from .place_and_route_gds_merge import read_routed_def

    with open(def_path, encoding="utf-8", errors="surrogateescape") as handle:
        text = _NON_GRID_SECTIONS.sub("", def_statement_lines(handle.read()))
    header = read_lef_header(tech_lef)
    cuts = {layer["name"] for layer in header["layers"] if layer["type"] == "CUT"}
    layer_map = resolve_klayout_layer_map(pdk_info)[0]
    units = _DEF_UNITS_RE.search(text)
    section = _SPECIAL_SECTION.search(text)
    if section is None or units is None or int(units.group(1)) == 0:
        return
    with tempfile.TemporaryDirectory(prefix="klt-specialnets-") as scratch:
        staged = os.path.join(scratch, "special.def")
        for name, record in _special_records(text).items():
            net_text = f"SPECIALNETS 1 ;\n{record}\nEND SPECIALNETS"
            isolated = text[: section.start()] + net_text + text[section.end() :]
            with open(
                staged, "w", encoding="utf-8", errors="surrogateescape"
            ) as handle:
                handle.write(isolated)
            layout, _ = read_routed_def(
                staged,
                [tech_lef, *lefs],
                layer_map,
                header["database_microns"],
                routes_only=True,
            )
            scale = kdb.ICplxTrans(1 / (int(units.group(1)) * layout.dbu))
            stripes = _run_regions(record, "STRIPE", scale)
            rails = _run_regions(record, "FOLLOWPIN", scale)
            yield name, layout, cuts, stripes, rails


def def_gds_correspondence(
    merged_gds: str,
    committed_gds: str,
    hdl_toplevel: str,
    *,
    special: Iterator[_SpecialNet],
    special_nets: list[dict[str, Any]],
    erc_spec: str | None = None,
) -> dict[str, Any]:
    """Whether the committed GDS at ``committed_gds`` is the layout the
    routed DEF describes -- the ``from_def.gds`` block of a ``--from-def
    --gds`` response.

    ``merged_gds`` is the merge that run just wrote from the DEF, so its top
    cell's instances are the DEF's ``COMPONENTS`` as KLayout's LEF/DEF reader
    placed them. Each side is reduced to a multiset of ``(master cell,
    orientation, position)`` with positions quantised to the coarser of the
    two files' dbu, so a stream written at a different dbu still compares;
    an array reference counts once per element.

    Equal placements do not show equal routing, so the measured grid is also
    compared (``compare_grid``): ``matches_def`` needs both. ``top_cell`` is
    the GDS cell compared, which ``klt signoff`` requires to be the one the
    cited ERC and LVS reports checked. With ``erc_spec``,
    ``supply_bound_nets`` lists the verified nets whose strap is on the supply
    they name (:func:`~klayout_tools.erc_strap_supplies.supply_bound_nets`);
    without one it is empty.
    """
    merged = _read_layout(merged_gds, "the merged")
    committed = _read_layout(committed_gds, "the --gds")
    committed_top = _top_cell(committed, committed_gds, hdl_toplevel)
    tolerance = max(merged.dbu, committed.dbu)
    def_instances = _placement_multiset(merged, merged.cell(hdl_toplevel), tolerance)
    gds_instances = _placement_multiset(
        committed,
        committed_top,
        tolerance,
        def_masters={name for name, *_ in def_instances},
    )
    missing: set[str] = set()
    verified: list[str] = []
    straps: dict[str, dict[str, Any]] = {}
    strap_layers: set[tuple[str, str]] = set()
    nets = {net["name"]: net for net in special_nets}
    for name, layout, cuts, stripes, rails in special:
        net = nets.get(name)
        if net is None:
            continue
        grid = compare_grid(
            layout,
            layout.cell(hdl_toplevel),
            merged,
            merged.cell(hdl_toplevel),
            committed,
            committed_top,
            cuts,
            stripes,
            rails,
        )
        missing.update(grid.missing)
        strap_layers |= grid.strap_layers
        if grid.missing or not stripes or not net["vias"]:
            continue
        if not grid.has_cut:
            missing.add(f"{name}: via cut")
        elif not rails:
            continue  # no FOLLOWPIN rail: the strap reaches no known supply
        elif not grid.straps:
            missing.add(f"{name}: strap continuity")
        else:
            verified.append(name)
            straps[name] = grid.straps
    return {
        "path": committed_gds,
        "content_hash": content_hash_required(committed_gds),
        "top_cell": committed_top.name,
        "matches_def": bool(def_instances)
        and def_instances == gds_instances
        and not missing,
        "pdn_missing_layers": sorted(missing),
        "verified_grid_nets": verified,
        "erc_spec_content_hash": (
            None if erc_spec is None else content_hash_required(erc_spec)
        ),
        "supply_bound_nets": (
            []
            if erc_spec is None
            else _bound_supplies(erc_spec, committed, committed_top, straps)
        ),
        "strap_gds_layers": [
            {"layer": layer, "gds_layer": gds_layer}
            for layer, gds_layer in sorted(strap_layers)
        ],
        "def_instances": sum(def_instances.values()),
        "gds_instances": sum(gds_instances.values()),
        "def_only": _examples(def_instances - gds_instances),
        "gds_only": _examples(gds_instances - def_instances),
    }


def _bound_supplies(
    erc_spec: str, layout: Any, top: Any, straps: dict[str, dict[str, Any]]
) -> list[str]:
    try:
        return supply_bound_nets(erc_spec, layout, top, straps)
    except ErcError as exc:
        raise PlaceAndRouteError(f"--erc-spec '{erc_spec}': {exc}") from exc


def _top_cell(layout: Any, path: str, hdl_toplevel: str) -> Any:
    """The cell named for the block, or the GDS's one top-level cell when it
    is named differently; refused when neither names exactly one."""
    named = layout.cell(hdl_toplevel)
    if named is not None:
        return named
    tops = list(layout.each_top_cell())
    if len(tops) != 1:
        raise PlaceAndRouteError(
            f"--gds GDS '{path}' has no cell named '{hdl_toplevel}' and "
            f"{len(tops)} top-level cells, so the one to compare against "
            "cannot be chosen"
        )
    return layout.cell(tops[0])


def _read_layout(path: str, what: str) -> Any:
    import klayout.db as kdb

    layout = kdb.Layout()
    try:
        layout.read(path)
    except Exception as exc:  # klayout raises RuntimeError for a bad stream
        raise PlaceAndRouteError(f"could not read {what} GDS '{path}': {exc}") from exc
    return layout


def _orientation(transform: Any) -> str:
    if transform.mag != 1 or transform.angle % 90:
        mirror = "mirrored " if transform.is_mirror() else ""
        return f"{mirror}r{transform.angle} scale={transform.mag}"
    return _ORIENTATIONS[
        int(transform.angle // 90) % 4 + (4 if transform.is_mirror() else 0)
    ]


def _placement_multiset(
    layout: Any, top: Any, tolerance: float, *, def_masters: set[str] | None = None
) -> Counter[_Placement]:
    """Read named COMPONENTS from our merge. On a caller's GDS the instance
    properties may be absent, so match DEF masters before skipping via/fill."""
    placements: Counter[_Placement] = Counter()
    for instance in top.each_inst():
        name = instance.cell.name
        if def_masters is None:
            if not instance.property(_DEF_INSTANCE_NAME_PROPERTY_ID):
                continue
        elif name not in def_masters and (
            name.startswith("VIA_") or name.endswith("_DEF_FILL")
        ):
            continue
        for transform in instance.cell_inst.each_cplx_trans():
            placements[
                (
                    name,
                    _orientation(transform),
                    round(transform.disp.x * layout.dbu / tolerance),
                    round(transform.disp.y * layout.dbu / tolerance),
                )
            ] += 1
    return placements


def _examples(placements: Counter[_Placement]) -> list[str]:
    return [
        f"{name} {orientation} ({x}, {y})"
        for name, orientation, x, y in sorted(placements)[:_EXAMPLE_LIMIT]
    ]
