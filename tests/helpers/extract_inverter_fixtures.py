"""Shared synthetic per-PDK inverter layout builders for `klt extract` tests.

Lifted out of `tests/test_extract.py` (issue #5596) when the per-PDK
body/substrate-tap resolution tests moved into their own
`tests/test_extract_body_nets_*.py` sibling modules: these builders are
called both from those modules *and* from tests that stayed behind in
`tests/test_extract.py`, so they belong to neither and live here instead.

Each builder draws the same minimal inverter topology -- one NMOS with its
active outside the n-well, one PMOS with its active inside it, sharing a
single poly gate bar, contacted up to metal1 with a pin label on every net
-- on one PDK's own layer numbers, with optional well-/substrate-tie
geometry for the derived-tap mechanism (`tap_nplus`/`tap_pplus`). The
sky130 original, `_make_inverter_layout`, stays in `tests/test_extract.py`:
it is used almost exclusively there.

The three derived-tap decks (gf180mcu, sg13g2, sg13cmos5l) are
shape-for-shape identical once their layer numbers are mapped, so one
table-driven core, `_make_derived_tap_inverter_layout`, draws all three from
a `_TapLayers` role table and each `_make_<pdk>_inverter_layout` wrapper
only picks its deck's table.
"""

from __future__ import annotations

from dataclasses import dataclass

import klayout.db as kdb


@dataclass(frozen=True)
class _TapLayers:
    """The eight `(layer, datatype)` roles a derived-tap inverter draws."""

    active: tuple[int, int]
    nwell: tuple[int, int]
    poly: tuple[int, int]
    contact: tuple[int, int]
    metal1: tuple[int, int]
    label: tuple[int, int]  # text layer for the metal1 pin labels
    nplus: tuple[int, int]  # n-implant: covers the well tie (n+ diffusion)
    pplus: tuple[int, int]  # p-implant: covers the substrate tie (p+ diffusion)


#: Each deck's own numbers, named after its layer names. No deck draws a
#: distinct tap layer: `tap_nplus`/`tap_pplus` derive the ties from the
#: n-/p-implant rows instead (gf180mcu: issue #1084, sg13g2: issue #1273).
_GF180MCU_TAP_LAYERS = _TapLayers(
    active=(22, 0),  # Comp
    nwell=(21, 0),  # Nwell
    poly=(30, 0),  # Poly2
    contact=(33, 0),  # Contact
    metal1=(34, 0),  # Metal1
    label=(34, 10),  # Metal1.label
    nplus=(32, 0),  # Nplus
    pplus=(31, 0),  # Pplus
)

_SG13G2_TAP_LAYERS = _TapLayers(
    active=(1, 0),  # Activ.drawing
    nwell=(31, 0),  # NWell.drawing
    poly=(5, 0),  # GatPoly.drawing
    contact=(6, 0),  # Cont
    metal1=(8, 0),  # Metal1
    label=(8, 25),  # metal1_text
    nplus=(7, 0),  # nSD
    pplus=(14, 0),  # pSD
)

#: The cmos5l sibling of sg13g2 (issue #1414): the same seven drawing
#: layers, differing only in the label layer.
_SG13CMOS5L_TAP_LAYERS = _TapLayers(
    active=(1, 0),  # Activ.drawing
    nwell=(31, 0),  # NWell.drawing
    poly=(5, 0),  # GatPoly.drawing
    contact=(6, 0),  # Cont
    metal1=(8, 0),  # Metal1
    label=(8, 2),  # Metal1.pin
    nplus=(7, 0),  # nSD
    pplus=(14, 0),  # pSD
)


def _make_derived_tap_inverter_layout(
    layers: _TapLayers,
    *,
    well_tap_label: str | None = None,
    substrate_tap_label: str | None = None,
    straddle_tap_label: str | None = None,
) -> kdb.Layout:
    """Draw the minimal derived-tap inverter on one deck's `_TapLayers`.

    Shaped to exercise the deck's derived `tap_nplus`/`tap_pplus`
    well-/substrate-tie mechanism: the deck draws no distinct tap layer, so
    the ties are n-/p-implant-covered active instead.

    When `well_tap_label` is given, an n-implant-covered active strip is
    drawn *inside* the n-well (a well tie -- n+ diffusion tied to the n-type
    well), contacted + labelled with the given text. When
    `substrate_tap_label` is given, a p-implant-covered active strip is
    drawn *outside* every n-well (a substrate tie -- p+ diffusion tied to
    the p-type substrate), likewise contacted + labelled. Both off to the
    side (x -450..-150), clear of the transistors' own active geometry (x
    0..2000), so neither can be mistaken for ordinary source/drain
    diffusion. Either or both left `None` (the default) draws no
    corresponding tie -- exercising the pre-fix fallback behaviour.

    When `straddle_tap_label` is given, a single active shape straddling
    the n-well's bottom edge is drawn too: its inside-the-well half is
    n-implant-covered, its outside half p-implant-covered, so the one
    connected conductor is both a well tie and a substrate tie."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def shapes(role):
        return top.shapes(layout.layer(*role))

    def draw(role, box):
        shapes(role).insert(box)

    def label(text, x, y):
        shapes(layers.label).insert(kdb.Text(text, kdb.Trans(x, y)))

    # NMOS: active strip 0..2000 x 0..1000 (outside nwell). PMOS: active
    # strip 0..2000 x 2000..3000 (inside nwell -500..2500 x 1500..3500). One
    # continuous poly gate bar crosses both, mirroring
    # `tests/test_extract.py`'s `_make_inverter_layout`'s sky130 shape
    # one-for-one on each deck's own layer numbers.
    draw(layers.active, kdb.Box(0, 0, 2000, 1000))  # nmos active
    draw(layers.active, kdb.Box(0, 2000, 2000, 3000))  # pmos active
    draw(layers.nwell, kdb.Box(-500, 1500, 2500, 3500))
    draw(layers.poly, kdb.Box(800, -200, 1200, 3200))  # shared gate bar

    for y0 in (0, 2000):
        draw(layers.contact, kdb.Box(100, y0 + 300, 300, y0 + 700))  # S side
        draw(layers.contact, kdb.Box(1700, y0 + 300, 1900, y0 + 700))  # D side
        draw(layers.metal1, kdb.Box(0, y0 + 200, 400, y0 + 800))  # S side
        draw(layers.metal1, kdb.Box(1600, y0 + 200, 2000, y0 + 800))  # D side

    draw(layers.contact, kdb.Box(900, 1400, 1100, 1600))  # gate
    draw(layers.metal1, kdb.Box(850, 1350, 1150, 1650))  # gate

    for text, x, y in (
        ("VGND", 200, 500),
        ("Y", 1800, 500),
        ("VPWR", 200, 2500),
        ("Y", 1800, 2500),
        ("A", 1000, 1500),
    ):
        label(text, x, y)

    if well_tap_label is not None:
        # Well tie, off to the side so it never touches the PMOS's own
        # active strip.
        draw(layers.active, kdb.Box(-400, 2400, -200, 2600))
        draw(layers.nplus, kdb.Box(-400, 2400, -200, 2600))
        draw(layers.contact, kdb.Box(-380, 2450, -220, 2550))
        draw(layers.metal1, kdb.Box(-450, 2400, -150, 2600))
        label(well_tap_label, -300, 2500)

    if substrate_tap_label is not None:
        # Substrate tie, well below the NMOS active strip (y < 0) so it never
        # touches it.
        draw(layers.active, kdb.Box(-400, -800, -200, -200))
        draw(layers.pplus, kdb.Box(-400, -800, -200, -200))
        draw(layers.contact, kdb.Box(-380, -650, -220, -550))
        draw(layers.metal1, kdb.Box(-450, -700, -150, -500))
        label(substrate_tap_label, -300, -600)

    if straddle_tap_label is not None:
        # Straddling the nwell's bottom edge (y=1500): drawn 1300..1700, i.e.
        # 200 inside the well (>=1500, n-implant) and 200 outside it (<1500,
        # p-implant), off to the side (x -400..-200) so it never touches the
        # transistors' own active geometry. Contacted + labelled on its
        # outside-the-well (substrate) end.
        draw(layers.active, kdb.Box(-400, 1300, -200, 1700))
        draw(layers.nplus, kdb.Box(-400, 1500, -200, 1700))  # inside-well half
        draw(layers.pplus, kdb.Box(-400, 1300, -200, 1500))  # outside-well half
        draw(layers.contact, kdb.Box(-380, 1320, -220, 1420))
        draw(layers.metal1, kdb.Box(-450, 1300, -150, 1440))
        label(straddle_tap_label, -300, 1370)

    return layout


def _make_gf180mcu_inverter_layout(
    *,
    well_tap_label: str | None = None,
    substrate_tap_label: str | None = None,
    straddle_tap_label: str | None = None,
) -> kdb.Layout:
    """The minimal inverter on gf180mcu's layers (issue #1084); the tie
    options are `_make_derived_tap_inverter_layout`'s."""
    return _make_derived_tap_inverter_layout(
        _GF180MCU_TAP_LAYERS,
        well_tap_label=well_tap_label,
        substrate_tap_label=substrate_tap_label,
        straddle_tap_label=straddle_tap_label,
    )


def _make_sg13g2_inverter_layout(
    *,
    well_tap_label: str | None = None,
    substrate_tap_label: str | None = None,
    straddle_tap_label: str | None = None,
) -> kdb.Layout:
    """The minimal inverter on sg13g2's layers (issue #1273); the tie
    options are `_make_derived_tap_inverter_layout`'s."""
    return _make_derived_tap_inverter_layout(
        _SG13G2_TAP_LAYERS,
        well_tap_label=well_tap_label,
        substrate_tap_label=substrate_tap_label,
        straddle_tap_label=straddle_tap_label,
    )


def _make_sg13cmos5l_inverter_layout(
    *,
    well_tap_label: str | None = None,
    substrate_tap_label: str | None = None,
    straddle_tap_label: str | None = None,
) -> kdb.Layout:
    """The minimal inverter on sg13cmos5l's layers (issue #1414); the tie
    options are `_make_derived_tap_inverter_layout`'s."""
    return _make_derived_tap_inverter_layout(
        _SG13CMOS5L_TAP_LAYERS,
        well_tap_label=well_tap_label,
        substrate_tap_label=substrate_tap_label,
        straddle_tap_label=straddle_tap_label,
    )


def _make_sg13cmos5l_bare_gate_layout(*texts: tuple[int, int]) -> kdb.Layout:
    """The cmos5l inverter with its gate left as bare poly -- no contact,
    metal or pin label on it -- plus an ``X`` text there on each
    ``(layer, datatype)`` given (issue #11827, #11841).

    The gate's poly bar is the only conductor of that net, so a curated
    deck names it only through its ``poly_label`` layer (5/2 for this
    deck), and a runset-side correspondence has nothing in the metal stack
    to probe it by.
    """
    layout = _make_sg13cmos5l_inverter_layout()
    top = layout.top_cell()
    gate = kdb.Box(850, 1350, 1150, 1650)
    for layer in ((6, 0), (8, 0), (8, 2)):
        shapes = top.shapes(layout.layer(*layer))
        for shape in list(shapes.each_touching(gate)):
            shapes.erase(shape)
    for layer in texts:
        top.shapes(layout.layer(*layer)).insert(
            kdb.Text("X", kdb.Trans(gate.center().x, gate.center().y))
        )
    return layout
