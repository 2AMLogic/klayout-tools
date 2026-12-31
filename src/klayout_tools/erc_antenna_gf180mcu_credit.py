"""gf180mcu connected-diode credit for ``klt erc`` metal antenna levels
(issue #12368).

Follows the metal rules of the pinned ``antenna.rb`` (``ANT.16_i_ANT.*`` thin
gate oxide, ``ANT.16_ii_ANT.*`` thick), with the layer derivations of its
``generic_layers.rb``::

    ratio = numerator / (gate_area + mf * darea)     mf = 2 thin, 15 thick
    darea = area(n_diode) + area(p_diode) + area(nwell)

The numerator stays ``klt erc``'s cumulative conductor area, not the deck's
per-layer perimeter x thickness, so a credited level is not a deck run.

**Fabrication stage.** The deck rebuilds connectivity for each metal rule from
the layers up to that metal only, so ``darea`` is measured on the ``klt erc``
graph cut off there (:class:`_StageGraphs`). Where the final net is still
several pieces at that stage, each oxide class is credited the smallest
``darea`` among the pieces holding gate oxide of that class.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from . import erc_antenna_gf180mcu as _gf180
from ._layout import ActiveIndex, region
from .erc_antenna import _antenna_remedy, _antenna_verdict
from .erc_antenna_gate import _twice_area_dbu2

# gf180mcu drawn layers (the pinned `generic_layers.rb` numbering).
_DNWELL = (12, 0)
_NWELL = (21, 0)
_COMP = (22, 0)
_POLY2 = (30, 0)
_PPLUS = (31, 0)
_NPLUS = (32, 0)
_DUALGATE = (55, 0)
_RES_MK = (110, 5)
_LVPWELL = (204, 0)

#: Drawn metal layer -> (fabrication stage, ``ANT.16_*_ANT.<n>`` number).
_METALS = {
    (34, 0): (1, 2),
    (36, 0): (2, 3),
    (42, 0): (3, 4),
    (46, 0): (4, 5),
    (81, 0): (5, 6),
    (53, 0): (6, 7),
}
#: Fabrication stage -> drawn cut layer under that stage's metal.
_CUTS = {1: (33, 0), 2: (35, 0), 3: (38, 0), 4: (40, 0), 5: (41, 0), 6: (82, 0)}
#: (``oxide_classes[].oxide``, rule-id infix, diode multiplier ``mf``).
_OXIDES = (("thin", "i", 2), ("thick", "ii", 15))

#: (probe point, gate area in DBU² per oxide class) of one gate-role polygon.
_GatePiece = tuple[Any, dict[str, float]]
#: (cut role, probe point, junction/well polygons) of one contact.
_Contact = tuple[str, Any, set[tuple[str, Any]]]


class PolygonIndex(ActiveIndex):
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


class _Junctions:
    """The geometry the deck credits, derived and indexed once per run."""

    def __init__(self, layout: Any, top: Any) -> None:
        def drawn(layer: tuple[int, int]) -> Any:
            return region(layout, top, layer)

        comp, poly, nwell = drawn(_COMP), drawn(_POLY2), drawn(_NWELL).merged()
        ncomp = comp & drawn(_NPLUS)
        n_diode = (ncomp - poly - nwell).merged()
        p_diode = (((comp & drawn(_PPLUS)) - poly) & nwell).merged()
        all_nwell = (drawn(_DNWELL) - drawn(_LVPWELL)) + nwell
        # A contact over poly reaches the gate, never the tap under it.
        ntap = ((ncomp & all_nwell) - drawn(_RES_MK) - poly).merged()
        #: Everything a contact can land on to earn credit.
        self.contactable = ActiveIndex((n_diode + p_diode + ntap).merged())
        self._diodes = (
            ("n_diode", PolygonIndex(n_diode)),
            ("p_diode", PolygonIndex(p_diode)),
        )
        self._taps = PolygonIndex(ntap)
        self._wells = PolygonIndex(nwell)

    def under(self, contact: Any) -> set[tuple[str, Any]]:
        """The ``(kind, polygon)`` credit that ``contact`` connects: whole
        diode junctions, and the whole well behind a contacted ntap."""
        found = {
            (kind, polygon)
            for kind, index in self._diodes
            for polygon in index.polygons_under(contact).each()
        }
        taps = self._taps.polygons_under(contact)
        found.update(("nwell", p) for p in self._wells.polygons_under(taps).each())
        return found


class _StageGraphs:
    """The ``klt erc`` graph cut off at a fabrication stage: the gate role and
    the spec's conductors on gf180mcu metal and cut layers up to that metal,
    holding what the ERC graph holds (device bodies cut out). Built on demand,
    once per stage; a stage that takes in every conductor is the ERC graph.
    A conductor on any other drawn layer is in no stage graph, which can only
    lower the credit."""

    def __init__(
        self,
        l2n: Any,
        top_name: str,
        dbu: float,
        stackup: list[dict[str, Any]],
        vias: list[dict[str, Any]],
    ) -> None:
        self._l2n, self._top_name, self._dbu = l2n, top_name, dbu
        self._conductors = len(stackup) + len(vias)
        self._roles = {stackup[0]["name"]: 0}
        self._roles.update(
            (entry["name"], _METALS[entry["layer"]][0])
            for entry in stackup[1:]
            if entry["layer"] in _METALS
        )
        #: (via role, lower role, upper role, stage) of each physical cut.
        self._links: list[tuple[str, str, str, int]] = []
        for via in vias:
            below, above = via["between"]
            stages = {self._roles.get(below), self._roles.get(above)}
            for stage, cut in _CUTS.items():
                if via["layer"] == cut and stages == {stage - 1, stage}:
                    self._links.append((via["name"], below, above, stage))
        self._built: dict[int, tuple[Any, dict[str, Any]]] = {}

    def _build(self, stage: int) -> tuple[Any, dict[str, Any]]:
        import klayout.db as kdb

        links = [link for link in self._links if link[3] <= stage]
        names = [name for name, at in self._roles.items() if at <= stage]
        names += [link[0] for link in links]
        l2n = self._l2n
        regions = {n: l2n.layer_by_index(l2n.layer_index(n)) for n in names}
        if len(names) == self._conductors:
            return l2n, regions
        graph = kdb.LayoutToNetlist(self._top_name, self._dbu)
        for name, held in regions.items():
            # A copy: a region still bound to the ERC graph's store keeps that
            # graph's layer identity, and `connect` then joins the wrong layers.
            shapes = regions[name] = kdb.Region()
            shapes.insert(held)
            graph.register(shapes, name)
            graph.connect(shapes)
        for name, below, above, _ in links:
            graph.connect(regions[below], regions[name])
            graph.connect(regions[name], regions[above])
        graph.extract_netlist()
        return graph, regions

    def cluster(self, stage: int, role: str, point: Any) -> int | None:
        """The stage net holding ``role``'s shape at ``point``."""
        if stage not in self._built:
            self._built[stage] = self._build(stage)
        graph, regions = self._built[stage]
        net = graph.probe_net(regions[role], point)
        return None if net is None else net.cluster_id


class _Credit:
    """What one run needs to measure any gate net's credit."""

    def __init__(
        self,
        layout: Any,
        top: Any,
        stackup: list[dict[str, Any]],
        vias: list[dict[str, Any]],
        active: Any,
        l2n: Any,
    ) -> None:
        self._l2n = l2n
        self._dbu2_um2 = layout.dbu * layout.dbu
        self._poly = stackup[0]["name"]
        self._pairs = _gf180.contact_pairs(stackup, vias)
        self._active = ActiveIndex(active)
        self._thick = ActiveIndex(region(layout, top, _DUALGATE).merged())
        self._junctions = _Junctions(layout, top)
        self._graphs = _StageGraphs(l2n, top.name, layout.dbu, stackup, vias)

    def gate_pieces(self, net: Any) -> list[_GatePiece]:
        """``net``'s gate oxide per gate-role polygon, split on ``Dualgate``."""
        import klayout.db as kdb

        poly = self._l2n.polygons_of_net(net, self._l2n.layer_index(self._poly))
        pieces = []
        for polygon in poly.merged().each():
            oxide = self._active.intersect(kdb.Region(polygon))
            if oxide.is_empty():
                continue
            thick = self._thick.intersect(oxide)
            areas = {
                "thin": _twice_area_dbu2(oxide - thick) / 2,
                "thick": _twice_area_dbu2(thick) / 2,
            }
            pieces.append((next(polygon.each_point_hull()), areas))
        return pieces

    def contacts(self, net: Any) -> Iterator[_Contact]:
        """Each of ``net``'s ``Metal1`` contacts that lands on creditable
        geometry, with what it connects."""
        import klayout.db as kdb

        for metal, cut in self._pairs:
            landed = self._shapes(net, cut) & self._shapes(net, metal)
            for piece in self._junctions.contactable.intersect(landed).each_merged():
                found = self._junctions.under(kdb.Region(piece))
                yield cut, next(piece.each_point_hull()), found

    def _shapes(self, net: Any, role: str) -> Any:
        return self._l2n.polygons_of_net(net, self._l2n.layer_index(role))

    def areas(
        self, stage: int, pieces: list[_GatePiece], contacts: list[_Contact]
    ) -> dict[str, tuple[float, float]]:
        """``{oxide: (gate area, credit area)}`` in µm² at ``stage``."""
        attached: dict[int, set[tuple[str, Any]]] = {}
        for cut, point, found in contacts:
            cluster = self._graphs.cluster(stage, cut, point)
            if cluster is not None:
                attached.setdefault(cluster, set()).update(found)
        # A set, so a junction with several contacts counts once.
        darea: dict[int | None, float] = {
            cluster: sum(p.area2() for _, p in found) / 2 * self._dbu2_um2
            for cluster, found in attached.items()
        }
        clusters = [
            (self._graphs.cluster(stage, self._poly, point), areas)
            for point, areas in pieces
        ]
        result = {}
        for oxide, _, _ in _OXIDES:
            holding = [(c, areas[oxide]) for c, areas in clusters if areas[oxide] > 0]
            if holding:
                result[oxide] = (
                    sum(area for _, area in holding) * self._dbu2_um2,
                    min(darea.get(c, 0.0) for c, _ in holding),
                )
        return result


def _unavailable_reason(
    poly: dict[str, Any], active: Any, pairs: list[tuple[str, str]]
) -> str | None:
    """Why no diode credit can be established, or ``None`` if it can."""
    if poly["layer"] != _POLY2:
        return "gate_layer_not_poly2"
    if poly["active_layer"] != _COMP or active is None:
        return "active_layer_not_comp"
    if not pairs:
        return "no_metal1_contact"
    return None


def _evidence(
    level: dict[str, Any], reason: str | None, classes: list[dict[str, Any]]
) -> dict[str, Any]:
    """One ``levels[].diode_credit`` object."""
    return {
        "status": "assessed" if reason is None else "unavailable",
        "unavailable_reason": reason,
        "numerator_area_um2": level["cumulative_area_um2"],
        "oxide_classes": classes,
    }


def _regrade(
    level: dict[str, Any], areas: dict[str, tuple[float, float]], number: int
) -> None:
    """Grade one built-in-limit level per oxide class on the credited ratio.

    ``antenna_ratio`` keeps its meaning (over the total gate area), so the
    limit is restated on it: ``antenna_ratio > antenna_ratio_max`` exactly
    when some class is over the table limit."""
    limit = level["antenna_ratio_max"]
    classes = []
    for oxide, infix, multiplier in _OXIDES:
        if oxide not in areas:
            continue
        gate_um2, credit_um2 = areas[oxide]
        effective = gate_um2 + multiplier * credit_um2
        ratio = round(level["cumulative_area_um2"] / effective, 6)
        classes.append(
            {
                "oxide": oxide,
                "gate_area_um2": round(gate_um2, 9),
                "credit_area_um2": round(credit_um2, 9),
                "diode_multiplier": multiplier,
                "effective_gate_area_um2": round(effective, 9),
                "ratio": ratio,
                "ratio_max": limit,
                "rule": f"ANT.16_{infix}_ANT.{number}",
                "verdict": "violate" if ratio > limit else "pass",
            }
        )
    total = sum(gate_um2 for gate_um2, _ in areas.values())
    smallest = min(entry["effective_gate_area_um2"] for entry in classes)
    restated = round(limit * smallest / total, 6)
    if restated != limit:
        rules = ", ".join(repr(entry["rule"]) for entry in classes)
        level["antenna_ratio_max"] = restated
        level["antenna_ratio_source"] = (
            f"{_gf180.ANTENNA_SOURCE_URL} rules {rules}, gf180mcu-pdk f6eeac7: "
            f"limit {limit:g} on the diode-credited ratio, restated on "
            "antenna_ratio (see diode_credit)"
        )
    violates = any(entry["verdict"] == "violate" for entry in classes)
    level["verdict"] = "violate" if violates else "pass"
    level["diode_credit"] = _evidence(level, None, classes)


def apply_diode_credit(
    graded: list[tuple[dict[str, Any], Any]],
    layout: Any,
    top: Any,
    stackup: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    active: Any,
    l2n: Any,
) -> None:
    """Credit connected diodes on every level graded from the built-in table,
    in place. A level graded from the spec's ``antenna_limits`` is untouched;
    one whose credit cannot be established keeps its uncredited verdict and
    says why."""
    reason = _unavailable_reason(
        stackup[0], active, _gf180.contact_pairs(stackup, vias)
    )
    credit = None
    if reason is None:
        credit = _Credit(layout, top, stackup, vias, active, l2n)
    layers = {entry["name"]: entry["layer"] for entry in stackup}

    for gate, net in graded:
        levels = gate["levels"]
        built_in = [
            level
            for level in levels
            if str(level["antenna_ratio_source"]).startswith(_gf180.ANTENNA_SOURCE_URL)
        ]
        if not built_in:
            continue
        if credit is not None:
            pieces, contacts = credit.gate_pieces(net), list(credit.contacts(net))
        for level in built_in:
            metal = _METALS.get(layers[level["layer"]])
            if credit is None or metal is None:
                why = reason or "level_layer_not_gf180_metal"
                level["diode_credit"] = _evidence(level, why, [])
                continue
            _regrade(level, credit.areas(metal[0], pieces, contacts), metal[1])
        # Remedies read neighbouring verdicts, so recompute all of them.
        for index, level in enumerate(levels):
            level["remedy"] = (
                _antenna_remedy(levels, index, net.name or None)
                if level["verdict"] == "violate"
                else None
            )
        gate["antenna_verdict"] = _antenna_verdict(levels)
