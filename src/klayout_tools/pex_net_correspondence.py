"""Geometric correspondence between runset and curated PEX nets (issue #6606).

Both engines allocate anonymous net numbers independently. The merged writer
uses this join to attach curated parasitics to the runset device nodes.
See docs/design/runset-pex-net-correspondence.md for the measured decision.

Every metal polygon of the selected runset circuit contributes a strictly
interior probe to the curated extractor; a net with no metal contributes
its poly instead. The layer's role comes from
:mod:`klayout_tools.pex_layer_roles`: the source GDS layer/datatype or, for
an anonymous layer, an unambiguous comparison with complete stream polygons.
Confirmed hits on multiple curated clusters
show a split. Hits by multiple runset nets on one cluster show a merge.
Only a match with complete coverage receives parasitics. An SG13G2 substrate
tap can identify the rail to carry a cluster shared with its body endpoint.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from functools import partial
from typing import Any

from .pex_errors import PexError
from .pex_layer_roles import layer_roles, union_of_net_regions
from .pex_probe_regions import join_probe_regions


def _is_anonymous(name: str) -> bool:
    """Whether a net name is KLayout's own ``$N`` placeholder -- either
    spelling: bare in memory, backslash-escaped in the written netlist."""
    return re.fullmatch(r"\$[0-9]+", name.removeprefix("\\")) is not None


# --------------------------------------------------------------------------- #
# Geometry: strictly-interior point sampling and the probes
# --------------------------------------------------------------------------- #


def _interior_point(poly: Any) -> Any | None:
    """A point strictly inside ``poly``, or ``None``.

    The bbox centre when it is strictly interior; otherwise an inward
    bisector step from the first hull vertex whose step lands inside (a
    convex vertex's bisector is locally interior for a simple polygon).
    Strictly interior is what the join's soundness rests on: a point on a
    polygon's boundary can lie exactly on a *different* net's shape.
    """
    import klayout.db as kdb

    box = poly.bbox()
    centre = kdb.Point((box.left + box.right) // 2, (box.bottom + box.top) // 2)

    def strictly_inside(point: Any) -> bool:
        # Polygon.inside includes edges. each_edge visits the hull and holes.
        return poly.inside(point) and not any(
            e.contains(point) for e in poly.each_edge()
        )

    if strictly_inside(centre):
        return centre
    hull = list(poly.each_point_hull())
    for index, vertex in enumerate(hull):
        prev_p, next_p = hull[index - 1], hull[(index + 1) % len(hull)]
        sum_x = (prev_p.x - vertex.x) + (next_p.x - vertex.x)
        sum_y = (prev_p.y - vertex.y) + (next_p.y - vertex.y)
        if sum_x == 0 and sum_y == 0:
            continue
        reach = max(
            1,
            min(
                abs(prev_p.x - vertex.x) + abs(prev_p.y - vertex.y),
                abs(next_p.x - vertex.x) + abs(next_p.y - vertex.y),
            )
            // 4,
        )
        norm = max(1, abs(sum_x) + abs(sum_y))
        step = kdb.Point(
            vertex.x + sum_x * reach // norm, vertex.y + sum_y * reach // norm
        )
        if strictly_inside(step):
            return step
    return None


def _layer_probes(
    region: Any,
    cluster: int,
    layer: int,
    roles: Sequence[str],
    *,
    certain: bool,
    dbu_um: float,
    coincident: Sequence[str] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    probes = []
    missing_point = False
    prefix = "kltcorr" if certain else "kltmaybe"
    for index, polygon in enumerate(region.each()):
        point = _interior_point(polygon)
        if point is None:
            missing_point = True
            continue
        for role in roles:
            probes.append(
                {
                    "name": f"{prefix}|{role}|{cluster}|{layer}-{index}",
                    "layer": role,
                    "x": point.x * dbu_um,
                    "y": point.y * dbu_um,
                }
            )
    details = {
        "runset_cluster_id": cluster,
        "layer_index": layer,
        "candidate_roles": list(roles),
    }
    incomplete = []
    if not certain:
        reason = "ambiguous_layer" if len(roles) > 1 else "unidentified_layer"
        fits = {"coincident_layers": list(coincident)} if coincident else {}
        incomplete.append({**details, "reason": reason, **fits})
    if missing_point:
        incomplete.append({**details, "reason": "no_interior_probe"})
    return probes, incomplete


def _stream_region(layout: Any, cell: Any, pair: tuple[int, int] | None) -> Any:
    """The source shapes on ``pair`` under ``cell``; empty when it has none."""
    import klayout.db as kdb

    index = None if pair is None else layout.find_layer(*pair)
    if index is None:
        return kdb.Region()
    return kdb.Region(cell.begin_shapes_rec(index))


def _contact_landings(
    lvs: Any,
    layout: Any,
    cell: Any,
    contact: tuple[int, int] | None,
    metals: Sequence[tuple[int, int]],
) -> dict[int, Any]:
    """The curated deck connects its contact layer directly to metal0.
    Intersect a proven runset contact with that landing metal to detect a
    runset missing the contact-to-metal connection. An unrelated overlying
    metal cannot witness this connection."""
    import klayout.db as kdb

    if not metals or contact is None:
        return {}
    first_metal = layout.find_layer(*metals[0])
    if first_metal is None:
        return {}
    landings = {}
    for index in lvs.layer_indexes():
        info = lvs.layer_info(index)
        if (info.layer, info.datatype) == contact:
            landings[index] = kdb.Region(cell.begin_shapes_rec(first_metal))
    return landings


def _islands_anchor_frame(source: Any, covered: Any) -> bool:
    """Whether these complete source islands fix the scale and translation."""
    if covered.count() == source.count():
        return True  # the whole nonempty mask
    # A shrunken subset cannot span the full bounds. At unit scale, spanning
    # both axes also rules out translation.
    if covered.bbox() != source.bbox():
        return False
    # An enlarged subset cannot contain an island as small as the smallest
    # source island. Compare twice the area to keep half-DBU² triangles exact.
    smallest = min(p.area2() for p in source.each())
    return any(p.area2() == smallest for p in covered.each())


def _coordinates_agree(
    lvs: Any,
    circuit: Any,
    cell: Any,
    gds_by_role: Mapping[str, tuple[int, int]],
    roles: Mapping[int, str],
    landings: Mapping[int, Any],
    clipped: Mapping[int, Any],
) -> bool:
    """Check the frame and the actual islands before interpreting integer points.
    ``clipped`` replaces the drawn source mask of the layers it names."""
    layout = cell.layout()
    # The text LVS database rounds its DBU to 12 significant digits.
    if not math.isclose(lvs.internal_layout().dbu, layout.dbu, rel_tol=1e-11):
        return False
    # A runset DBU override can rescale coordinates even when the saved DBU
    # agrees. Conversely a derived device shape can extend the circuit bbox.
    boundary = circuit.boundary.bbox().to_itype(layout.dbu)
    layers = roles.keys() | landings.keys()
    if not layers:
        return (boundary & cell.bbox()) == boundary
    anchored = boundary == cell.bbox()
    nets = list(circuit.each_net())
    for layer in layers:
        info = lvs.layer_info(layer)
        pair = (
            (info.layer, info.datatype)
            if info.layer >= 0
            else gds_by_role[roles[layer]]
        )
        region = union_of_net_regions(lvs, nets, layer)
        if region.is_empty():
            continue
        source = (
            clipped[layer]
            if layer in clipped
            else _stream_region(layout, cell, pair).merged()
        )
        covered = source.overlapping(region)
        if covered.is_empty() or not (covered ^ region).is_empty():
            return False
        anchored = anchored or _islands_anchor_frame(source, covered)
    return anchored


def build_probes(
    lvsdb_path: str,
    top_cell: Any,
    *,
    metals: Sequence[tuple[int, int]],
    contact: tuple[int, int] | None = None,
    poly: tuple[int, int] | None = None,
    diffusion: tuple[int, int] | None = None,
    ignored: Collection[tuple[int, int]] = (),
    inductors: Sequence[Any] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Probe every identified metal polygon and record gaps in net coverage.

    ``ignored`` names source layer/datatypes declared as unread by the runset,
    which anonymous layers are not compared with. ``inductors`` are the deck's
    :class:`~klayout_tools.decks.InductorDevice` entries.

    Probes of candidate roles on an unidentified layer can rule out another
    net's exclusive match. They never establish a match or disagreement.

    A net with nothing in the metal stack (a bare poly gate line) is probed
    on its identified ``poly`` instead, outside the source's ``diffusion``
    (issue #11841).
    """
    import klayout.db as kdb

    layout = top_cell.layout()
    top = top_cell.name
    lvs = kdb.LayoutVsSchematic()
    lvs.read(lvsdb_path)
    circuit = lvs.netlist().circuit_by_name(top)
    if circuit is None:
        raise PexError(
            "net correspondence: the runset database carries no circuit named "
            f"'{top}', so its nets cannot be joined with the curated deck's"
        )
    roles, uncertain, coincident, clipped = layer_roles(
        lvs, circuit, layout, top_cell, metals, ignored, poly, inductors
    )
    # Poly is a fallback with its own rules, so keep it out of the metal stack.
    poly_layers = {layer: "poly" for layer, role in roles.items() if role == "poly"}
    stack = {layer: role for layer, role in roles.items() if role != "poly"}
    landings = _contact_landings(lvs, layout, top_cell, contact, metals)
    gds_by_role = {f"metal{i}": pair for i, pair in enumerate(metals)}
    gds_by_role |= {"poly": poly} if poly is not None else {}
    agrees = partial(_coordinates_agree, lvs, circuit, top_cell, gds_by_role)
    if not agrees(stack, landings, clipped):
        return [], [
            {"runset_cluster_id": net.cluster_id, "reason": "coordinate_mismatch"}
            for net in circuit.each_net()
        ]
    if poly_layers and not agrees(roles, landings, clipped):
        poly_layers = {}  # disagreeing poly withholds poly alone
    probe_roles = {**stack, **poly_layers, **dict.fromkeys(landings, "metal0")}
    probes = []
    incomplete = []
    channel = _stream_region(layout, top_cell, diffusion)
    for net in circuit.each_net():
        regions = join_probe_regions(
            lvs, net, stack, uncertain, landings, poly_layers, channel
        )
        for layer, region in regions.items():
            candidates = (
                [probe_roles[layer]] if layer in probe_roles else uncertain[layer]
            )
            points, gaps = _layer_probes(
                region,
                net.cluster_id,
                layer,
                candidates,
                certain=layer in probe_roles,
                dbu_um=layout.dbu,
                coincident=coincident.get(layer, ()),
            )
            probes.extend(points)
            incomplete.extend(gaps)
    return probes, incomplete


# --------------------------------------------------------------------------- #
# The join over probe results
# --------------------------------------------------------------------------- #


def _probe_hits(
    probe_results: Sequence[Mapping[str, Any]],
) -> tuple[dict[int, set[tuple[str, int]]], set[tuple[str, int]], set[int]]:
    """Return confirmed hits, possible cluster hits and nets with a probe miss."""
    hits: dict[int, set[tuple[str, int]]] = defaultdict(set)
    possible: set[tuple[str, int]] = set()
    missed: set[int] = set()
    for result in probe_results:
        parts = str(result.get("name") or "").split("|")
        if len(parts) != 4 or parts[0] not in {"kltcorr", "kltmaybe"}:
            continue
        if not parts[2].isdecimal():
            continue
        cluster = int(parts[2])
        if result.get("found"):
            hit = (str(result["net"]), int(result["cluster_id"]))
            if parts[0] == "kltcorr":
                hits[cluster].add(hit)
            else:
                possible.add(hit)
        elif parts[0] == "kltcorr":
            missed.add(cluster)
    return hits, possible, missed


def substrate_taps(
    deck: str | None, report: Mapping[str, Any]
) -> dict[tuple[str, str], list[str]]:
    """SG13G2 ptap1 instances by (TIE rail, WELL body) in the selected circuit."""
    kinds = report.get("device_class_kinds", {})
    if deck != "sg13g2" or kinds.get("ptap1") != "resistor":
        return {}
    taps: dict[tuple[str, str], list[str]] = defaultdict(list)
    for device in report["devices"]:
        nets = device["nets"]
        if device["class"] != "ptap1" or nets.keys() != {"tie", "well"}:
            continue
        if nets["tie"] is not None and nets["well"] is not None:
            taps[nets["tie"], nets["well"]].append(device["name"])
    return taps


def _attachment(
    fragments: Sequence[int],
    names: Mapping[int, str],
    taps: Mapping[tuple[str, str], Sequence[str]],
) -> dict[str, Any] | None:
    """Choose one runset node for a completely probed curated cluster."""
    if len(fragments) == 1:
        (node,) = fragments
        return {"runset": names[node], "runset_cluster_id": node}
    if len(fragments) != 2:
        return None
    rail, body = fragments
    forward = taps.get((names[rail], names[body]))
    reverse = taps.get((names[body], names[rail]))
    if bool(forward) == bool(reverse):  # no bridge, or conflicting TIE terminals
        return None
    if reverse:
        rail, body = body, rail
    return {
        "runset": names[rail],
        "runset_cluster_id": rail,
        "retained_tap": {
            "class": "ptap1",
            "instances": forward or reverse,
            "body": names[body],
            "body_cluster_id": body,
        },
    }


def correspondence(
    runset_nets: Sequence[Mapping[str, Any]],
    probe_results: Sequence[Mapping[str, Any]],
    curated_parasitic_nets: Sequence[Mapping[str, Any]],
    incomplete_geometry: Sequence[Mapping[str, Any]] = (),
    *,
    substrate_taps: Mapping[tuple[str, str], Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Classify the two extractions by cluster ID on each side.

    Runset report rows provide display names. Curated probe results identify
    hits, and the parasitic rows enumerate even clusters with no probe hit.
    """
    hits, possible, missed = _probe_hits(probe_results)
    names = {entry["net_id"]: entry["name"] for entry in runset_nets}
    gaps = [
        {**gap, "runset_net": names[gap["runset_cluster_id"]]}
        for gap in incomplete_geometry
    ]
    gaps.extend(
        {"runset_cluster_id": i, "runset_net": names[i], "reason": "unresolved_probe"}
        for i in sorted(missed)
    )
    incomplete = {entry["runset_cluster_id"] for entry in gaps}
    # A fragment with no probe can belong to any curated cluster, including
    # one reached from another metal through vias. No peer can prove exclusivity.
    unbounded = any(gap["reason"] == "no_interior_probe" for gap in gaps)
    # Only a measured rail network can move to TIE. An unmeasured substrate
    # reference can be the return for other capacitors and must stay distinct.
    measured = {entry["net_id"] for entry in curated_parasitic_nets}
    taps = substrate_taps or {}
    matched: list[dict[str, Any]] = []
    disagreements: list[dict[str, Any]] = []
    reverse: dict[tuple[str, int], list[int]] = defaultdict(list)
    for runset_net in names:
        net_hits = sorted(hits.get(runset_net, ()))
        for hit in net_hits:
            reverse[hit].append(runset_net)
        if len(net_hits) > 1:
            disagreements.append(
                {
                    "kind": "split",
                    "runset_net": names[runset_net],
                    "curated_nets": [name for name, _ in net_hits],
                    "curated_cluster_ids": [cluster for _, cluster in net_hits],
                }
            )
    for (name, cluster), fragments in sorted(reverse.items()):
        if (
            not unbounded
            and (name, cluster) not in possible
            and all(len(hits[i]) == 1 and i not in incomplete for i in fragments)
        ):
            eligible_taps = taps if cluster in measured else {}
            attachment = _attachment(fragments, names, eligible_taps)
            if attachment is not None:
                matched.append({**attachment, "curated": name, "cluster_id": cluster})
                continue
        if len(fragments) > 1:
            disagreements.append(
                {
                    "kind": "merge",
                    "curated_net": name,
                    "cluster_id": cluster,
                    "runset_nets": sorted(names[i] for i in fragments),
                }
            )
    unmatched_runset = names.keys() - {m["runset_cluster_id"] for m in matched}
    matched_clusters = {entry["cluster_id"] for entry in matched}
    unmatched = sorted(
        (entry["net"], entry["net_id"])
        for entry in curated_parasitic_nets
        if entry["net_id"] not in matched_clusters
    )
    return {
        "matched": sorted(matched, key=lambda entry: entry["runset"]),
        "unmatched_runset_nets": sorted(names[i] for i in unmatched_runset),
        "unmatched_curated_nets": [name for name, _ in unmatched],
        "unmatched_curated_clusters": [
            {"curated": name, "cluster_id": cluster} for name, cluster in unmatched
        ],
        "disagreements": sorted(
            disagreements,
            key=lambda entry: (
                entry["kind"],
                str(entry.get("runset_net") or entry.get("curated_net")),
            ),
        ),
        "incomplete_geometry": gaps,
        "probe_count": len(probe_results),
    }


def preferred_renames(
    matched: Sequence[Mapping[str, Any]], all_runset_nets: Sequence[str]
) -> dict[str, str]:
    """``{runset name: merged name}``: a named runset net keeps its own name
    (device-side truth); an anonymous one adopts its curated counterpart's
    label when that has one -- unless that label collides with any other
    net's kept name (a runset net already called that, or a second anonymous
    net adopting the same label), in which case the anonymous spelling
    stands. Mirrors the curated writer's own duplicate-label discipline
    (its ``_dup<n>`` suffixing) with the runset's own fallback: no rename."""
    kept = {net.casefold() for net in all_runset_nets if not _is_anonymous(net)}
    renames: dict[str, str] = {}
    adopted: set[str] = set()
    for entry in sorted(matched, key=lambda item: item["runset"]):
        runset_net, curated_net = entry["runset"], entry["curated"]
        if not _is_anonymous(runset_net) or _is_anonymous(curated_net):
            continue
        # A curated display label can contain spaces or SPICE syntax. Only
        # adopt labels that form one unambiguous node token in a written card.
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_$|]*", curated_net):
            continue
        if curated_net.casefold() in kept or curated_net.casefold() in adopted:
            continue
        renames[runset_net] = curated_net
        adopted.add(curated_net.casefold())
    return renames
