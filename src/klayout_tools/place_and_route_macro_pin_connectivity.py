"""Locate hard-macro signal pins on metal in the final routed stream."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from ._c_stdout import native_stdout_to_stderr
from .extract_abstract import polygon_interior_point
from .extract_spef import DefName
from .lef_blocks import lef_statements, pin_statements, top_level_blocks
from .lef_header import parse_lef_header
from .place_and_route_pin_conductor import _lef_net_layer_gds_map

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck

    # Metal level, stream layer index and shape.
    Contact = tuple[int, int, kdb.Polygon]


_PIN_KEY = 2
_TOP = "klt-macro-pins"
# KLayout's ``macro_resolution_mode``: leave a macro with a FOREIGN to its GDS
# view, as the merge does, or draw it from the LEF all the same.
_AS_MERGED, _ALWAYS_LEF = 0, 1
# KLayout ends a token only at whitespace, so a name can contain a semicolon.
# One right before a keyword still counts as the end of a statement here. If
# KLayout reads a name there, its vias differ and the pins stay unresolved.
_COMPACT_END = re.compile(r";(?=(?:END|LAYER|PATH|POLYGON|RECT|VIA)\s)", re.IGNORECASE)
# KLayout appends the mask numbers to the name of a colored via's cell.
_MASK_SUFFIX = re.compile(r"(?:_\d+)+$")


@dataclass
class MacroPins:
    """One bound master in stream database units, shared across placements."""

    master: str
    lef: str
    drawn: bool = False
    ports: dict[str, list[Contact]] = field(default_factory=dict)
    outputs: set[str] = field(default_factory=set)
    # Why no pin's PORT can be used, or just this pin's.
    error: str | None = None
    pin_errors: dict[str, str] = field(default_factory=dict)

    def error_for(self, pin: str) -> str | None:
        error = self.error or self.pin_errors.get(pin)
        return error and f"Could not read PORT geometry from '{self.lef}': {error}"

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


def _port_vias(body: str) -> list[tuple[str, str]]:
    """Each pin's PORT VIA statements, without the MASK that only colors one."""
    vias = []
    tokens = iter(_COMPACT_END.sub(" ; ", body).split())
    for pin, keyword, args in pin_statements(tokens):
        if keyword == "VIA":
            at = 1 if args[0].upper() == "ITERATE" else 0
            if "".join(args[at : at + 1]).upper() == "MASK":
                del args[at : at + 2]
            vias.append((pin, " ".join(args)))
    return vias


def _read(path: Path, lefs: Sequence[str], dbu: float, resolution: int) -> kdb.Layout:
    """Read ``path`` with the LEF files of the merge, in order.

    The last definition of a via wins, whichever file uses it. Every kind of
    shape stays on: KLayout rejects an ``ITERATE`` of a kind that is off.
    """
    import klayout.db as kdb

    options = kdb.LoadLayoutOptions()
    config = options.lefdef_config
    config.dbu = dbu
    config.lef_files = list(lefs)
    config.read_lef_with_def = False
    config.pin_property_name = _PIN_KEY
    config.macro_resolution_mode = resolution
    layout = kdb.Layout()
    with native_stdout_to_stderr():
        layout.read(str(path), options)
    return layout


def _place(
    masters: Iterable[str], lefs: Sequence[str], tmp: str, dbu: float
) -> kdb.Layout:
    """Place each master at the origin, in the same way as the merge."""
    placed = [f"- i{i} {name} + PLACED ( 0 0 ) N ;" for i, name in enumerate(masters)]
    lines = [
        *("VERSION 5.8 ;", f"DESIGN {_TOP} ;", "UNITS DISTANCE MICRONS 1000 ;"),
        *(f"COMPONENTS {len(placed)} ;", *placed, "END COMPONENTS", "END DESIGN\n"),
    ]
    path = Path(tmp, "pins.def")
    path.write_text("\n".join(lines), encoding="utf-8")
    return _read(path, lefs, dbu, _AS_MERGED)


def _draw(lefs: Sequence[str], tmp: str, dbu: float) -> kdb.Layout:
    """Draw every macro in its LEF coordinates, even one with a FOREIGN."""
    path = Path(tmp, "every.lef")
    path.write_text("END LIBRARY\n", encoding="utf-8")
    return _read(path, lefs, dbu, _ALWAYS_LEF)


def _frame(drawn: kdb.Layout, cell: kdb.Cell, placed: kdb.Trans) -> kdb.Trans:
    """Map LEF coordinates into the frame of a master the merge has ``placed``.

    Normally that is the LEF frame, and the lower left of the SIZE box goes to
    the origin. The merge uses the GDS frame after a same-name FOREIGN.
    """
    import klayout.db as kdb

    outline = cell.bbox(drawn.find_layer("OUTLINE"))
    frame = placed.inverted() * kdb.Trans(kdb.Point() - outline.p1)
    if frame.rot:
        raise ValueError("rotated FOREIGN frame")
    return frame


def _mapped_layers(
    layout: kdb.Layout, layers: dict[str, tuple[int, int]]
) -> list[tuple[int, tuple[int, int]]]:
    """A via landing is drawn on the plain layer, a pin shape on its PIN purpose."""
    return [
        (index, layers[name])
        for index in layout.layer_indexes()
        if (name := layout.get_info(index).name.removesuffix(".PIN")) in layers
    ]


def _read_header(pins: MacroPins) -> str:
    """Note the output pins of a master, and return the body of its MACRO."""
    text = Path(pins.lef).read_text(encoding="utf-8", errors="replace")
    pins.outputs = {
        pin["name"]
        for macro in parse_lef_header(text)["macros"]
        if macro["name"] == pins.master
        for pin in macro["pins"]
        if pin["direction"] == "OUTPUT"
    }
    blocks = top_level_blocks(lef_statements(text))
    return next((b for kind, n, b in blocks if (kind, n) == ("MACRO", pins.master)), "")


def _vias(cell: kdb.Cell) -> Counter[tuple[str, str]]:
    """The name and place of each via in a master, whatever its mask."""
    return Counter(
        (_MASK_SUFFIX.sub("", via.cell.name), str(via.trans))
        for via in cell.each_inst()
    )


def _pin_shapes(
    cell: kdb.Cell, mapped: list[tuple[int, tuple[int, int]]]
) -> list[tuple[str, Contact]]:
    return [
        (pin, (*layer, shape.polygon))
        for index, layer in mapped
        for shape in cell.shapes(index).each()
        if (pin := shape.property(_PIN_KEY)) is not None and shape.polygon is not None
    ]


def _landings(
    cell: kdb.Cell, mapped: list[tuple[int, tuple[int, int]]]
) -> list[Contact]:
    return [
        (*layer, shape.polygon.transformed(via.trans))
        for via in cell.each_inst()
        for index, layer in mapped
        for shape in via.cell.shapes(index).each()
        if shape.polygon is not None
    ]


def _add_via_contacts(
    masters: dict[str, MacroPins],
    contacts: dict[str, list[tuple[str, Contact]]],
    drawn: kdb.Layout,
    probed: kdb.Layout,
    probes: dict[str, tuple[str, str, str]],
    layers: dict[str, tuple[int, int]],
) -> None:
    """Add the landings of each probed PORT VIA to the contacts of its pin."""
    mapped = _mapped_layers(probed, layers)
    found: dict[str, Counter[tuple[str, str]]] = {}
    for probe, (name, pin, statement) in probes.items():
        cell = probed.cell(probe)
        vias = _vias(cell)
        found[name] = found.get(name, Counter()) + vias
        contacts[name] += [(pin, landing) for landing in _landings(cell, mapped)]
        if not vias:
            # A contact that cannot be located could sit on another island.
            error = f"pin {pin}: VIA '{statement}' was not placed"
            masters[name].pin_errors.setdefault(DefName(pin), error)
    for name, vias in found.items():
        # Anything else means that KLayout reads the macro's text differently.
        # It can have more vias: those of its obstructions.
        if vias - _vias(drawn.cell(name)):
            masters[name].error = "KLayout reads other vias in its PORTs"


def _read_ports(
    masters: dict[str, MacroPins],
    lefs: Sequence[str],
    dbu: float,
    layers: dict[str, tuple[int, int]],
) -> None:
    """Collect every contact each pin's PORT declares, vias included.

    KLayout does not record which pin or statement placed a via, and gives two
    vias one cell if their names match once it adds a mask suffix. So each
    statement is read in a macro of its own, apart from the macro that has it.
    """
    contacts: dict[str, list[tuple[str, Contact]]] = {}
    probes: dict[str, tuple[str, str, str]] = {}
    frames: dict[str, kdb.Trans] = {}
    with TemporaryDirectory(prefix="klt-macro-lef-") as tmp:
        merged = _place(masters, lefs, tmp, dbu)
        placed = {ref.cell.name: ref.trans for ref in merged.cell(_TOP).each_inst()}
        drawn = _draw(lefs, tmp, dbu)
        mapped = _mapped_layers(drawn, layers)
        for name, pins in masters.items():
            body = _read_header(pins)
            contacts[name] = _pin_shapes(drawn.cell(name), mapped)
            for via in _port_vias(body):
                probes[f"klt-port-via-{len(probes)}"] = (name, *via)
            try:
                frames[name] = _frame(drawn, drawn.cell(name), placed[name])
            except ValueError as exc:
                pins.error = str(exc)
        if probes:
            lef = Path(tmp, "vias.lef")
            macros = (
                f"MACRO {name}\nPIN P\nPORT\nVIA {via} ;\nEND\nEND P\nEND {name}\n"
                for name, (_, _, via) in probes.items()
            )
            lef.write_text("".join([*macros, "END LIBRARY\n"]), encoding="utf-8")
            probed = _place(probes, [*lefs, str(lef)], tmp, dbu)
            _add_via_contacts(masters, contacts, drawn, probed, probes, layers)
    for name, pins in masters.items():
        for pin, (level, index, polygon) in contacts[name]:
            if pins.error_for(DefName(pin)) is None:
                pins.ports.setdefault(DefName(pin), []).append(
                    (level, index, polygon.transformed(frames[name]))
                )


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
    lefs: Sequence[str],
) -> dict[str, MacroPins]:
    """Index only requested instances, using the layer map and LEF files of the
    merge. ``lefs`` are those it reads before the macros' own, technology first."""
    if not macros or not lefs:
        return {}
    levels = {pair: i for i, pair in enumerate(deck.metals)}
    layers = {
        name: (levels[pair], index)
        for name, pair in _lef_net_layer_gds_map(layer_map_path).items()
        if pair in levels and (index := layout.find_layer(*pair)) is not None
    }
    masters: dict[str, MacroPins] = {}
    for macro in macros:
        name = macro["cell_name"]
        pins = masters.setdefault(name, MacroPins(name, macro["lef"]))
        pins.drawn = pins.drawn or macro.get("gds") is not None
    files = [str(Path(lef).resolve()) for lef in [*lefs, *(m["lef"] for m in macros)]]
    try:
        _read_ports(masters, list(dict.fromkeys(files)), layout.dbu, layers)
    except (OSError, RuntimeError, ValueError) as exc:
        # Unavailable geometry leaves just the macro fallback unresolved.
        for pins in masters.values():
            pins.ports.clear()
            pins.error = str(exc)
    return {DefName(m["instance"]): masters[m["cell_name"]] for m in macros}
