"""Locate hard-macro signal pins on metal in the final routed stream."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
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
# LEF lets a point be parenthesized.
_POINT = r"(?:\(\s+)?(\S+)\s+(\S+)(?:\s+\))?"
# A name spelled VIA is matched first, so that it opens no VIA statement.
_PIN_OR_VIA = re.compile(
    r"(?<![^\s;])(?:(?:END|LAYER)\s+VIA(?![^\s;])"
    r"|PIN\s+(?P<pin>[^\s;]+)|(?P<obs>OBS)(?!\S)|VIA\s+(?P<via>[^\s;][^;]*);)",
    re.IGNORECASE,
)
_VIA = re.compile(
    rf"(?:ITERATE\s+)?(?:MASK\s+\S+\s+)?{_POINT}\s+(\S+)"
    r"(?:\s+DO\s+(\d+)\s+BY\s+(\d+)\s+STEP\s+(\S+)\s+(\S+))?\s*",
    re.IGNORECASE,
)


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


def _port_offset(body: str, master: str, dbu: float) -> kdb.Vector:
    """Map LEF coordinates into the master frame used by the DEF reader.

    Normally the instance transform already places the LEF origin. With a
    same-name FOREIGN it places the GDS origin instead. A different name
    puts the FOREIGN transform inside a wrapper, leaving the instance alone.
    """
    import klayout.db as kdb

    foreign = _FOREIGN.search(body)
    if foreign is None or foreign[1] != master:
        return kdb.Vector()
    args = foreign[2].upper().replace("(", " ").replace(")", " ").split()
    if args[2:] not in ([], ["N"]):
        raise ValueError("rotated FOREIGN frame")
    x, y = map(float, args[:2]) if args else (0.0, 0.0)
    if origin := _ORIGIN.search(body):
        x += float(origin[1])
        y += float(origin[2])
    return kdb.DVector(x, y).to_itype(dbu)


def _port_vias(body: str) -> Iterator[tuple[str, str]]:
    """Each pin's PORT VIA statements. KLayout does not say who owns a via."""
    pin = None
    for match in _PIN_OR_VIA.finditer(body):
        if match["pin"] or match["obs"]:
            pin = match["pin"]
        elif match["via"] and pin is not None:
            yield pin, match["via"].strip()


def _placed_vias(
    placed: dict[kdb.Vector, list[kdb.Instance]], statement: str, dbu: float
) -> list[kdb.Instance]:
    """The vias KLayout placed for one PORT VIA statement, all or an error."""
    import klayout.db as kdb

    args = _VIA.fullmatch(statement)
    if args is None:
        raise ValueError(f"unsupported VIA '{statement}'")
    x, y, name, columns, rows, dx, dy = args.groups()
    base = kdb.DVector(float(x), float(y)).to_itype(dbu)
    step = kdb.DVector(float(dx or 0), float(dy or 0))
    vias = []
    for i in range(int(columns or 1)):
        for j in range(int(rows or 1)):
            # KLayout rounds the array's base and each offset on its own.
            at = base + kdb.DVector(step.x * i, step.y * j).to_itype(dbu)
            # A mask assignment adds a suffix to the cell name.
            found = [
                via
                for via in placed.get(at, ())
                if via.cell.name.startswith(f"VIA_{name}")
            ]
            if not found:
                raise ValueError(f"VIA '{name}' was not placed")
            vias += found
    return vias


def _read_lef(path: str, tech_lef: str, dbu: float) -> kdb.Layout:
    """Read a macro LEF without the DEF, which can suppress FOREIGN geometry.

    The technology LEF supplies the default PATH widths and the vias.
    """
    import klayout.db as kdb

    options = kdb.LoadLayoutOptions()
    options.lefdef_config.dbu = dbu
    options.lefdef_config.pin_property_name = _PIN_KEY
    options.lefdef_config.lef_files = [str(Path(tech_lef).resolve())]
    layout = kdb.Layout()
    # KLayout picks its LEF reader from the suffix, but a request accepts any name.
    with TemporaryDirectory(prefix="klt-macro-lef-") as tmp:
        link = Path(tmp, "macro.lef")
        link.symlink_to(Path(path).resolve())
        with native_stdout_to_stderr():
            layout.read(str(link), options)
    return layout


def _read_ports(
    pins: MacroPins,
    path: str,
    tech_lef: str,
    dbu: float,
    layers: dict[str, tuple[int, int]],
) -> None:
    """Collect every contact a pin's PORT declares, vias included."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    pins.outputs = {
        pin["name"]
        for macro in parse_lef_header(text)["macros"]
        if macro["name"] == pins.master
        for pin in macro["pins"]
        if pin["direction"] == "OUTPUT"
    }
    layout = _read_lef(path, tech_lef, dbu)
    cell = layout.cell(pins.master)
    body = next(
        (
            body
            for kind, name, body in top_level_blocks(lef_statements(text))
            if kind == "MACRO" and name == pins.master
        ),
        None,
    )
    if cell is None or body is None:
        return
    offset = _port_offset(body, pins.master, dbu)
    # A via landing is drawn on the plain layer, a pin shape on its PIN purpose.
    mapped = [
        (index, layers[name])
        for index in layout.layer_indexes()
        if (name := layout.get_info(index).name.removesuffix(".PIN")) in layers
    ]
    for index, layer in mapped:
        for shape in cell.shapes(index).each():
            pin = shape.property(_PIN_KEY)
            if pin is not None and shape.polygon is not None:
                pins.ports.setdefault(DefName(pin), []).append(
                    (*layer, shape.polygon.moved(offset))
                )
    placed: dict[kdb.Vector, list[kdb.Instance]] = {}
    for ref in cell.each_inst():
        placed.setdefault(ref.trans.disp, []).append(ref)
    incomplete = set()
    for pin, statement in _port_vias(body):
        try:
            vias = _placed_vias(placed, statement, dbu)
        except ValueError as exc:
            # A contact that cannot be located could sit on another island.
            incomplete.add(DefName(pin))
            pins.error = _unusable(path, f"pin {pin}: {exc}")
            continue
        pins.ports.setdefault(DefName(pin), []).extend(
            (*layer, shape.polygon.transformed(via.trans).moved(offset))
            for via in vias
            for index, layer in mapped
            for shape in via.cell.shapes(index).each()
            if shape.polygon is not None
        )
    for name in incomplete:
        pins.ports.pop(name, None)


def _unusable(path: str, error: object) -> str:
    return f"Could not read PORT geometry from '{path}': {error}"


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
    tech_lef: str | None,
) -> dict[str, MacroPins]:
    """Index only requested instances, using the merge's layer map and tech LEF."""
    if not macros or tech_lef is None:
        return {}
    levels = {pair: i for i, pair in enumerate(deck.metals)}
    layers = {
        name: (levels[pair], index)
        for name, pair in _lef_net_layer_gds_map(layer_map_path).items()
        if pair in levels and (index := layout.find_layer(*pair)) is not None
    }
    drawn = {m["cell_name"] for m in macros if m.get("gds") is not None}

    @cache
    def read(master: str, path: str) -> MacroPins:
        pins = MacroPins(master, master in drawn)
        try:
            _read_ports(pins, path, tech_lef, layout.dbu, layers)
        except (OSError, RuntimeError, ValueError) as exc:
            # Unavailable geometry leaves just this master's fallback unresolved.
            pins.ports.clear()
            pins.error = _unusable(path, exc)
        return pins

    return {DefName(m["instance"]): read(m["cell_name"], m["lef"]) for m in macros}
