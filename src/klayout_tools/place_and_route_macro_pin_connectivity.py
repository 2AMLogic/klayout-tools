"""Locate hard-macro signal pins on metal in the final routed stream."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from ._c_stdout import native_stdout_to_stderr
from .extract_abstract import polygon_interior_point
from .extract_spef import DefName
from .lef_blocks import Statement, lef_statements, top_level_blocks
from .lef_header import parse_lef_header
from .place_and_route_pin_conductor import _lef_net_layer_gds_map

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


_PIN_KEY = 2
_FOREIGN = Statement(r"FOREIGN\s+(\S+)\s*([^;]*);")
_ORIGIN = Statement(r"ORIGIN\s+(\S+)\s+(\S+)\s*;")


@dataclass
class MacroPins:
    """One bound master in stream database units, shared across placements."""

    master: str
    drawn: bool
    ports: dict[str, list[tuple[int, int, kdb.Polygon]]] = field(default_factory=dict)
    outputs: set[str] = field(default_factory=set)
    error: str | None = None

    def points(
        self, top: kdb.Cell, ref: kdb.Instance, pin: str
    ) -> list[tuple[kdb.Point, int]]:
        """Probe every piece of real metal overlapping the exact PORT shape.

        A physical view must supply its own pad, even if the parent wire
        crosses the port. An empty abstract master can only be located by
        the routed metal at the placed port. Never add a PORT to the graph.
        """
        import klayout.db as kdb

        points: list[tuple[kdb.Point, int]] = []
        if ref.cell.name != self.master:
            return points
        trans = ref.cplx_trans
        for level, layer, polygon in self.ports.get(pin, ()):
            cell, window = ref.cell, polygon
            if not self.drawn:
                cell, window = top, polygon.transformed(trans)
            nearby = cell.begin_shapes_rec_overlapping(layer, window.bbox())
            # Probe inside the conductor, even for a sliver of overlap.
            metal = kdb.Region(nearby).overlapping(kdb.Region(window))
            for piece in metal.each():
                point = polygon_interior_point(piece)
                points.append((trans * point if self.drawn else point, level))
        return points


def _port_offset(text: str, master: str, dbu: float) -> kdb.Vector:
    """Map LEF coordinates into the master frame used by the DEF reader.

    Normally the instance transform already places the LEF origin. With a
    same-name FOREIGN it places the GDS origin instead. A different name
    puts the FOREIGN transform inside a wrapper, leaving the instance alone.
    """
    import klayout.db as kdb

    for kind, name, body in top_level_blocks(lef_statements(text)):
        if kind != "MACRO" or name != master:
            continue
        foreign = _FOREIGN.search(body)
        if foreign is None or foreign[1] != master:
            break
        args = foreign[2].split()
        if args[2:] not in ([], ["N"]):
            raise ValueError("rotated FOREIGN frame")
        x, y = map(float, args[:2]) if args else (0.0, 0.0)
        if origin := _ORIGIN.search(body):
            x += float(origin[1])
            y += float(origin[2])
        return kdb.DVector(x, y).to_itype(dbu)
    return kdb.Vector()


def _read_ports(
    pins: MacroPins, path: str, dbu: float, layers: dict[str, tuple[int, int]]
) -> None:
    """Read the LEF on its own. A DEF import can suppress FOREIGN geometry."""
    import klayout.db as kdb

    text = Path(path).read_text(encoding="utf-8", errors="replace")
    pins.outputs = {
        pin["name"]
        for macro in parse_lef_header(text)["macros"]
        if macro["name"] == pins.master
        for pin in macro["pins"]
        if pin["direction"] == "OUTPUT"
    }
    offset = _port_offset(text, pins.master, dbu)
    options = kdb.LoadLayoutOptions()
    options.lefdef_config.dbu = dbu
    options.lefdef_config.pin_property_name = _PIN_KEY
    layout = kdb.Layout()
    # KLayout picks its LEF reader from the suffix, but a request accepts any name.
    with TemporaryDirectory(prefix="klt-macro-lef-") as tmp:
        link = Path(tmp, f"{Path(path).stem}.lef")
        link.symlink_to(Path(path).resolve())
        with native_stdout_to_stderr():
            layout.read(str(link), options)
    cell = layout.cell(pins.master)
    if cell is None:
        return
    for index in layout.layer_indexes():
        mapped = layers.get(layout.get_info(index).name)
        if mapped is None:
            continue
        for shape in cell.shapes(index).each():
            pin = shape.property(_PIN_KEY)
            if pin is not None and shape.polygon is not None:
                pins.ports.setdefault(DefName(pin), []).append(
                    (*mapped, shape.polygon.moved(offset))
                )


def unresolved_reason(macros: Sequence[MacroPins]) -> str:
    """Explain unresolved hard-macro pins, naming each LEF that was unusable."""
    reason = (
        "Could not resolve a unique conductor for a hard-macro pin "
        "from its label or placed LEF PORT geometry."
    )
    return " ".join([reason, *sorted({m.error for m in macros if m.error})])


def macro_pins(
    layout: kdb.Layout,
    deck: ExtractionDeck,
    macros: Sequence[dict[str, Any]],
    layer_map_path: str | None,
) -> dict[str, MacroPins]:
    """Index only requested instances, using the merge's NET layer mapping."""
    if not macros:
        return {}
    levels = {pair: i for i, pair in enumerate(deck.metals)}
    layers = {
        f"{name}.PIN": (levels[pair], index)
        for name, pair in _lef_net_layer_gds_map(layer_map_path).items()
        if pair in levels and (index := layout.find_layer(*pair)) is not None
    }
    drawn = {m["cell_name"] for m in macros if m.get("gds") is not None}

    @cache
    def read(master: str, path: str) -> MacroPins:
        pins = MacroPins(master, master in drawn)
        try:
            _read_ports(pins, path, layout.dbu, layers)
        except (OSError, RuntimeError, ValueError) as exc:
            # Unavailable geometry leaves just this master's fallback unresolved.
            pins.ports.clear()
            pins.error = f"Could not read PORT geometry from '{path}': {exc}"
        return pins

    return {DefName(m["instance"]): read(m["cell_name"], m["lef"]) for m in macros}
