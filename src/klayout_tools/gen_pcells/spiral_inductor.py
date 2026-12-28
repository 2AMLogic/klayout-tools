"""``spiral_inductor`` reference generator PCell for ``klt gen`` (issue #10068).

Draws the geometry of
:func:`klayout_tools.gen_spiral_inductor.spiral_inductor_layout` in integer
database units: the winding as closed outlines on the winding metal (one for
the single-ended topology, two half-windings and a tap lead for
``symmetric_ct``, issue #10069), the underpass shapes, the via cuts, and --
when ``recognition_marker`` resolved layers -- the device-recognition marker,
pins, labels and device text. Request validation and reporting live in
:mod:`klayout_tools.gen_spiral_inductor_spec`.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

from ._common_params import DynamicPCellAttrs


def _declare_request_params(pcell: Any) -> None:
    """Declare the request-facing parameters."""
    pcell.param(
        "topology",
        pcell.TypeString,
        "Winding topology: 'single' (default; PLUS and MINUS) or "
        "'symmetric_ct' ('differential' is accepted; PLUS, MINUS and CT)",
        default="single",
    )
    pcell.param(
        "shape",
        pcell.TypeString,
        "Winding layout: 'square' (default) or 'octagonal' (45-degree corners)",
        default="square",
    )
    pcell.param(
        "outer_diameter_um",
        pcell.TypeDouble,
        "Outer diameter of the winding, outer edge to outer edge (um); the "
        "cell's bounding box side",
        default=100.0,
    )
    pcell.param(
        "width_um",
        pcell.TypeDouble,
        "Winding and underpass metal width (um)",
        default=5.0,
    )
    pcell.param(
        "spacing_um",
        pcell.TypeDouble,
        "Edge-to-edge spacing between winding turns (um)",
        default=5.0,
    )
    pcell.param(
        "turns",
        pcell.TypeDouble,
        "Winding turns in quarter turns (1.0 .. 16.0); the innermost leg ends "
        "on the underpass via",
        default=3.0,
    )
    pcell.param(
        "winding_metal",
        pcell.TypeInt,
        "Winding metal level, 1 = bottom metal (0: the PDK's top metal)",
        default=0,
    )
    pcell.param(
        "underpass_metal",
        pcell.TypeInt,
        "Underpass exit metal level, the one directly below the winding "
        "(0: the winding level minus one)",
        default=0,
    )
    pcell.param(
        "recognition_marker",
        pcell.TypeBoolean,
        "Draw the deck's spiral-inductor device-recognition marker, pins "
        "and device text (sg13g2, sg13cmos5l, sky130 and gf180mcu)",
        default=False,
    )
    pcell.param(
        "shield",
        pcell.TypeBoolean,
        "Draw a slotted ground shield on the bottom metal",
        default=False,
    )


def _declare_hidden_params(pcell: Any, kdb: Any) -> None:
    """Declare the hidden layer, deck-rule and recognition parameters that
    ``spiral_inductor_layer_params`` resolves against the PDK."""
    for name, description in (
        ("winding_layer", "Winding drawing layer"),
        ("underpass_layer", "Underpass drawing layer"),
        ("via_layer", "Winding-to-underpass via layer"),
        ("shield_layer", "Patterned ground shield layer"),
        ("marker_layer", "Recognition marker layer"),
        ("pin_layer", "Recognition pin layer"),
        ("pin_label_layer", "Recognition pin label layer"),
        ("device_text_layer", "Recognition device text layer"),
    ):
        pcell.param(
            name, pcell.TypeLayer, description, default=kdb.LayerInfo(0, 0), hidden=True
        )
    for name, description in (
        ("via_cut_um", "Underpass via cut side (um)"),
        ("via_space_um", "Underpass via cut spacing (um)"),
        ("via_large_array_space_um", "Via cut spacing for arrays 4x4 or larger (um)"),
        ("via_enclosure_um", "Metal enclosure of the via landing (um)"),
        ("grid_um", "Manufacturing grid (um)"),
        ("shield_grid_um", "Bottom metal manufacturing grid (um)"),
    ):
        pcell.param(name, pcell.TypeDouble, description, default=0.0, hidden=True)
    for name in ("shield_side_steps", "shield_width_steps", "shield_gap_steps"):
        pcell.param(name, pcell.TypeInt, name, default=0, hidden=True)
    pcell.param(
        "recognition", pcell.TypeBoolean, "Draw recognition", default=False, hidden=True
    )
    for name in ("device_text", "port_a_label", "port_b_label", "port_ct_label"):
        pcell.param(name, pcell.TypeString, "Recognition text", default="", hidden=True)


def _to_db(dbu: float, *values_um: float) -> tuple[int, ...]:
    return tuple(round(value / dbu) for value in values_um)


def _polygon(
    cell: Any, layout: Any, layer: Any, points: list[tuple[float, float]]
) -> None:
    import klayout.db as kdb

    dbu = layout.dbu
    cell.shapes(layout.layer(layer)).insert(
        kdb.Polygon([kdb.Point(*_to_db(dbu, x, y)) for x, y in points])
    )


def _boxes(
    cell: Any,
    layout: Any,
    layer: Any,
    boxes: Iterable[tuple[float, float, float, float]],
) -> None:
    import klayout.db as kdb

    dbu = layout.dbu
    shapes = cell.shapes(layout.layer(layer))
    for box in boxes:
        shapes.insert(kdb.Box(*_to_db(dbu, *box)))


def _text(
    cell: Any, layout: Any, layer: Any, string: str, point: tuple[float, float]
) -> None:
    import klayout.db as kdb

    cell.shapes(layout.layer(layer)).insert(
        kdb.Text(string, kdb.Trans(*_to_db(layout.dbu, *point)))
    )


def _draw_recognition(pcell: Any, shapes: dict[str, Any]) -> None:
    """Draw the recognition marker, pins, labels and device text, plus the
    MINUS landing pad and vias where ``shapes`` carries them."""
    cell, klayout = pcell.cell, pcell.layout
    if "minus_pad" in shapes:
        _boxes(cell, klayout, pcell.winding_layer, [shapes["minus_pad"]])
        _boxes(cell, klayout, pcell.via_layer, shapes["minus_vias"])
    _boxes(cell, klayout, pcell.marker_layer, [shapes["marker"]])
    for pin in shapes["pins"]:
        _boxes(cell, klayout, pcell.pin_layer, [pin["box"]])
        _text(cell, klayout, pcell.pin_label_layer, pin["label"], pin["label_point"])
    _text(
        cell,
        klayout,
        pcell.device_text_layer,
        pcell.device_text,
        shapes["device_text_point"],
    )


def _build_spiral_inductor_pcell() -> dict[str, type[kdb.PCellDeclarationHelper]]:
    """Build the ``spiral_inductor`` PCell -- a planar spiral, single-ended
    or symmetric centre-tapped.

    Defined inside a function so importing ``klayout_tools.gen`` doesn't pay
    ``klayout.db``'s load cost until a generator runs (the same lazy-import
    discipline every sibling ``_build_<family>_pcell()`` factory follows).
    """
    import klayout.db as kdb

    from klayout_tools.gen_spiral_inductor import SpiralRules, spiral_inductor_layout
    from klayout_tools.gen_spiral_inductor_shield import ShieldPattern

    class _SpiralInductorPCell(DynamicPCellAttrs, kdb.PCellDeclarationHelper):
        """Square or octagonal spiral on the winding metal with via-landed
        exits one metal below: single-ended (issue #10068) or symmetric
        centre-tapped (issue #10069)."""

        topology: str
        shape: str
        outer_diameter_um: float
        width_um: float
        spacing_um: float
        turns: float
        winding_metal: int
        underpass_metal: int
        recognition_marker: bool
        shield: bool
        shield_layer: kdb.LayerInfo
        shield_grid_um: float
        shield_side_steps: int
        shield_width_steps: int
        shield_gap_steps: int
        winding_layer: kdb.LayerInfo
        underpass_layer: kdb.LayerInfo
        via_layer: kdb.LayerInfo
        via_cut_um: float
        via_space_um: float
        via_large_array_space_um: float
        via_enclosure_um: float
        grid_um: float
        recognition: bool
        marker_layer: kdb.LayerInfo
        pin_layer: kdb.LayerInfo
        pin_label_layer: kdb.LayerInfo
        device_text_layer: kdb.LayerInfo
        device_text: str
        port_a_label: str
        port_b_label: str
        port_ct_label: str

        def __init__(self) -> None:
            super().__init__()
            _declare_request_params(self)
            _declare_hidden_params(self, kdb)

        def display_text_impl(self) -> str:
            return (
                f"spiral_inductor({self.topology},{self.shape},{self.turns}t,"
                f"{self.outer_diameter_um}um)"
            )

        def produce_impl(self) -> None:
            from klayout_tools.gen_spiral_inductor_symmetric import (
                recognition_shapes,
            )

            request = {
                "topology": self.topology,
                "shape": self.shape,
                "outer_diameter_um": self.outer_diameter_um,
                "width_um": self.width_um,
                "spacing_um": self.spacing_um,
                "turns": self.turns,
            }

            def pair(info: kdb.LayerInfo) -> tuple[int, int]:
                return (info.layer, info.datatype)

            rules = SpiralRules(
                winding=pair(self.winding_layer),
                underpass=pair(self.underpass_layer),
                via=pair(self.via_layer),
                via_cut_um=self.via_cut_um,
                via_space_um=self.via_space_um,
                via_large_array_space_um=self.via_large_array_space_um,
                via_enclosure_um=self.via_enclosure_um,
                grid_um=self.grid_um,
            )
            layout = spiral_inductor_layout(request, rules)
            cell, klayout = self.cell, self.layout
            symmetric = layout.get("topology") == "symmetric_ct"
            for outline in (
                layout["winding_shapes"] if symmetric else [layout["winding"]]
            ):
                _polygon(cell, klayout, self.winding_layer, outline)
            for outline in (
                layout["underpass_shapes"] if symmetric else [layout["underpass"]]
            ):
                _polygon(cell, klayout, self.underpass_layer, outline)
            _boxes(cell, klayout, self.via_layer, layout["via"])
            if self.shield:
                pattern = ShieldPattern(
                    self.shield_grid_um,
                    self.shield_side_steps,
                    self.shield_width_steps,
                    self.shield_gap_steps,
                )
                _boxes(cell, klayout, self.shield_layer, pattern.boxes())
            if self.recognition:
                shapes = recognition_shapes(
                    request,
                    layout,
                    rules,
                    (self.port_a_label, self.port_b_label, self.port_ct_label),
                )
                _draw_recognition(self, shapes)

    return {"spiral_inductor": _SpiralInductorPCell}
