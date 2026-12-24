"""An invented FinFET process for the deck-module tests (issue #11060).

No PDK: the layers are the issue's reproducer's (fin 110/0, active 111/0,
gate 112/0, gate cut 113/0, p-implant 114/0, n-well 115/0, threshold marker
116/0, contact 117/0, metal1 118/0 with its labels on 118/1), the device
geometry is ``tests/test_asap7_finfet.py``'s synthetic FinFET at the same
true scale, and the deck is written as a **deck module** -- a Python file
defining ``EXTRACTION_DECK`` in the built-in decks' own form -- so the tests
run it through the pip engine exactly as a user would.
"""

from __future__ import annotations

import klayout.db as kdb

DBU = 0.00025
FIN, ACTIVE, GATE, GCUT = (110, 0), (111, 0), (112, 0), (113, 0)
PSEL, NWELL, VT, CONTACT, M1 = (114, 0), (115, 0), (116, 0), (117, 0), (118, 0)
M1_LABEL = (118, 1)
NSEL, LISD, LIG, SDT = (119, 0), (120, 0), (121, 0), (122, 0)
NWELL_LABEL, GATE_LABEL = (115, 1), (112, 1)

#: The deck module's source: the roles ``decks/asap7.py`` declares, on the
#: invented process's layers, with its own device class names.
DECK_SOURCE = f'''"""An invented FinFET process, in the built-in decks' own form."""
from klayout_tools.decks import FinFETExtractionDeck, FinFETFlavour

EXTRACTION_DECK = FinFETExtractionDeck(
    active={ACTIVE!r},
    poly={GATE!r},
    nwell={NWELL!r},
    contact={CONTACT!r},
    metals=({M1!r},),
    vias=(),
    metal_labels=({M1_LABEL!r},),
    well_label={NWELL_LABEL!r},
    poly_label={GATE_LABEL!r},
    nfet_class="nfin",
    pfet_class="pfin",
    substrate_net="vsub",
    fin={FIN!r},
    gate_cut={GCUT!r},
    nselect={NSEL!r},
    pselect={PSEL!r},
    lisd={LISD!r},
    lig={LIG!r},
    vt_flavours=(
        FinFETFlavour(
            name="lvt", marker={VT!r}, nfet_class="nfin_lvt", pfet_class="pfin_lvt"
        ),
    ),
    nominal_dbu_um={DBU!r},
    gate_lengths_um=(0.020,),
    lig_lisd_connected=True,
    sd_contact={SDT!r},
)
'''

#: A reference schematic for :func:`draw_finfet_inverter`, as a CDL writes
#: it: one card per device, ``nfin`` exact.
INVERTER_REFERENCE = """\
.SUBCKT INV A Y VPWR VSS VB
M0 Y A VSS vsub nfin w=81n l=20n nfin=3
M1 Y A VPWR VB pfin w=81n l=20n nfin=3
.ENDS INV
"""


class _Canvas:
    def __init__(self) -> None:
        self.layout = kdb.Layout()
        self.layout.dbu = DBU
        self.top = self.layout.create_cell("INV")

    def box(self, layer: tuple[int, int], left: int, bottom: int, right: int, top: int):
        self.top.shapes(self.layout.layer(*layer)).insert(
            kdb.Box(left, bottom, right, top)
        )

    def text(self, layer: tuple[int, int], string: str, x: int, y: int):
        self.top.shapes(self.layout.layer(*layer)).insert(
            kdb.Text(string, kdb.Trans(x, y))
        )


def _finfet(c: _Canvas, *, polarity: str, dy: int, source: str) -> None:
    """One 3-fin, 1-finger FinFET at ``tests/test_asap7_finfet.py``'s true
    scale, shifted up by ``dy``; its drain is ``Y``, its gate ``A``, its
    source ``source``."""
    y1 = 432
    c.box(ACTIVE, 184, dy + 108, 464, dy + y1)
    for k in range(5):
        c.box(FIN, 0, dy + 40 + 108 * k, 764, dy + 68 + 108 * k)
    c.box(NSEL if polarity == "n" else PSEL, 0, dy - 300, 764, dy + 932)
    if polarity == "p":
        c.box(NWELL, 0, dy - 300, 764, dy + 932)
        c.text(NWELL_LABEL, "VB", 10, dy + 832)
    c.box(GATE, 284, dy - 20, 364, dy + y1 + 160)
    for j in range(2):
        cx = 168 + 216 * j
        c.box(SDT, cx, dy + 108, cx + 96, dy + y1)
        if j % 2 == 0:
            c.box(LISD, cx, dy - 150, cx + 96, dy + y1)
        else:
            c.box(LISD, cx, dy + 108, cx + 96, dy + y1)
            c.box(CONTACT, cx + 12, dy + 352, cx + 84, dy + 424)
            c.box(M1, cx + 12, dy + 352, cx + 84, dy + 832)
    c.box(LISD, 168, dy - 150, 480, dy - 100)
    c.box(CONTACT, 180, dy - 150, 252, dy - 100)
    c.box(M1, 170, dy - 160, 262, dy - 90)
    c.text(M1_LABEL, source, 200, dy - 120)
    c.box(M1, 168, dy + 762, 480, dy + 832)


def _gate_landing(c: _Canvas, dy: int) -> None:
    """Extend a device's gate bar clear of the active and land ``M1`` on it
    through ``LIG`` and a contact, as the local interconnect does."""
    c.box(GATE, 60, dy + 512, 284, dy + 592)
    c.box(LIG, 70, dy + 520, 130, dy + 584)
    c.box(CONTACT, 80, dy + 530, 120, dy + 574)


def draw_finfet_inverter() -> kdb.Layout:
    """An inverter of the invented process in cell ``INV``: an nFET at the
    bottom, a pFET 1000 dbu above it, drains joined and gates joined on
    ``M1``, every net labelled on ``M1`` (``A``, ``Y``, ``VPWR``, ``VSS``) and
    the well labelled ``VB``."""
    c = _Canvas()
    _finfet(c, polarity="n", dy=0, source="VSS")
    _finfet(c, polarity="p", dy=1000, source="VPWR")
    _gate_landing(c, 0)
    _gate_landing(c, 1000)
    c.box(M1, 70, 520, 130, 1584)
    c.text(M1_LABEL, "A", 100, 1000)
    c.box(M1, 440, 762, 560, 1832)
    c.text(M1_LABEL, "Y", 530, 1300)
    return c.layout
