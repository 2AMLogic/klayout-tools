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
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_cell_libraries import (
    _NO_TAPCELL_LIBRARIES,
    _audit_filler_masters,
    _audit_tapcell_masters,
)
from .place_and_route_def_continuity import strap_connected, via_links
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
from .place_and_route_power_audit import EVIDENCE_DEF, audit_power_delivery
from .place_and_route_power_request import _validate_power_net_names
from .place_and_route_request import _validate_library

#: How many unmatched placements each side of a non-corresponding pair names.
_EXAMPLE_LIMIT = 5

#: KLayout's own orientation names, indexed by its ``Trans`` rotation code
#: (0-3 plain, 4-7 mirrored) -- the spelling ``def_only[]``/``gds_only[]``
#: and a reader of either file's instances recognise.
_ORIENTATIONS = ("r0", "r90", "r180", "r270", "m0", "m45", "m90", "m135")

_Placement = tuple[str, str, int, int]

#: The DEF's regular-routing section (``SPECIALNETS`` does not match).
_REGULAR_NETS = re.compile(
    r"^[ \t]*NETS[ \t]+\d+[ \t]*;.*?^[ \t]*END[ \t]+NETS\b", re.M | re.S
)


def _is_component_cell(name: str) -> bool:
    """Whether a child cell is a placed component rather than routing: the
    DEF reader synthesizes ``VIA_*`` and ``*_DEF_FILL`` cells for vias and
    DEF fill, which the merge's own orphan-cell handling exempts the same
    way -- they are not part of the placement a committed GDS must agree on."""
    return not name.startswith("VIA_") and not name.endswith("_DEF_FILL")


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


def routed_def_power_block(
    request: dict[str, Any], def_path: str, cell_library: str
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
    when instances of it are in the DEF, so the native item-11 rule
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
    )
    special_nets = placed["special_nets"] or []
    with open(def_path, encoding="utf-8", errors="surrogateescape") as handle:
        records = _special_records(handle.read())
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
    Remove NETS because mapped regular routing survives routes_only.
    """
    import klayout.db as kdb

    from .pdk import resolve_klayout_layer_map
    from .place_and_route import read_lef_header
    from .place_and_route_gds_merge import read_routed_def

    with open(def_path, encoding="utf-8", errors="surrogateescape") as handle:
        text = _REGULAR_NETS.sub("", handle.read())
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
    compared (:func:`_compare_grid`): ``matches_def`` needs both.
    ``top_cell`` is the GDS cell compared, which ``klt signoff`` requires to
    be the one the cited ERC and LVS reports checked.
    """
    merged = _read_layout(merged_gds, "the merged")
    committed = _read_layout(committed_gds, "the --gds")
    committed_top = _top_cell(committed, committed_gds, hdl_toplevel)
    tolerance = max(merged.dbu, committed.dbu)
    def_instances = _placement_multiset(merged, merged.cell(hdl_toplevel), tolerance)
    gds_instances = _placement_multiset(committed, committed_top, tolerance)
    missing: set[str] = set()
    verified = []
    nets = {net["name"]: net for net in special_nets}
    for name, layout, cuts, stripes, rails in special:
        net = nets.get(name)
        if net is None:
            continue
        gaps, has_cut, connected = _compare_grid(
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
        missing.update(gaps)
        if gaps or not stripes or not net["vias"]:
            continue
        if not has_cut:
            missing.add(f"{name}: via cut")
        elif not connected:
            missing.add(f"{name}: strap continuity")
        else:
            verified.append(name)
    return {
        "path": committed_gds,
        "content_hash": content_hash_required(committed_gds),
        "top_cell": committed_top.name,
        "matches_def": bool(def_instances)
        and def_instances == gds_instances
        and not missing,
        "pdn_missing_layers": sorted(missing),
        "verified_grid_nets": verified,
        "def_instances": sum(def_instances.values()),
        "gds_instances": sum(gds_instances.values()),
        "def_only": _examples(def_instances - gds_instances),
        "gds_only": _examples(gds_instances - def_instances),
    }


def _via_geometry(special_top: Any, index: int) -> Any:
    import klayout.db as kdb

    pads = kdb.Region()
    for instance in special_top.each_inst():
        if instance.cell.name.startswith("VIA_"):
            master = kdb.Region(instance.cell.begin_shapes_rec(index))
            for transform in instance.cell_inst.each_cplx_trans():
                pads.insert(master.transformed(transform))
    return pads


def _compare_grid(
    special: Any,
    special_top: Any,
    merged: Any,
    merged_top: Any,
    committed: Any,
    committed_top: Any,
    cuts: set[str],
    stripes: dict[str, Any],
    rails: dict[str, Any],
) -> tuple[set[str], bool, bool]:
    """Check routing retained by the merge and require physical evidence
    of a run outside via pads, a cut on a technology CUT layer, and
    (``strap_connected``) the two joined on the committed stream.
    """
    import klayout.db as kdb

    dbus = (special.dbu, merged.dbu, committed.dbu)
    dbu = min(dbus)
    tolerance = max(1, round(max(dbus) / dbu))

    def scaled(region: Any, layout: Any) -> Any:
        return region.transformed(kdb.ICplxTrans(layout.dbu / dbu))

    def flat(layout: Any, top: Any, info: Any) -> Any:
        index = layout.find_layer(info.layer, info.datatype)
        if index is None:
            return kdb.Region()
        return scaled(kdb.Region(top.begin_shapes_rec(index)), layout)

    missing = set(stripes)
    has_cut = False
    required_grid: dict[str, Any] = {}
    present_grid: dict[str, Any] = {}
    strap_runs: dict[str, Any] = {}
    for index in special.layer_indexes():
        info = special.get_info(index)
        layer = info.name.split(".")[0]
        wires = kdb.Region(special_top.shapes(index))
        pads = _via_geometry(special_top, index)
        drawn = wires | pads
        if not drawn.area():
            continue
        required = scaled(drawn, special) & flat(merged, merged_top, info)
        present = flat(committed, committed_top, info)
        if required.is_empty() or not (required - present.sized(tolerance)).is_empty():
            missing.add(f"{info.layer}/{info.datatype}")
            continue
        required_grid[layer] = required_grid.get(layer, kdb.Region()) + required
        present_grid[layer] = present_grid.get(layer, kdb.Region()) + (
            required & present
        )
        if layer in cuts and (scaled(pads, special) & required & present).area():
            has_cut = True
        if layer in stripes:
            run = scaled((stripes[layer] & wires) - pads, special) & required & present
            if run.area():
                missing.discard(layer)
                strap_runs[layer] = strap_runs.get(layer, kdb.Region()) + run
    connected = strap_connected(
        required_grid,
        present_grid,
        via_links(special, special_top, cuts),
        cuts,
        strap_runs,
        {layer: scaled(region, special) for layer, region in rails.items()},
    )
    return missing, has_cut, connected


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


def _placement_multiset(layout: Any, top: Any, tolerance: float) -> Counter[_Placement]:
    placements: Counter[_Placement] = Counter()
    for instance in top.each_inst():
        name = instance.cell.name
        if not _is_component_cell(name):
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
