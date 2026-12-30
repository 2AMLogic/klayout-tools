"""Hand-drawn sg13g2 ``inductor2`` with TopMetal1 leads (issue #12242).

A TopMetal2 winding under an ``IND`` marker, dropped by TopVia2 to two
TopMetal1 leads whose pins straddle the marker's bottom edge, each continued
by a labelled TopMetal1 stub -- the layer arrangement the IHP ``inductor2``
PyCell draws. The committed ``tests/fixtures/runset_inductor/tm1_leads*.lvsdb``
databases are the pinned runset's own output over :func:`coil` as drawn here
(see that directory's README): change the geometry and they must be re-captured.
"""

from __future__ import annotations

import klayout.db as kdb

UM = 1000
IND, IND_PIN, IND_TEXT, TEXT = (27, 0), (27, 2), (27, 25), (63, 0)
METAL5, METAL5_TEXT = (67, 0), (67, 25)
TOPMETAL1, TOPMETAL1_PIN, TOPMETAL1_TEXT = (126, 0), (126, 2), (126, 25)
TOPVIA2, TOPMETAL2 = (133, 0), (134, 0)
MIM, VMIM = (36, 0), (129, 0)


class _Draw:
    """Boxes and texts in micrometres onto one cell."""

    def __init__(self, top: kdb.Cell) -> None:
        self.top = top

    def box(self, layer: tuple[int, int], x1, y1, x2, y2) -> None:
        self.top.shapes(self.top.layout().layer(*layer)).insert(
            kdb.Box(round(x1 * UM), round(y1 * UM), round(x2 * UM), round(y2 * UM))
        )

    def text(self, layer: tuple[int, int], string: str, x, y) -> None:
        self.top.shapes(self.top.layout().layer(*layer)).insert(
            kdb.Text(string, kdb.Trans(round(x * UM), round(y * UM)))
        )


def coil(*, mim: bool = False, gap_um: float = 0.0, bridge: bool = False) -> kdb.Layout:
    """The coil as top cell ``COIL``, ports ``A``/``B``.

    ``mim`` adds an independent ``cap_cmim`` beside it (ports ``BOT``/``PLUS``).
    ``gap_um`` ends the ``A`` stub that far short of the ``A`` pin, and
    ``bridge`` straps the two stubs together outside the marker.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    draw = _Draw(layout.create_cell("COIL"))

    draw.box(IND, 0, 0, 60, 60)
    draw.text(TEXT, "inductor2", 30, 30)
    draw.box(TOPMETAL2, 10, 10, 16, 50)
    draw.box(TOPMETAL2, 10, 44, 50, 50)
    draw.box(TOPMETAL2, 44, 10, 50, 50)
    for name, label, x in (("A", "LA", 10), ("B", "LB", 44)):
        draw.box(TOPMETAL1, x, -1, x + 6, 16)  # the lead, under the winding
        for dx in (1, 3.5):
            draw.box(TOPVIA2, x + dx, 12, x + dx + 0.9, 12.9)
        draw.box(IND_PIN, x, -1, x + 6, 1)
        draw.box(TOPMETAL1_PIN, x, -1, x + 6, 1)
        draw.text(IND_TEXT, label, x + 3, 0)
        # Without a gap the stub overlaps the pin up to the marker edge.
        end = -1 - gap_um if gap_um and name == "A" else 0
        draw.box(TOPMETAL1, x, -30, x + 6, end)
        draw.text(TOPMETAL1_TEXT, name, x + 3, -20)
    if bridge:
        draw.box(TOPMETAL1, 10, -30, 50, -25)

    if mim:
        draw.box(METAL5, 89.4, -0.6, 97.6, 7.6)  # bottom plate
        draw.box(MIM, 90, 0, 97, 7)
        for row in range(3):
            for column in range(3):
                x, y = 91 + 2 * column, 1 + 2 * row
                draw.box(VMIM, x, y, x + 0.42, y + 0.42)
        draw.box(TOPMETAL1, 90, 0, 97, 7)  # top plate
        draw.box(METAL5, 75, 2, 90, 4)
        draw.text(METAL5_TEXT, "BOT", 76, 3)
        draw.box(TOPMETAL1, 96, 2, 111, 4)
        draw.text(TOPMETAL1_TEXT, "PLUS", 110, 3)
    return layout
