"""The ``klt.cmos_row.routing/1`` document and how it is drawn.

:mod:`klayout_tools.cmos_row_router` produces the document and re-exports
these names, which is where callers import them from.
:func:`routing_shapes` gives the routed rectangles as geometry shapes and
:func:`routed_layout` writes the completed row with its routing as a
``klayout.db`` layout for DRC and extraction.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final, Literal, TypedDict

from .cmos_row_clearance import strip_box
from .cmos_row_frame import Shape
from .cmos_row_geometry import row_layout
from .cmos_row_rules import ROW_RULE_FAMILIES
from .decks import get_extraction_deck, get_layer_names

if TYPE_CHECKING:
    import klayout.db as kdb

SCHEMA_VERSION: Final = "klt.cmos_row.routing/1"


class Wire(TypedDict):
    """A straight wire between two points on one metal, ``width_dbu`` wide."""

    net: str
    layer: str
    start_dbu: list[int]
    end_dbu: list[int]
    width_dbu: int


class Via(TypedDict):
    """One cut and the landing pads the two metals give it."""

    net: str
    lower_layer: str
    cut_layer: str
    upper_layer: str
    cut_box_dbu: list[int]
    lower_box_dbu: list[int]
    upper_box_dbu: list[int]


class Port(TypedDict):
    """An achieved boundary port on the reported conductor layer."""

    name: str
    layer: str
    edge: str
    x_dbu: int
    y_dbu: int


class RowRouting(TypedDict):
    """The ``klt.cmos_row.routing/1`` document."""

    schema_version: Literal["klt.cmos_row.routing/1"]
    wires: list[Wire]
    vias: list[Via]
    ports: list[Port]


def _pairs(pdk: str) -> dict[str, tuple[int, int]]:
    """Layer name to ``[layer, datatype]`` for the two routing metals and cut."""
    family = ROW_RULE_FAMILIES[pdk]
    names = get_layer_names(pdk)
    return {
        names[pair]: pair
        for pair in (family.metals[0].layer, family.metals[1].layer, family.via_layer)
    }


def wire_box(wire: Mapping) -> list[int]:
    """The rectangle a ``wires`` entry draws."""
    (x0, y0), (x1, y1), width = wire["start_dbu"], wire["end_dbu"], wire["width_dbu"]
    if y0 == y1:
        return list(strip_box(min(x0, x1), max(x0, x1), y0, width, True))
    return list(strip_box(min(y0, y1), max(y0, y1), x0, width, False))


def routing_shapes(routing: Mapping, pdk: str) -> list[Shape]:
    """Every routed rectangle as a ``klt.cmos_row.geometry/1`` shape: the
    wires (``route``), each via's cut (``via``) and its landing pads."""
    shapes = [
        Shape(
            layer=wire["layer"], box_dbu=wire_box(wire), net=wire["net"], role="route"
        )
        for wire in routing["wires"]
    ]
    for via in routing["vias"]:
        shapes.append(
            Shape(
                layer=via["cut_layer"],
                box_dbu=list(via["cut_box_dbu"]),
                net=via["net"],
                role="via",
            )
        )
        for layer, key in (
            ("lower_layer", "lower_box_dbu"),
            ("upper_layer", "upper_box_dbu"),
        ):
            shapes.append(
                Shape(
                    layer=via[layer], box_dbu=list(via[key]), net=via["net"], role="pad"
                )
            )
    return shapes


def routed_layout(geometry: Mapping, routing: Mapping) -> kdb.Layout:
    """The completed document with ``routing`` as a ``klayout.db`` layout."""
    import klayout.db as kdb

    layout = row_layout(geometry)
    top = layout.top_cell()
    pairs = _pairs(geometry["pdk"])
    for shape in routing_shapes(routing, geometry["pdk"]):
        top.shapes(layout.layer(*pairs[shape["layer"]])).insert(
            kdb.Box(*shape["box_dbu"])
        )
    if ports := routing.get("ports"):
        deck = get_extraction_deck(geometry["pdk"])
        labels = dict(zip(deck.metals, deck.metal_labels, strict=True))
        for port in ports:
            pin = labels[pairs[port["layer"]]]
            assert pin is not None  # both row routing metals have label purposes
            text = kdb.Text(port["name"], port["x_dbu"], port["y_dbu"])
            top.shapes(layout.layer(*pin)).insert(text)
    return layout


def write_row_routing(geometry: Mapping, routing: Mapping, path) -> str:
    """Write :func:`routed_layout` of the two documents to ``path``; return it."""
    routed_layout(geometry, routing).write(str(path))
    return str(path)
