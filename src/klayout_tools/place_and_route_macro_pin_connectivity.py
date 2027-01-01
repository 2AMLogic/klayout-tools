"""Locate hard-macro signal pins on metal in the final routed stream."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from ._c_stdout import native_stdout_to_stderr
from .extract_abstract import polygon_interior_point
from .extract_spef import DefName
from .lef_blocks import (
    Statement,
    lef_statements,
    pin_statements,
    statement_tokens,
    top_level_blocks,
)
from .lef_header import parse_lef_header
from .place_and_route_pin_conductor import _lef_net_layer_gds_map

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck

    # Metal level, stream layer index and shape.
    Contact = tuple[int, int, kdb.Polygon]


_PIN_KEY = 2
_FOREIGN = Statement(r"FOREIGN\s+(\S+)\s*([^;]*);")
_ORIGIN = Statement(r"ORIGIN\s+(\S+)\s+(\S+)\s*;")


@dataclass
class MacroPins:
    """One bound master in stream database units, shared across placements."""

    master: str
    drawn: bool
    ports: dict[str, list[Contact]] = field(default_factory=dict)
    outputs: set[str] = field(default_factory=set)
    # Why no pin's PORT can be used, or just this pin's.
    error: str | None = None
    pin_errors: dict[str, str] = field(default_factory=dict)

    def error_for(self, pin: str) -> str | None:
        return self.error or self.pin_errors.get(pin)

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


def _port_vias(body: str) -> list[tuple[str, str]]:
    """Each pin's PORT VIA statements, without the MASK that only colors one."""
    vias = []
    for pin, keyword, args in pin_statements(statement_tokens(body)):
        if keyword == "VIA":
            at = 1 if args[0].upper() == "ITERATE" else 0
            if "".join(args[at : at + 1]).upper() == "MASK":
                del args[at : at + 2]
            vias.append((pin, " ".join(args)))
    return vias


def _read_lef(lef: Path, tech_lef: str, dbu: float) -> kdb.Layout:
    """Read a macro LEF without the DEF, which can suppress FOREIGN geometry.

    The technology LEF supplies the default PATH widths and the vias. KLayout
    picks its LEF reader from the suffix, so ``lef`` must be named ``*.lef``.
    """
    import klayout.db as kdb

    options = kdb.LoadLayoutOptions()
    options.lefdef_config.dbu = dbu
    options.lefdef_config.pin_property_name = _PIN_KEY
    options.lefdef_config.lef_files = [str(Path(tech_lef).resolve())]
    layout = kdb.Layout()
    with native_stdout_to_stderr():
        layout.read(str(lef), options)
    return layout


def _mapped_layers(
    layout: kdb.Layout, layers: dict[str, tuple[int, int]]
) -> list[tuple[int, tuple[int, int]]]:
    """A via landing is drawn on the plain layer, a pin shape on its PIN purpose."""
    return [
        (index, layers[name])
        for index in layout.layer_indexes()
        if (name := layout.get_info(index).name.removesuffix(".PIN")) in layers
    ]


def _via_contacts(
    definitions: str,
    statements: Sequence[str],
    tmp: str,
    tech_lef: str,
    dbu: float,
    layers: dict[str, tuple[int, int]],
) -> Iterator[list[Contact] | None]:
    """The landings of each PORT VIA statement, or None if it places no via.

    KLayout does not record which pin or statement placed a via, and gives two
    vias one cell if their names match once it adds a mask suffix. So each
    statement is read in a macro of its own, apart from the macro LEF.
    """
    lef = Path(tmp, "vias.lef")
    names = [f"klt-port-via-{i}" for i in range(len(statements))]
    macros = (
        f"MACRO {name}\nPIN P\nPORT\nVIA {statement} ;\nEND\nEND P\nEND {name}\n"
        for name, statement in zip(names, statements, strict=True)
    )
    lef.write_text("".join([definitions, *macros, "END LIBRARY\n"]), encoding="utf-8")
    layout = _read_lef(lef, tech_lef, dbu)
    mapped = _mapped_layers(layout, layers)
    for name in names:
        vias = list(layout.cell(name).each_inst())
        yield (
            [
                (*layer, shape.polygon.transformed(via.trans))
                for via in vias
                for index, layer in mapped
                for shape in via.cell.shapes(index).each()
                if shape.polygon is not None
            ]
            if vias
            else None
        )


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
    blocks = list(top_level_blocks(lef_statements(text)))
    body = next((b for kind, n, b in blocks if (kind, n) == ("MACRO", pins.master)), "")
    contacts: list[tuple[str, Contact]] = []
    with TemporaryDirectory(prefix="klt-macro-lef-") as tmp:
        link = Path(tmp, "macro.lef")
        link.symlink_to(Path(path).resolve())
        layout = _read_lef(link, tech_lef, dbu)
        cell = layout.cell(pins.master)
        if cell is None or not body:
            return
        for index, layer in _mapped_layers(layout, layers):
            for shape in cell.shapes(index).each():
                pin = shape.property(_PIN_KEY)
                if pin is not None and shape.polygon is not None:
                    contacts.append((pin, (*layer, shape.polygon)))
        if vias := _port_vias(body):
            definitions = "".join(
                f"VIA {name} {via}\nEND {name}\n"
                for kind, name, via in blocks
                if kind == "VIA"
            )
            statements = [statement for _, statement in vias]
            found = _via_contacts(definitions, statements, tmp, tech_lef, dbu, layers)
            for (pin, statement), landings in zip(vias, found, strict=True):
                if landings is None:
                    # A contact that cannot be located could sit on another island.
                    error = f"pin {pin}: VIA '{statement}' was not placed"
                    pins.pin_errors.setdefault(DefName(pin), _unusable(path, error))
                contacts += [(pin, landing) for landing in landings or ()]
    offset = _port_offset(body, pins.master, dbu)
    for pin, (level, index, polygon) in contacts:
        if DefName(pin) not in pins.pin_errors:
            pins.ports.setdefault(DefName(pin), []).append(
                (level, index, polygon.moved(offset))
            )


def _unusable(path: str, error: object) -> str:
    return f"Could not read PORT geometry from '{path}': {error}"


def unresolved_reason(errors: Sequence[str | None]) -> str:
    """Explain unresolved hard-macro pins, with each one's LEF error, if any."""
    reason = (
        "Could not resolve a unique conductor for a hard-macro pin "
        "from its label or placed LEF PORT geometry."
    )
    return " ".join([reason, *sorted({error for error in errors if error})])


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
