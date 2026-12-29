"""Layout and spec fixtures shared by the SG13G2 antenna-diode tests
(``test_erc_antenna_sg13g2*.py``, issue #11761)."""

from __future__ import annotations

import json

import klayout.db as kdb

from klayout_tools.erc import run_erc

DBU = 0.001

ACTIV = (1, 0)
GATPOLY = (5, 0)
CONT = (6, 0)
NSD_BLOCK = (7, 21)
METAL1 = (8, 0)
METAL1_TEXT = (8, 25)
METAL1_RES = (8, 29)
METAL2 = (10, 0)
VIA1 = (19, 0)
PSD = (14, 0)
NWELL = (31, 0)
RECOG_DIODE = (99, 31)


def _um(v: float) -> int:
    return int(round(v / DBU))


def _box(layout, cell, layer, x0, y0, x1, y1) -> None:
    cell.shapes(layout.layer(*layer)).insert(
        kdb.Box.new(_um(x0), _um(y0), _um(x1), _um(y1))
    )


def _label(layout, cell, x, y) -> None:
    cell.shapes(layout.layer(*METAL1_TEXT)).insert(kdb.Text("IN", _um(x), _um(y)))


def _strap_diode_to_plate(
    layout, top, *, gapped: bool, plate: tuple[float, float] = (200.0, 100.0)
) -> None:
    """``Activ`` from the diode to a contact under a ``plate`` um Metal1
    plate; ``gapped`` breaks it between the two contacts."""
    for y0, y1 in [(3, 6), (7, 11)] if gapped else [(3, 11)]:
        _box(layout, top, ACTIV, 5.2, y0, 5.8, y1)
    _box(layout, top, CONT, 5.4, 10.4, 5.56, 10.56)
    _box(layout, top, METAL1, 5, 10, 5 + plate[0], 10 + plate[1])


def _add_bridged_gate(layout, top) -> None:
    """A second 1 um^2 gate on its own 1 um^2 Metal1 pad, joined to the first
    only through Metal2."""
    _box(layout, top, ACTIV, -1, 10, 2, 11)
    _box(layout, top, GATPOLY, 0, 9.8, 1, 13)
    _box(layout, top, CONT, 0.4, 12.4, 0.56, 12.56)
    _box(layout, top, METAL1, 0, 12, 1, 13)
    for y in (2.4, 12.4):
        _box(layout, top, VIA1, 0.4, y, 0.56, y + 0.16)
    _box(layout, top, METAL2, 0.2, 2.2, 0.8, 12.8)


def _extend_bar_to_plate(layout, top) -> None:
    """The Metal1 bar runs on, through a marked Metal1 resistor body (8/29),
    to a 200 x 100 um plate."""
    _box(layout, top, METAL1, 249, 2, 261, 3)
    _box(layout, top, METAL1_RES, 252, 2, 258, 3)
    _box(layout, top, METAL1, 261, 2, 461, 102)


def _layout(
    path,
    *,
    diode: str | None = "connected",
    metal_um2: float = 250.0,
    size: tuple[float, float] = (1.0, 1.0),
    markers: tuple[tuple[int, int], ...] = (RECOG_DIODE,),
    strap_source: bool = False,
    metal2_um2: float = 0.0,
    bridged_gate: bool = False,
    diffusion_strap: str | None = None,
    resistor_to_plate: bool = False,
) -> None:
    """A 1 um^2 transistor gate (3.2 um^2 of poly) on a ``metal_um2`` Metal1
    bar, beside its own contacted -- but unrelated -- source diffusion.

    ``diode`` places a child cell (``size`` um of contacted diffusion under
    ``markers``): ``"connected"`` under the bar, so it adds no metal area;
    ``"isolated"`` 0.2 um above it, carrying the bar's own label; ``"pair"``
    two connected instances; ``None`` not at all. ``strap_source`` wires the
    source diffusion to the gate. ``metal2_um2`` adds a Metal2 bar via'd onto
    the Metal1 one. ``bridged_gate`` adds a second 1 um^2 gate on its own
    1 um^2 Metal1 pad, joined to the first only through Metal2.
    ``diffusion_strap`` runs ``Activ`` from the diode to a contact under a
    separate 200 x 100 um Metal1 plate: ``"joined"`` is one diffusion,
    ``"gapped"`` breaks it between the two contacts, ``"joined_small"``
    shrinks the plate to 2 x 2 um. ``resistor_to_plate``
    is :func:`_extend_bar_to_plate`."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    _box(layout, top, ACTIV, -1, 0, 2, 1)
    _box(layout, top, GATPOLY, 0, -0.2, 1, 3)
    _box(layout, top, CONT, 0.4, 2.4, 0.56, 2.56)
    _box(layout, top, METAL1, 0, 2, metal_um2, 3)
    _label(layout, top, 0.5, 2.5)
    _box(layout, top, CONT, -0.6, 0.4, -0.44, 0.56)
    _box(layout, top, METAL1, -0.8, 0.2, -0.2, 0.8)
    if strap_source:
        # Inside the bar's y-range it adds nothing; the riser adds 0.6 * 1.2.
        _box(layout, top, METAL1, -0.8, 0.8, -0.2, 2)
        _box(layout, top, METAL1, -0.8, 2, 0, 3)
    if metal2_um2:
        _box(layout, top, VIA1, 0.4, 2.4, 0.56, 2.56)
        _box(layout, top, METAL2, 0, 2, metal2_um2, 3)
    if bridged_gate:
        _add_bridged_gate(layout, top)
    if resistor_to_plate:
        _extend_bar_to_plate(layout, top)
    if diffusion_strap:
        plate = (2.0, 2.0) if diffusion_strap == "joined_small" else (200.0, 100.0)
        _strap_diode_to_plate(
            layout, top, gapped=diffusion_strap == "gapped", plate=plate
        )
    if diode is not None:
        child = layout.create_cell("DIODE")
        w, h = size
        _box(layout, child, ACTIV, 0, 0, w, h)
        _box(layout, child, CONT, 0.1, 0.1, 0.26, 0.26)
        _box(layout, child, METAL1, 0, 0, w, h)
        for marker in markers:
            _box(layout, child, marker, -0.05, -0.05, w + 0.05, h + 0.05)
        if diode == "isolated":
            _label(layout, child, 0.2, 0.2)
        places = {
            "connected": [(5, 2)],
            "isolated": [(5, 3.2)],
            "pair": [(5, 2), (8, 2)],
        }
        for x, y in places[diode]:
            top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(_um(x), _um(y))))
    layout.write(str(path))


def _spec_dict(**extra) -> dict:
    return {
        "stackup": [
            {"name": "GatPoly", "layer": "5/0", "role": "gate", "active_layer": "1/0"},
            {"name": "Metal1", "layer": "8/0", "label_layer": "8/25"},
            {"name": "Metal2", "layer": "10/0"},
        ],
        "vias": [
            {"name": "Cont", "layer": "6/0", "between": ["GatPoly", "Metal1"]},
            {"name": "Via1", "layer": "19/0", "between": ["Metal1", "Metal2"]},
        ],
        **extra,
    }


def _case(tmp_path, *, spec: dict | None = None, pdk="ihp-sg13g2", deck=None, **layout):
    gds, spec_path = tmp_path / "case.gds", tmp_path / "case.json"
    _layout(gds, **layout)
    spec_path.write_text(json.dumps(spec or _spec_dict()))
    return run_erc(str(gds), str(spec_path), pdk=pdk, deck=deck)


def _gate(report) -> dict:
    (gate,) = report["gates"]
    return gate


def _level(report, name="Metal1") -> dict:
    return next(lvl for lvl in _gate(report)["levels"] if lvl["layer"] == name)
