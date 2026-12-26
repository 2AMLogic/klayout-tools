"""Electrical connectivity behind ``klt lef-abstract --antenna`` (issue
#11330): the net a ``PORT`` is on at each fabrication stage, and its areas.

The graph holds the PDK extraction deck's own electrical layers
(:mod:`klayout_tools.decks`), never every GDS datatype the LEF map names --
obstruction, pin-purpose and label shapes are not wires, and a metal the map
omits still conducts. The map only *names* the deck's layers.

- **poly** and **diffusion** are conductors. Diffusion is the deck's active
  layer minus every poly shape, plus its drawn taps. N-well pickups connect
  through their common well.
- recognised device terminals stay apart by extraction's own rules
  (:func:`~klayout_tools.extract_passive_regions.device_cut_conductors`):
  resistor bodies and enclosure bands, and capacitor top-plate vias. Each
  top plate conducts between its own landings at the landing metal's stage.
- the deck's **contact** joins poly, diffusion and the lowest metal; each
  deck **via** joins its two metals.

Stage ``i`` is the stack as fabricated up to deck metal ``i``: a connection
made only by a higher metal does not exist yet.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from ._layout import ActiveIndex, region
from .decks.extraction import ExtractionDeck
from .extract_passive_regions import capacitor_plate_regions, device_cut_conductors


class StageAreas(NamedTuple):
    """One stage's areas: gate and diffusion in um^2, and ``{metal index:
    Region}`` for the metals that exist at that stage."""

    gate_um2: float
    diff_um2: float
    metal: dict[int, Any]


class AntennaStack:
    """The deck's conductors over the top cell and one
    ``LayoutToNetlist`` graph per fabrication stage, built on first use.
    ``metal_names``/``cut_names`` are the LEF names of the deck's metals and
    vias, ``None`` where the layer map names none."""

    def __init__(
        self,
        layout: Any,
        top_cell: Any,
        deck: ExtractionDeck,
        gds_to_lef: dict[tuple[int, int], str],
        routing_layers: dict[str, dict[str, Any]],
        cut_layers: set[str],
        error: type[Exception],
    ) -> None:
        self._layout = layout
        self._top_name = top_cell.name
        self._error = error
        self.metal_layers = deck.metals
        self.metal_names = [
            name if name in routing_layers else None
            for name in (gds_to_lef.get(pair) for pair in deck.metals)
        ]
        self.cut_names = [
            name if name in cut_layers else None
            for name in (gds_to_lef.get(pair) for pair in deck.vias)
        ]

        active = region(layout, top_cell, deck.active)
        drawn_poly = region(layout, top_cell, deck.poly)
        poly, wire_active, metals, vias = device_cut_conductors(
            layout,
            top_cell,
            deck,
            drawn_poly,
            active,
            [region(layout, top_cell, pair) for pair in deck.metals],
            [region(layout, top_cell, pair) for pair in deck.vias],
        )
        drawn_tap = region(layout, top_cell, deck.tap)
        diffusion = (wire_active + drawn_tap) - drawn_poly
        self._nwell = region(layout, top_cell, deck.nwell).merged()
        nplus = region(layout, top_cell, deck.tap_nplus)
        self._well_pickup = (
            (drawn_tap + (wire_active & nplus)) & self._nwell
        ) - drawn_poly
        self._mim_landings = _mim_landings(layout, top_cell, deck)
        self._poly = poly.merged()
        self._diffusion = diffusion.merged()
        self._metals = [metal.merged() for metal in metals]
        self._vias = vias
        self._contact = region(layout, top_cell, deck.contact)
        self._active = ActiveIndex(active)
        self._dbu2_um2 = layout.dbu * layout.dbu
        self._graphs: dict[int, tuple[Any, dict[str, Any], dict[str, int]]] = {}

    def _graph(self, stage: int) -> tuple[Any, dict[str, Any], dict[str, int]]:
        """``(l2n, conductors, layer index)`` of the stack up to metal
        ``stage``; a stage that draws no metal shares the one below."""
        import klayout.db as kdb

        while stage > 0 and self._metals[stage].is_empty():
            stage -= 1
        if stage in self._graphs:
            return self._graphs[stage]
        # `register` rebinds a Region to its graph, so each graph gets copies.
        conductors = {"poly": self._poly.dup(), "diffusion": self._diffusion.dup()}
        for level in range(stage + 1):
            conductors[f"metal{level}"] = self._metals[level].dup()
        l2n = kdb.LayoutToNetlist(self._top_name, self._layout.dbu)
        index = {
            name: l2n.register(shapes, name) for name, shapes in conductors.items()
        }
        for shapes in conductors.values():
            l2n.connect(shapes)
        contact = self._contact.dup()
        l2n.register(contact, "contact")
        for name in ("poly", "diffusion", "metal0"):
            l2n.connect(conductors[name], contact)
        if not self._well_pickup.is_empty():
            nwell = self._nwell.dup()
            pickup = self._well_pickup.dup()
            l2n.register(nwell, "nwell")
            l2n.register(pickup, "well_pickup")
            l2n.connect(nwell)
            l2n.connect(nwell, pickup)
            l2n.connect(pickup, contact)
        for level in range(stage):
            via = self._vias[level].dup()
            l2n.register(via, f"via{level}")
            l2n.connect(conductors[f"metal{level}"], via)
            l2n.connect(via, conductors[f"metal{level + 1}"])
        self._connect_mim_plates(l2n, stage, conductors)
        try:
            l2n.extract_netlist()
        except Exception as exc:  # KLayout raises a bare RuntimeError
            raise self._error(f"antenna connectivity extraction failed: {exc}") from exc
        self._graphs[stage] = (l2n, conductors, index)
        return self._graphs[stage]

    def _connect_mim_plates(
        self, l2n: Any, stage: int, conductors: dict[str, Any]
    ) -> None:
        for name, level, plate, landings in self._mim_landings:
            if level > stage:
                continue
            top = plate.dup()
            cuts = landings.dup()
            l2n.register(top, f"{name}_top")
            l2n.register(cuts, f"{name}_top_via")
            l2n.connect(top)
            l2n.connect(top, cuts)
            l2n.connect(cuts, conductors[f"metal{level}"])

    def level_of(self, lef_layer: str | None) -> int | None:
        """The deck metal index named ``lef_layer``, or ``None``."""
        if lef_layer is None or lef_layer not in self.metal_names:
            return None
        return self.metal_names.index(lef_layer)

    def probe(self, stage: int, level: int, point: tuple[int, int]) -> Any:
        """The stage's net at ``point`` (dbu) on deck metal ``level``, or
        ``None`` when the point is on no drawn shape."""
        import klayout.db as kdb

        l2n, conductors, _ = self._graph(stage)
        conductor = conductors.get(f"metal{level}")
        if conductor is None:
            return None
        return l2n.probe_net(conductor, kdb.Point(*point))

    def areas(
        self, stage: int, probes: list[tuple[int, tuple[int, int]]]
    ) -> StageAreas:
        """The areas of the union of the nets that the ``(level, point)``
        ``probes`` existing at ``stage`` land on -- distinct nets share no
        geometry, so shared geometry counts once."""
        import klayout.db as kdb

        nets: dict[int, Any] = {}
        for level, point in probes:
            net = self.probe(stage, level, point) if level <= stage else None
            if net is not None:
                nets[net.cluster_id] = net
        l2n, _, index = self._graph(stage)
        gate: Any = kdb.Region()
        diffusion: Any = kdb.Region()
        metal: dict[int, Any] = {}
        for net in nets.values():
            gate = gate + self._active.intersect(
                l2n.polygons_of_net(net, index["poly"])
            )
            diffusion = diffusion + l2n.polygons_of_net(net, index["diffusion"])
            for level in range(stage + 1):
                if f"metal{level}" in index:
                    shapes = l2n.polygons_of_net(net, index[f"metal{level}"])
                    metal[level] = metal.get(level, kdb.Region()) + shapes
        return StageAreas(
            self.um2(gate.merged()),
            self.um2(diffusion.merged()),
            {level: shapes.merged() for level, shapes in metal.items()},
        )

    def um2(self, shapes: Any) -> float:
        """A merged Region's area in um^2."""
        return round(shapes.area() * self._dbu2_um2, 9)


def _mim_landings(
    layout: Any, top_cell: Any, deck: ExtractionDeck
) -> list[tuple[str, int, Any, Any]]:
    """Recognised top plates and their own vias to the landing metal."""
    dummy = region(layout, top_cell, deck.dummy)
    connections = []
    for capacitor in deck.capacitors:
        if capacitor.top_plate_via is None or capacitor.top_plate_via_metal is None:
            continue
        plate, bottom = capacitor_plate_regions(layout, top_cell, capacitor)
        plate -= dummy
        cuts = region(layout, top_cell, capacitor.top_plate_via).interacting(plate)
        if not bottom.is_empty() and not cuts.is_empty():
            level = deck.metals.index(capacitor.top_plate_via_metal)
            connections.append((capacitor.name, level, plate, cuts))
    return connections
