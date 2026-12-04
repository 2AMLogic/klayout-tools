"""Synthesized gf180mcu drain-extended LDMOS layouts (issue #4570), shared by
the extraction tests and the native-LVS cross-check. Geometry follows the
PDK's own ``mos_derivations.lvs`` (``ngate_ldmos``/``nd_ldmos``/``ns_ldmos`` and
the ``pgate_ldmos`` mirror): the drain marker (``MVSD`` 210/0 for the NMOS,
``MVPSD`` 11/39 for the PMOS) overlaps the drain end of the poly gate."""

from __future__ import annotations

import klayout.db as kdb

_DBU_UM = 0.001


def _box(x0: float, y0: float, x1: float, y1: float) -> kdb.Box:
    return kdb.Box(*(round(v / _DBU_UM) for v in (x0, y0, x1, y1)))


def _draw_pmos_body_tie(
    top: kdb.Cell,
    layout: kdb.Layout,
    *,
    nwell_tie: bool,
    body_contact: bool,
) -> None:
    """DNWELL plus an N+ tie ring segment labelled ``B`` (#4570, #8896)."""

    def draw(layer: int, datatype: int, box: kdb.Box) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(box)

    draw(31, 0, _box(-0.6, -0.6, 3.7, 1.7))  # Pplus
    draw(12, 0, _box(-1.5, -1.2, 4.2, 2.2))  # DNWELL
    if nwell_tie:
        draw(21, 0, _box(-1.4, -0.1, -0.5, 1.1))
    draw(32, 0, _box(-1.35, 0.05, -0.55, 0.95))
    draw(22, 0, _box(-1.3, 0.1, -0.6, 0.9))
    if body_contact:
        draw(33, 0, _box(-1.1, 0.4, -0.9, 0.6))
    draw(34, 0, _box(-1.2, 0.3, -0.8, 0.7))
    top.shapes(layout.layer(34, 10)).insert(
        kdb.Text("B", kdb.Trans(round(-1.0 / _DBU_UM), round(0.5 / _DBU_UM)))
    )


def make_ldmos_layout(
    kind: str,
    *,
    mirrored: bool = False,
    drain_marker: bool = True,
    ldmos_xtor: bool = True,
    nwell_tie: bool = True,
    body_contact: bool = True,
) -> kdb.Layout:
    """One LDMOS (``kind`` ``"n"`` or ``"p"``), gate L=0.5um, W=1um, source
    on the left and drain (marker-covered) on the right, or mirrored.

    Pins are labelled ``S``/``D``/``G`` (and ``B`` for the PMOS well tie).
    ``nwell_tie=False`` omits the auxiliary ``Nwell`` (21/0) polygon so the
    PMOS body connects through the native ``ntap_dw`` diffusion (#8896).
    """
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer: int, datatype: int, box: kdb.Box) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer: int, datatype: int, text: str, x: float, y: float) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(round(x / _DBU_UM), round(y / _DBU_UM)))
        )

    def mx(x0: float, x1: float) -> tuple[float, float]:
        return (3.0 - x1, 3.0 - x0) if mirrored else (x0, x1)

    if kind == "n":
        draw(32, 0, _box(-0.5, -0.5, 3.5, 1.5))  # Nplus
    else:
        _draw_pmos_body_tie(top, layout, nwell_tie=nwell_tie, body_contact=body_contact)
    draw(22, 0, _box(0, 0, 3, 1))  # Comp
    draw(30, 0, _box(*mx(0.8, 1.6)[:1], -0.2, mx(0.8, 1.6)[1], 1.2))  # Poly2
    draw(55, 0, _box(-0.8, -0.8, 3.8, 1.8))  # Dualgate
    if ldmos_xtor:
        draw(226, 0, _box(-0.6, -0.6, 3.6, 1.6))  # LDMOS_XTOR
    if drain_marker:
        x0, x1 = mx(1.3, 3.4)
        draw(
            210 if kind == "n" else 11,
            0 if kind == "n" else 39,
            _box(x0, -0.4, x1, 1.4),
        )

    s0, s1 = mx(0.1, 0.3)
    d0, d1 = mx(2.7, 2.9)
    draw(33, 0, _box(s0, 0.3, s1, 0.7))
    draw(33, 0, _box(d0, 0.3, d1, 0.7))
    ps0, ps1 = mx(0.0, 0.4)
    pd0, pd1 = mx(2.6, 3.0)
    draw(34, 0, _box(ps0, 0.2, ps1, 0.8))
    draw(34, 0, _box(pd0, 0.2, pd1, 0.8))
    label(34, 10, "S", (ps0 + ps1) / 2, 0.5)
    label(34, 10, "D", (pd0 + pd1) / 2, 0.5)
    draw(
        33,
        0,
        _box(0.9 if not mirrored else 1.9, 1.0, 1.1 if not mirrored else 2.1, 1.2),
    )
    gx = 1.0 if not mirrored else 2.0
    draw(34, 0, _box(gx - 0.15, 0.95, gx + 0.15, 1.25))
    label(34, 10, "G", gx, 1.1)
    return layout


def _frame(outer: tuple[int, int, int, int], inner: tuple[int, int, int, int]):
    return kdb.Region(kdb.Box(*outer)) - kdb.Region(kdb.Box(*inner))


def make_standalone_ldpmos_pcell_layout(*, ring_contacts: bool = True) -> kdb.Layout:
    """Flattened open_pdks ``f6eeac7`` KLayout API ``pfet_10v0_asym`` cell at
    ``W = 40 um, L = 0.6 um`` with ``B`` on Metal1 at ``(2.55 um, 0)`` (#8896).

    Draws the two-finger shared-drain PFET in ``DNWELL`` with its native inner
    N+ tap ring and outer P+ guard ring, no ``Nwell`` (21/0) polygon and no
    inside-well resistor. ``ring_contacts=False`` omits only the contact cuts
    crossing the inner N+ ring while keeping Metal1 and its ``B`` label.
    """
    layout = kdb.Layout()
    layout.dbu = _DBU_UM
    top = layout.create_cell("TOP")

    def insert(layer: tuple[int, int], shape: kdb.Box | kdb.Region) -> None:
        top.shapes(layout.layer(*layer)).insert(shape)

    insert((11, 39), kdb.Box(-870, -20800, 870, 20800))  # MVPSD
    insert((12, 0), kdb.Box(-3330, -22820, 3330, 22820))  # DNWELL
    insert((55, 0), kdb.Box(-6690, -26180, 6690, 26180))  # Dualgate
    insert((226, 0), kdb.Box(-6690, -26180, 6690, 26180))  # LDMOS_XTOR
    inner_ring = _frame((-2670, -22160, 2670, 22160), (-2310, -21800, 2310, 21800))
    outer_ring = _frame((-6190, -25680, 6190, 25680), (-5830, -25320, 5830, 25320))
    for comp in (
        inner_ring,
        outer_ring,
        kdb.Box(-110, -20000, 110, 20000),
        kdb.Box(-1910, -20000, -470, 20000),
        kdb.Box(470, -20000, 1910, 20000),
    ):
        insert((22, 0), comp)
    insert((30, 0), kdb.Box(-1470, -20400, -270, 21400))  # Poly2 gates
    insert((30, 0), kdb.Box(270, -20400, 1470, 21400))
    insert((31, 0), kdb.Box(-2070, -20230, 2070, 20230))  # Pplus
    insert((31, 0), _frame((-6350, -25840, 6350, 25840), (-5670, -25160, 5670, 25160)))
    insert((32, 0), _frame((-2830, -22320, 2830, 22320), (-2150, -21640, 2150, 21640)))
    for metal in (
        inner_ring,
        outer_ring,
        kdb.Box(-1470, 21020, -270, 21400),
        kdb.Box(270, 21020, 1470, 21400),
        kdb.Box(-190, -20000, 190, 20000),
        kdb.Box(-1910, -20000, -1530, 20000),
        kdb.Box(1530, -20000, 1910, 20000),
    ):
        insert((34, 0), metal)
    contacts = [
        kdb.Box(-980, 21100, -760, 21320),
        kdb.Box(760, 21100, 980, 21320),
        kdb.Box(-110, -110, 110, 110),
        kdb.Box(-1830, -110, -1610, 110),
        kdb.Box(1610, -110, 1830, 110),
        kdb.Box(5900, -110, 6120, 110),
    ]
    if ring_contacts:
        contacts += [kdb.Box(-2600, -110, -2380, 110), kdb.Box(2380, -110, 2600, 110)]
    for cut in contacts:
        insert((33, 0), cut)
    top.shapes(layout.layer(34, 10)).insert(kdb.Text("B", kdb.Trans(2550, 0)))
    return layout
