"""Per-gate protection-diode evidence for ``klt erc`` antenna grading.

Runs after the gate loop has graded every ``levels[]`` entry:

- ``--pdk gf180mcu`` -- diagnostics only, see
  :func:`~klayout_tools.erc_antenna_gf180mcu.annotate_contacted_diffusion`.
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
that is also under ``Metal1`` on the gate's own net. Unlike the runset,
diffusion does not itself conduct in ``klt erc``'s graph, so two metal nets
that meet only in diffusion stay two nets -- and the other net's metal is
missing from this net's area. A gate whose connected diffusion carries a
``Cont`` its net does not reach is therefore not credited.

The runset also measures each metal level *before* connecting the levels above
it, while ``levels[]`` sums and divides over the completed net. Gates joined
only higher up therefore dilute a lower level's ratio. A built-in level is
credited only if its ratio stays within ``Ant_e`` even over the gate area of
the net's smallest gate-bearing poly polygon (connected at every level, so a
lower bound on the runset's denominator); otherwise it keeps ``Ant_b``.
"""

from __future__ import annotations

from typing import Any

from . import erc_antenna_gf180mcu as _gf180
from ._layout import ActiveIndex, region
from .erc_antenna import _SG13G2_ANTENNA_SOURCE_URL, _antenna_remedy, _antenna_verdict

#: ``Ant_e``: maximum cumulative metal area / gate area *with* a diode.
SG13G2_ANT_E_MAX_RATIO = 20000.0

#: Connected diffusion area the runset's ``has_diode`` flag must strictly
#: exceed (``antenna.drc``: ``area(d) > 0.16``).
SG13G2_CREDIT_MIN_DIFFUSION_UM2 = 0.16

_SG13G2_ANT_E_SOURCE = (
    f"{_SG13G2_ANTENNA_SOURCE_URL} rule 'Ant_e', IHP-Open-PDK v0.3.0, with-diode limit"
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
    if pdk == "gf180mcu":
        violating = [p for p in graded if p[0]["antenna_verdict"] == "violate"]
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


class _PolygonIndex(ActiveIndex):
    """:class:`ActiveIndex` that can also return whole indexed polygons."""

    def polygons_under(self, probe: Any) -> Any:
        """The indexed polygons ``probe`` overlaps with positive area."""
        overlap = self.intersect(probe)
        if overlap.is_empty():
            return overlap
        local = self._kdb.Region(
            self._cell.begin_shapes_rec_touching(self._layer, overlap.bbox())
        )
        return local.interacting(overlap)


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


def _smallest_gate_area_um2(
    poly_region: Any, active_index: ActiveIndex, dbu2_um2: float
) -> float:
    """The gate area of the smallest gate-bearing polygon in ``poly_region``,
    one net's merged gate-role shapes."""
    import klayout.db as kdb

    areas = (
        active_index.intersect(kdb.Region(polygon)).area()
        for polygon in poly_region.each()
    )
    return min(area for area in areas if area > 0) * dbu2_um2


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
    diffusion_index = _PolygonIndex(diffusion)
    cut_index = _PolygonIndex(region(layout, top, _CONT))
    marked_index = ActiveIndex(marked.merged())
    layer_pairs = [(l2n.layer_index(m), l2n.layer_index(c)) for m, c in pairs]
    poly_index = l2n.layer_index(poly["name"])
    active_index = ActiveIndex(active)
    dbu2_um2 = layout.dbu * layout.dbu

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
            foreign = cut_index.polygons_under(connected).not_interacting(contacts)
            smallest_um2 = (
                _smallest_gate_area_um2(
                    l2n.polygons_of_net(net, poly_index).merged(),
                    active_index,
                    dbu2_um2,
                )
                if foreign.is_empty()
                else None
            )
            _apply_sg13g2_credit(gate, net.name or None, smallest_um2)


def _apply_sg13g2_credit(
    gate: dict[str, Any], net: str | None, smallest_gate_um2: float | None
) -> None:
    """Regrade one eligible gate's built-in-limit levels against ``Ant_e``.

    A level graded from the spec's ``antenna_limits`` keeps that limit. So
    does a level within ``Ant_e`` on the completed net but not over
    ``smallest_gate_um2``: it keeps ``Ant_b`` and is listed as withheld.
    ``None`` means the net's metal area is itself incomplete (another net
    shares its diffusion), so every level within ``Ant_e`` is withheld."""
    levels = gate["levels"]
    withheld = gate["antenna_diode"]["credit_withheld_levels"]
    for level in levels:
        source = level["antenna_ratio_source"]
        if source is None or not source.startswith(_SG13G2_ANTENNA_SOURCE_URL):
            continue
        over = level["antenna_ratio"] > SG13G2_ANT_E_MAX_RATIO
        bounded = smallest_gate_um2 is not None and (
            round(level["cumulative_area_um2"] / smallest_gate_um2, 6)
            <= SG13G2_ANT_E_MAX_RATIO
        )
        if not over and not bounded:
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
