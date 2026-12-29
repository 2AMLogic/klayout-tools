"""Routed-block fixtures drawn to each library's real tap geometry (issue #11813).

Each fixture is one row of two cells inside a die area: the cell that draws the
library's ties and one that draws transistor diffusion of the *other* class in
both regions (without it a tie's ``tap_requires``/``tap_excludes`` removes
nothing, and ``klt erc`` rightly skips the tie as degenerate). Coordinates are
database units read from the cited GDS; a rectangle stands for the part of a
polygon that matters to the tie.

- gf180mcu: ``filltie`` + ``inv_1`` of ``gf180mcu_fd_sc_mcu7t5v0`` and of
  ``gf180mcu_fd_sc_mcu9t5v0`` (1 nm dbu, open_pdks f6eeac7d).
- IHP: ``sg13g2_inv_1`` (IHP-Open-PDK v0.3.0; ``sg13cmos5l_inv_1`` at v.0.4.0
  has the same boxes), 1 nm dbu. It draws its own ties, and no nSD.
- ASAP7: ``TAPCELL_ASAP7_75t_R`` + ``INVx1_ASAP7_75t_R`` (lambdapdk v0.2.17
  ``asap7sc7p5t_28_R``), 0.25 nm dbu.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import klayout.db as kdb

Box = tuple[int, int, int, int]
Layer = tuple[int, int]


@dataclass(frozen=True)
class Side:
    """One tie's drawn pieces, and how to redraw its tap as the other class."""

    diffusion: Box
    contacts: tuple[Box, ...]
    #: Boxes added to (IHP: nothing to remove) or replacing the tap's implant.
    implant: tuple[Layer, Box] | None
    foreign_implant: tuple[Layer, Box] | None
    label_at: tuple[int, int]


@dataclass(frozen=True)
class Cells:
    dbu: float
    label_layer: Layer
    diffusion_layer: Layer
    contact_layer: Layer
    die: tuple[Layer, Box]
    #: Everything that is neither a tap, its contact, nor its implant.
    fixed: tuple[tuple[Layer, Box], ...]
    nwell_tap: Side
    substrate_tap: Side

    def write(
        self,
        path: Path,
        *,
        labels: dict[str, tuple[str, ...]],
        omit: tuple[str, str] | None = None,
        foreign: str | None = None,
    ) -> None:
        """``omit`` is ``(tie, "diffusion"|"contacts")``; ``foreign`` names the
        tie whose tap is redrawn under the other class's implant."""
        layout = kdb.Layout()
        layout.dbu = self.dbu
        top = layout.create_cell("TOP")

        def box(layer: Layer, coords: Box) -> None:
            top.shapes(layout.layer(*layer)).insert(kdb.Box(*coords))

        box(*self.die)
        for layer, coords in self.fixed:
            box(layer, coords)
        for tie, side in (
            ("nwell_tap", self.nwell_tap),
            ("substrate_tap", self.substrate_tap),
        ):
            implant = side.foreign_implant if foreign == tie else side.implant
            if implant is not None:
                box(*implant)
            if omit != (tie, "diffusion"):
                box(self.diffusion_layer, side.diffusion)
            if omit != (tie, "contacts"):
                for contact in side.contacts:
                    box(self.contact_layer, contact)
            for index, name in enumerate(labels[tie]):
                x, y = side.label_at
                top.shapes(layout.layer(*self.label_layer)).insert(
                    kdb.Text(name, x + index * 20, y)
                )
        layout.write(str(path))


_COMP, _NWELL, _PPLUS, _NPLUS, _CONTACT, _METAL1, _POLY = (
    (22, 0),
    (21, 0),
    (31, 0),
    (32, 0),
    (33, 0),
    (34, 0),
    (30, 0),
)


def _gf180mcu(
    *,
    nwell: Box,
    nplus: Box,
    pplus: Box,
    nmos: Box,
    pmos: Box,
    gate: Box,
    gate_contact: Box,
    pin: Box,
    metal1: tuple[Box, ...],
    well_tap: Side,
    substrate_tap: Side,
) -> Cells:
    """``filltie`` at x=0 with ``inv_1`` at x=1120; arguments are placed boxes."""
    return Cells(
        dbu=0.001,
        label_layer=(34, 10),
        diffusion_layer=_COMP,
        contact_layer=_CONTACT,
        die=((0, 0), (-5000, -5000, 9000, 11000)),
        fixed=(
            # One n-well over both cells' upper halves.
            (_NWELL, nwell),
            # inv_1: n+ NMOS and p+ PMOS diffusion, gate, pin and rails.
            (_NPLUS, nplus),
            (_PPLUS, pplus),
            (_COMP, nmos),
            (_COMP, pmos),
            (_POLY, gate),
            (_CONTACT, gate_contact),
            (_METAL1, pin),
            *((_METAL1, shape) for shape in metal1),
        ),
        nwell_tap=well_tap,
        substrate_tap=substrate_tap,
    )


def _gf180mcu_tap(
    diffusion: Box,
    contacts: tuple[Box, ...],
    implant: Box,
    *,
    own: Layer,
    other: Layer,
    label_at: tuple[int, int],
) -> Side:
    return Side(diffusion, contacts, (own, implant), (other, implant), label_at)


GF180MCU_7T = _gf180mcu(
    nwell=(-430, 1760, 3790, 4350),
    nplus=(920, -200, 3560, 1760),
    pplus=(1320, 1760, 3560, 4120),
    nmos=(1300, 340, 2780, 1160),
    pmos=(1400, 2360, 2780, 3580),
    gate=(1740, 120, 2340, 3800),
    gate_contact=(1910, 1420, 2130, 1640),
    pin=(1830, 1200, 2155, 2200),
    # Both rails across the row, then filltie's stubs down to its contacts.
    metal1=(
        (0, -300, 3360, 300),
        (0, 3620, 3360, 4220),
        (0, -300, 1120, 1185),
        (0, 1930, 1120, 4220),
    ),
    well_tap=_gf180mcu_tap(
        (360, 1920, 760, 3560),
        ((450, 1990, 670, 2210), (450, 2630, 670, 2850), (450, 3270, 670, 3490)),
        (200, 1760, 920, 3720),
        own=_NPLUS,
        other=_PPLUS,
        label_at=(570, 3920),
    ),
    substrate_tap=_gf180mcu_tap(
        (280, 280, 840, 1280),
        ((450, 400, 670, 620), (450, 905, 670, 1125)),
        (200, 200, 920, 1360),
        own=_PPLUS,
        other=_NPLUS,
        label_at=(570, 0),
    ),
)

GF180MCU_9T = _gf180mcu(
    nwell=(-430, 2265, 3790, 5470),
    nplus=(920, -200, 3560, 2265),
    pplus=(1320, 2265, 3560, 5240),
    nmos=(1300, 345, 2780, 1665),
    pmos=(1400, 2865, 2780, 4695),
    gate=(1740, 125, 2340, 4915),
    gate_contact=(1910, 1835, 2130, 2055),
    pin=(1830, 1210, 2190, 2530),
    metal1=(
        (0, -450, 3360, 450),
        (0, 4590, 3360, 5490),
        (0, -450, 1120, 1910),
        (0, 2340, 1120, 5490),
    ),
    well_tap=_gf180mcu_tap(
        (360, 2425, 720, 3855),
        ((430, 2495, 650, 2715), (430, 2965, 650, 3185), (430, 3435, 650, 3655)),
        (200, 2265, 880, 4015),
        own=_NPLUS,
        other=_PPLUS,
        label_at=(560, 5040),
    ),
    substrate_tap=_gf180mcu_tap(
        (360, 410, 720, 1785),
        ((430, 555, 650, 775), (430, 1025, 650, 1245), (430, 1495, 650, 1715)),
        (200, 250, 880, 1865),
        own=_PPLUS,
        other=_NPLUS,
        label_at=(560, 0),
    ),
)


_ACTIV, _GATPOLY, _CONT, _M1, _PSD, _IHP_NWELL = (
    (1, 0),
    (5, 0),
    (6, 0),
    (8, 0),
    (14, 0),
    (31, 0),
)

IHP = Cells(
    dbu=0.001,
    label_layer=(8, 25),
    diffusion_layer=_ACTIV,
    contact_layer=_CONT,
    die=((189, 4), (-5000, -5000, 7000, 9000)),
    fixed=(
        (_IHP_NWELL, (-240, 1750, 1680, 4170)),
        # pSD over the PMOS (in the well); the NMOS and the n-well tap have none.
        (_PSD, (-70, 1760, 1510, 3600)),
        (_ACTIV, (310, 590, 1120, 1330)),
        (_ACTIV, (310, 2075, 1120, 3195)),
        (_GATPOLY, (310, 410, 470, 3375)),
        (_CONT, (395, 1605, 555, 1765)),
        (_M1, (310, 1520, 625, 1850)),
        (_M1, (0, -220, 1440, 220)),
        (_M1, (0, 3560, 1440, 4000)),
    ),
    nwell_tap=Side(
        diffusion=(0, 3630, 1440, 3930),
        contacts=((160, 3700, 320, 3860), (640, 3700, 800, 3860)),
        implant=None,
        foreign_implant=(_PSD, (-70, 3600, 1510, 3960)),
        label_at=(705, 3780),
    ),
    substrate_tap=Side(
        diffusion=(0, -150, 1440, 150),
        contacts=((160, -80, 320, 80), (640, -80, 800, 80)),
        implant=(_PSD, (-70, -180, 1510, 180)),
        foreign_implant=None,
        label_at=(720, -20),
    ),
)


_ACTIVE, _WELL, _GATE, _NSELECT, _PSELECT, _LISD, _V0, _AM1, _SDT = (
    (11, 0),
    (1, 0),
    (7, 0),
    (12, 0),
    (13, 0),
    (17, 0),
    (18, 0),
    (19, 0),
    (88, 0),
)

ASAP7 = Cells(
    dbu=0.00025,
    label_layer=(19, 251),
    diffusion_layer=_ACTIVE,
    contact_layer=_SDT,
    die=((100, 0), (-2000, -2000, 3000, 3000)),
    fixed=(
        (_WELL, (0, 540, 1080, 1080)),
        # INVx1 (at x=432): NMOS under Nselect below, PMOS under Pselect above.
        (_NSELECT, (432, 0, 1080, 540)),
        (_PSELECT, (432, 540, 1080, 1080)),
        (_ACTIVE, (616, 108, 896, 432)),
        (_ACTIVE, (616, 648, 896, 972)),
        # TAPCELL: LISD from each tap to under its rail, V0 up to M1.
        (_LISD, (168, 0, 264, 432)),
        (_LISD, (168, 648, 264, 1080)),
        (_V0, (180, -36, 252, 36)),
        (_V0, (180, 1044, 252, 1116)),
        (_AM1, (0, -36, 1080, 36)),
        (_AM1, (0, 1044, 1080, 1116)),
    ),
    nwell_tap=Side(
        diffusion=(184, 648, 248, 972),
        contacts=((168, 648, 264, 972),),
        implant=(_NSELECT, (0, 540, 432, 1080)),
        foreign_implant=(_PSELECT, (0, 540, 432, 1080)),
        label_at=(84, 1084),
    ),
    substrate_tap=Side(
        diffusion=(184, 108, 248, 432),
        contacts=((168, 108, 264, 432),),
        implant=(_PSELECT, (0, 0, 432, 540)),
        foreign_implant=(_NSELECT, (0, 0, 432, 540)),
        label_at=(160, 8),
    ),
)
