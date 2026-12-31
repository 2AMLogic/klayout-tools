"""Per-gate protection-diode evidence for ``klt erc`` antenna grading.

Runs after the gate loop has graded every ``levels[]`` entry:

- ``--pdk gf180mcu`` (issue #12368) -- ``levels[].diode_credit``, the deck's
  per-oxide, per-stage diode credit (:mod:`.erc_antenna_gf180mcu_credit`),
  and the ``has_contacted_diffusion`` diagnostic.
- ``--pdk ihp-sg13g2`` (issue #11761) -- ``gates[].antenna_diode`` on every
  graded gate, and the runset's with-diode metal limit (``Ant_e``) on a gate
  that meets the runset's connected-diffusion criterion.

The SG13G2 derivation follows IHP-Open-PDK v0.3.0
``ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/antenna.drc``. Its credit
candidate is *any* contacted non-gate diffusion, not only a marked diode::

    nactiv_con = Activ - GatPoly - (pSD + nSD.block)
    pactiv_con = (Activ - GatPoly) & pSD
    diode      = nactiv_con + pactiv_con
    has_diode  = (area of `diode` connected to the net) > 0.16 um^2

The marked antenna diodes are the subset of it under ``Recog.diode``::

    dantenna  = nactiv_con & Recog.diode - NWell
    dpantenna = pactiv_con & Recog.diode & NWell

"Connected" here means a whole diffusion polygon overlapped by a ``Cont``
that is also under ``Metal1`` on the gate's own net.

That evidence comes from the ``klt erc`` graph, which follows the spec and so
can hold less than the runset's net: ``devices[]``/``--deck`` cut device
bodies out of it, a via or metal the spec omits is not in it, and diffusion
does not conduct in it. The credit is therefore decided on a second graph,
:class:`_RunsetNets`, built from the SG13G2 drawn layers alone. The runset
also measures each metal level *before* connecting the levels above it, so a
level is credited only if, for every gate-bearing poly polygon on the net, the
drawn metal reachable from it in that graph stays within ``Ant_e`` over that
polygon's own gate area (an upper bound on the runset's ratio). Otherwise the
level keeps ``Ant_b``.
"""

from __future__ import annotations

from typing import Any

from . import erc_antenna_gf180mcu as _gf180
from ._layout import ActiveIndex, region
from .erc_antenna import _antenna_remedy, _antenna_verdict
from .erc_antenna_gf180mcu_credit import PolygonIndex, apply_diode_credit
from .erc_antenna_ihp import SG13G2_ANTENNA_SOURCE_URL

#: ``Ant_e``: maximum cumulative metal area / gate area *with* a diode.
SG13G2_ANT_E_MAX_RATIO = 20000.0

#: Connected diffusion area the runset's ``has_diode`` flag must strictly
#: exceed (``antenna.drc``: ``area(d) > 0.16``).
SG13G2_CREDIT_MIN_DIFFUSION_UM2 = 0.16

_SG13G2_ANT_E_SOURCE = (
    f"{SG13G2_ANTENNA_SOURCE_URL} rule 'Ant_e', IHP-Open-PDK v0.3.0, with-diode limit"
)

# SG13G2 drawn layers (IHP's own numbering).
_ACTIV = (1, 0)
_GATPOLY = (5, 0)
_CONT = (6, 0)
_NSD_BLOCK = (7, 21)
_METAL1 = (8, 0)
_PSD = (14, 0)
_NWELL = (31, 0)
_RECOG_DIODE = (99, 31)

#: The runset's stack, bottom up: each metal and the cut layer under it.
_STACK = (
    ("Metal1", _METAL1, _CONT),
    ("Metal2", (10, 0), (19, 0)),
    ("Metal3", (30, 0), (29, 0)),
    ("Metal4", (50, 0), (49, 0)),
    ("Metal5", (67, 0), (66, 0)),
    ("TopMetal1", (126, 0), (125, 0)),
    ("TopMetal2", (134, 0), (133, 0)),
)
_METAL_LAYERS = tuple(metal for _, metal, _ in _STACK)

#: One gate-bearing poly polygon: its gate area, and the drawn area of each
#: metal reachable from it (``None``: the runset graph gives it no credit).
_Reading = tuple[float, "dict[str, float] | None"]


def annotate_diode_evidence(
    pdk: str | None,
    graded: list[tuple[dict[str, Any], Any]],
    layout: Any,
    top: Any,
    stackup: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    active: Any,
    l2n: Any,
) -> None:
    """Apply ``pdk``'s diode handling to the graded ``(gate, net)`` rows,
    in place. Exempt and ``findings_only`` gates are not in ``graded``."""
    if pdk == "gf180mcu" and graded:
        uncredited = {id(g) for g, _ in graded if g["antenna_verdict"] == "violate"}
        apply_diode_credit(graded, layout, top, stackup, vias, active, l2n)
        # The diagnostic keeps every gate it had before the credit, and gains
        # any the per-oxide grading newly violates.
        violating = [
            pair
            for pair in graded
            if id(pair[0]) in uncredited or pair[0]["antenna_verdict"] == "violate"
        ]
        _gf180.annotate_contacted_diffusion(
            violating, layout, top, stackup, vias, active, l2n
        )
    elif pdk == "ihp-sg13g2" and graded:
        _annotate_sg13g2(graded, layout, top, stackup, vias, active, l2n)


def diode_note(gate: dict[str, Any]) -> str:
    """The text report's gate-line suffix for ``gates[].antenna_diode``."""
    diode = gate.get("antenna_diode")
    if diode is None:
        return ""
    if diode["status"] == "unavailable":
        return f" antenna_diode=unavailable ({diode['unavailable_reason']})"
    withheld = ",".join(diode["credit_withheld_levels"])
    return (
        f" connected_diffusion={diode['connected_diffusion_area_um2']} um^2 "
        f"(marked_diode={diode['connected_marked_diode_area_um2']} um^2) "
        f"diode_credit_eligible={'yes' if diode['credit_eligible'] else 'no'}"
        + (f" diode_credit_withheld={withheld}" if withheld else "")
    )


# Not named `credit_note`: CodeQL's sensitive-data name heuristic reads
# `credit_no...` as a "credit number" and flags the text report line this
# suffix is printed on (PR #12369, py/clear-text-logging-sensitive-data).
# It holds antenna-diode areas, not financial data.
def credit_suffix(level: dict[str, Any]) -> str:
    """The text report's level-line suffix for ``levels[].diode_credit``."""
    evidence = level.get("diode_credit")
    if evidence is None:
        return ""
    if evidence["status"] == "unavailable":
        return f" diode_credit=unavailable ({evidence['unavailable_reason']})"
    return "".join(
        f" {entry['oxide']}_ratio={entry['ratio']} "
        f"(credit_area={entry['credit_area_um2']} um^2 "
        f"x{entry['diode_multiplier']})"
        for entry in evidence["oxide_classes"]
    )


def _sg13g2_unavailable_reason(
    poly: dict[str, Any], pairs: list[tuple[str, str]]
) -> str | None:
    """Why diffusion connectivity cannot be assessed, or ``None`` if it can."""
    if poly["layer"] != _GATPOLY:
        return "gate_layer_not_gatpoly"
    if poly["active_layer"] != _ACTIV:
        return "active_layer_not_activ"
    if not pairs:
        return "no_metal1_contact"
    return None


def _evidence(
    reason: str | None, area_um2: float | None, marked_um2: float | None
) -> dict[str, Any]:
    """One ``gates[].antenna_diode`` object."""
    return {
        "status": "assessed" if reason is None else "unavailable",
        "unavailable_reason": reason,
        "connected_diffusion_area_um2": area_um2,
        "connected_marked_diode_area_um2": marked_um2,
        "credit_eligible": area_um2 is not None
        and area_um2 > SG13G2_CREDIT_MIN_DIFFUSION_UM2,
        "credit_withheld_levels": [],
    }


class _RunsetNets:
    """The runset's completed connectivity, from drawn layers alone: every
    cut and metal of :data:`_STACK`, conducting diffusion, and neither the
    spec's ``vias[]`` nor any device-body carve-out."""

    def __init__(self, layout: Any, top: Any, diffusion: Any) -> None:
        import klayout.db as kdb

        self._l2n = l2n = kdb.LayoutToNetlist(top.name, layout.dbu)
        self._dbu2_um2 = layout.dbu * layout.dbu
        self._measured: dict[int, dict[str, float] | None] = {}

        def conductor(shapes: Any, name: str) -> Any:
            l2n.register(shapes, name)
            l2n.connect(shapes)
            return shapes

        self._poly = conductor(region(layout, top, _GATPOLY), "GatPoly")
        diffusion = conductor(diffusion, "diffusion")
        self._diffusion_index = l2n.layer_index("diffusion")
        self._metal_indices: dict[str, int] = {}
        below = None
        for name, metal_layer, cut_layer in _STACK:
            cut = conductor(region(layout, top, cut_layer), f"cut_under_{name}")
            metal = conductor(region(layout, top, metal_layer), name)
            for landing in (self._poly, diffusion) if below is None else (below,):
                l2n.connect(landing, cut)
            l2n.connect(cut, metal)
            self._metal_indices[name] = l2n.layer_index(name)
            below = metal
        l2n.extract_netlist()

    def _area_um2(self, net: Any, layer_index: int) -> float:
        shapes = self._l2n.polygons_of_net(net, layer_index).merged()
        return shapes.area() * self._dbu2_um2

    def _measure(self, net: Any) -> dict[str, float] | None:
        """``net``'s drawn area per metal, or ``None`` without ``has_diode``."""
        if net.cluster_id not in self._measured:
            diode = self._area_um2(net, self._diffusion_index)
            self._measured[net.cluster_id] = (
                {n: self._area_um2(net, i) for n, i in self._metal_indices.items()}
                if round(diode, 9) > SG13G2_CREDIT_MIN_DIFFUSION_UM2
                else None
            )
        return self._measured[net.cluster_id]

    def readings(self, poly_region: Any, active_index: ActiveIndex) -> list[_Reading]:
        """A :data:`_Reading` per gate-bearing polygon of ``poly_region``,
        one ``klt erc`` net's merged gate-role shapes."""
        import klayout.db as kdb

        readings: list[_Reading] = []
        for polygon in poly_region.each():
            gate = active_index.intersect(kdb.Region(polygon)).area()
            if gate <= 0:
                continue
            net = self._l2n.probe_net(self._poly, next(polygon.each_point_hull()))
            metals = None if net is None else self._measure(net)
            readings.append((gate * self._dbu2_um2, metals))
        return readings


def _within_ant_e(
    level: tuple[int, int],
    graded: set[tuple[int, int]],
    readings: list[_Reading],
) -> bool:
    """Whether the runset's ratio on drawn layer ``level`` is provably within
    ``Ant_e``; never, for a layer that is not a :data:`_STACK` metal.

    Metal above ``level`` counts too unless the report grades it (``graded``),
    so an omitted or unchecked upper level cannot leave a clean report."""
    if level not in _METAL_LAYERS:
        return False
    top = _METAL_LAYERS.index(level)
    counted = [
        name
        for i, (name, metal, _) in enumerate(_STACK)
        if i <= top or metal not in graded
    ]
    return bool(readings) and all(
        metals is not None
        and round(sum(metals[n] for n in counted) / gate_um2, 6)
        <= SG13G2_ANT_E_MAX_RATIO
        for gate_um2, metals in readings
    )


def _annotate_sg13g2(
    graded: list[tuple[dict[str, Any], Any]],
    layout: Any,
    top: Any,
    stackup: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    active: Any,
    l2n: Any,
) -> None:
    import klayout.db as kdb

    poly = stackup[0]
    metals = [entry["name"] for entry in stackup if entry["layer"] == _METAL1]
    pairs = [
        (metal, via["name"])
        for metal in metals
        for via in vias
        if via["layer"] == _CONT and set(via["between"]) == {poly["name"], metal}
    ]
    reason = _sg13g2_unavailable_reason(poly, pairs)
    if reason is not None:
        for gate, _ in graded:
            gate["antenna_diode"] = _evidence(reason, None, None)
        return

    psd = region(layout, top, _PSD)
    nwell = region(layout, top, _NWELL)
    diffusion = (
        active - region(layout, top, _GATPOLY) - (region(layout, top, _NSD_BLOCK) - psd)
    ).merged()
    marked = ((diffusion - psd - nwell) + (diffusion & psd & nwell)) & region(
        layout, top, _RECOG_DIODE
    )
    diffusion_index = PolygonIndex(diffusion)
    marked_index = ActiveIndex(marked.merged())
    layer_pairs = [(l2n.layer_index(m), l2n.layer_index(c)) for m, c in pairs]
    poly_index = l2n.layer_index(poly["name"])
    active_index = ActiveIndex(active)
    dbu2_um2 = layout.dbu * layout.dbu
    layers = {entry["name"]: entry["layer"] for entry in stackup}
    runset: _RunsetNets | None = None

    for gate, net in graded:
        contacts = kdb.Region()
        for metal, cut in layer_pairs:
            contacts += l2n.polygons_of_net(net, metal) & l2n.polygons_of_net(net, cut)
        contacts.merge()
        connected = diffusion_index.polygons_under(contacts)
        gate["antenna_diode"] = _evidence(
            None,
            round(connected.area() * dbu2_um2, 9),
            round(marked_index.intersect(connected).area() * dbu2_um2, 9),
        )
        if gate["antenna_diode"]["credit_eligible"]:
            runset = runset or _RunsetNets(layout, top, diffusion)
            readings = runset.readings(
                l2n.polygons_of_net(net, poly_index).merged(), active_index
            )
            _apply_sg13g2_credit(gate, net.name or None, layers, readings)


def _apply_sg13g2_credit(
    gate: dict[str, Any],
    net: str | None,
    layers: dict[str, tuple[int, int]],
    readings: list[_Reading],
) -> None:
    """Regrade one eligible gate's built-in-limit levels against ``Ant_e``.

    A level graded from the spec's ``antenna_limits`` keeps that limit. So
    does a level within ``Ant_e`` on the ``klt erc`` net but not provably so
    in the runset's (:func:`_within_ant_e`): it keeps ``Ant_b`` and is listed
    as withheld. ``layers`` maps a ``stackup`` role to its drawn layer, which
    identifies the runset metal: a role name may be spelled any way."""
    levels = gate["levels"]
    withheld = gate["antenna_diode"]["credit_withheld_levels"]
    graded = {layers[e["layer"]] for e in levels if e["antenna_ratio_max"] is not None}
    for level in levels:
        source = level["antenna_ratio_source"]
        if source is None or not source.startswith(SG13G2_ANTENNA_SOURCE_URL):
            continue
        over = level["antenna_ratio"] > SG13G2_ANT_E_MAX_RATIO
        if not over and not _within_ant_e(layers[level["layer"]], graded, readings):
            withheld.append(level["layer"])
            continue
        level["antenna_ratio_max"] = SG13G2_ANT_E_MAX_RATIO
        level["antenna_ratio_source"] = _SG13G2_ANT_E_SOURCE
        level["verdict"] = "violate" if over else "pass"
    # Remedies read neighbouring verdicts, so recompute all of them.
    for index, level in enumerate(levels):
        level["remedy"] = (
            _diode_aware_remedy(levels, index, net, withheld)
            if level["verdict"] == "violate"
            else None
        )
    gate["antenna_verdict"] = _antenna_verdict(levels)


def _diode_aware_remedy(
    levels: list[dict[str, Any]], index: int, net: str | None, withheld: list[str]
) -> dict[str, Any]:
    """:func:`_antenna_remedy`, adjusted for a credited or withheld level.

    Neither is told to insert a diode, since one is already connected, nor to
    jump to the level below, whose area the failing sum already includes."""
    remedy = _antenna_remedy(levels, index, net)
    level = levels[index]
    credited = level["antenna_ratio_source"] == _SG13G2_ANT_E_SOURCE
    if not credited and level["layer"] not in withheld:
        return remedy
    lower = levels[index - 1]["layer"]
    if remedy["type"] == "layer_jumping" and remedy["target_layer"] != lower:
        return remedy
    net_desc = f"net {net!r}" if net is not None else "this unlabelled net"
    why = (
        "connected diffusion is already credited, so another diode does not "
        "raise the limit"
        if credited
        else "connected diffusion qualifies, but the ratio the runset measures at "
        "this level cannot be established, so the no-diode limit is kept and "
        "another diode does not change it (confirm with the IHP antenna runset)"
    )
    return {
        **remedy,
        "type": "area_reduction",
        "target_layer": None,
        "justification": (
            f"{net_desc} exceeds the antenna-ratio limit at {level['layer']!r} "
            f"(ratio {level['antenna_ratio']:.3g} > "
            f"{level['antenna_ratio_max']:.6g}); {why} -- reduce the metal area "
            "connected to this gate"
        ),
    }
