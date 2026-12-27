"""Well, substrate, junction and device-via connectivity behind
``klt lef-abstract --antenna`` (issue #11330)."""

import pytest

from helpers.lef_antenna_fixtures import (
    DIFF,
    LI1,
    LICON1,
    MCON,
    MET1,
    MET2,
    POLY,
    VIA,
    _Block,
    _descriptor,
    _pin,
    _run,
)
from test_lef_abstract_antenna_gf180 import (
    COMP,
    CONTACT,
    METALS,
    NPLUS,
    NWELL,
    PPLUS,
    _entry,
    _gate_block,
    _gf180_install,
)

TAP, SKY_NWELL, DNWELL, PWELL_RES, RERAM = (
    (65, 44),
    (64, 20),
    (64, 18),
    (64, 13),
    (201, 20),
)
GF_DNWELL, LVPWELL, RES_MK, ISOSUB = (12, 0), (204, 0), (110, 5), (23, 5)


def _pad(block, layer, x0, x1):
    """A contacted 1 um tall island of ``layer`` under a met1 pad."""
    block.add(layer, (x0, 0.2, x1, 1.2))
    for wire in (LICON1, LI1, MCON):
        block.add(wire, (x0 + 0.4, 0.4, x0 + 0.57, 0.57))
    block.add(MET1, (x0, 0.2, x1, 1.2))


def _sky130_gate(block, under=DIFF):
    """A 0.3 * 0.8 um gate wired to the met1 pad at x = 0.2 .. 1.2."""
    block.add(under, (0.2, 3.0, 1.8, 3.8))
    block.add(POLY, (0.8, 2.2, 1.1, 4.2))
    for wire in (LICON1, LI1, MCON):
        block.add(wire, (0.87, 2.3, 1.04, 2.47))
    block.add(MET1, (0.8, 1.0, 1.1, 2.5))


def _left_right(tmp_path, monkeypatch, block, right_x=3.5, **install):
    report, _ = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(
            {"name": "LEFT", "layer": list(MET1), "x": 0.4, "y": 0.8},
            {"name": "RIGHT", "layer": list(MET1), "x": right_x, "y": 0.8},
        ),
        **install,
    )
    return _pin(report, "LEFT")["antenna"], _pin(report, "RIGHT")["antenna"]


def test_tap_abutting_a_drain_does_not_wire_them(tmp_path, monkeypatch):
    block = _Block()
    _sky130_gate(block)
    _pad(block, TAP, 0.2, 1.2)
    _pad(block, DIFF, 1.4, 2.4)
    block.add(DIFF, (1.2, 0.2, 1.4, 1.2))  # the drain reaches the tap's edge
    left, right = _left_right(tmp_path, monkeypatch, block, right_x=2.0)
    assert (left["gate_area_um2"], left["diff_area_um2"]) == (0.24, 0.0)
    assert (right["gate_area_um2"], right["diff_area_um2"]) == (0.0, 1.2)


def test_varactor_gate_over_tap_counts(tmp_path, monkeypatch):
    block = _Block()
    _sky130_gate(block, under=TAP)
    block.add(SKY_NWELL, (0.0, 2.8, 2.0, 4.0))
    block.add(MET1, (0.2, 0.2, 1.2, 1.2))
    report, _ = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor({"name": "G", "layer": list(MET1), "x": 0.4, "y": 0.8}),
    )
    assert _pin(report, "G")["antenna"]["gate_area_um2"] == 0.24


_BOTH = (0.0, 0.0, 4.2, 1.4)
_APART = [(SKY_NWELL, (0.0, 0.0, 1.4, 1.4)), (SKY_NWELL, (2.8, 0.0, 4.2, 1.4))]


@pytest.mark.parametrize(
    "bodies,joined",
    [
        ([], True),  # the common substrate
        (_APART, False),
        ([*_APART, (DNWELL, _BOTH)], True),  # one deep N-well
        ([(DNWELL, _BOTH)], True),  # one isolated P-well
        ([(DNWELL, (0.0, 0.0, 1.4, 1.4))], False),  # isolated vs substrate
        ([(DNWELL, _BOTH), (PWELL_RES, (1.8, 0.0, 2.4, 1.4))], False),  # resistor
    ],
)
def test_sky130_pickups_join_through_their_body(tmp_path, monkeypatch, bodies, joined):
    block = _Block()
    _sky130_gate(block)
    _pad(block, TAP, 0.2, 1.2)
    _pad(block, TAP, 3.0, 4.0)
    for layer, rect in bodies:
        block.add(layer, rect)
    left, right = _left_right(tmp_path, monkeypatch, block)
    assert left["gate_area_um2"] == 0.24
    assert right["gate_area_um2"] == (0.24 if joined else 0.0)
    assert (left["diff_area_um2"], right["diff_area_um2"]) == (0.0, 0.0)


@pytest.mark.parametrize(
    "variant,marked,gate",
    [("sky130B", True, 0.0), ("sky130B", False, 0.24), ("sky130A", True, 0.24)],
)
def test_reram_via_is_not_a_wire(tmp_path, monkeypatch, variant, marked, gate):
    block = _Block()
    _sky130_gate(block)
    block.add(MET1, (0.2, 0.2, 1.2, 1.2))
    block.add(MET2, (0.2, 0.2, 1.2, 1.2))
    block.add(VIA, (0.4, 0.4, 0.55, 0.55))
    if marked:
        block.add(RERAM, (0.3, 0.3, 0.7, 0.7))
    report, _ = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(
            {"name": "BOT", "layer": list(MET1), "x": 0.9, "y": 0.8},
            {"name": "TOP", "layer": list(MET2), "x": 0.9, "y": 0.8},
        ),
        variant=variant,
    )
    assert _pin(report, "BOT")["antenna"]["gate_area_um2"] == 0.24
    assert _pin(report, "TOP")["antenna"]["gate_area_um2"] == gate


def _gf180_pad(block, x, doping):
    block.add(COMP, (x, 0.0, x + 1.0, 1.0))
    if doping is not None:
        block.add(doping, (x, 0.0, x + 1.0, 1.0))
    block.add(CONTACT, (x + 0.2, 0.2, x + 0.4, 0.4))
    block.add(METALS[0], (x, 0.0, x + 1.0, 1.0))


@pytest.mark.parametrize(
    "doping,in_well,diff",
    [
        (PPLUS, False, 0.0),  # substrate pickup
        (NPLUS, True, 0.0),  # well pickup
        (NPLUS, False, 1.0),  # n+ junction
        (PPLUS, True, 1.0),  # p+ junction
    ],
)
def test_gf180_only_junctions_earn_diffusion_area(
    tmp_path, monkeypatch, doping, in_well, diff
):
    block = _gate_block()
    block.add(METALS[0], (0.5, 0.0, 2.0, 1.0))
    _gf180_pad(block, 2.0, doping)
    if in_well:
        block.add(NWELL, (1.8, -0.2, 3.2, 1.2))
    report, _ = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(_entry("IN", 0.5, 0.5)),
        **_gf180_install("gf180mcuA"),
    )
    pin = _pin(report, "IN")["antenna"]
    assert pin["gate_area_um2"] == pytest.approx(0.65)
    assert pin["diff_area_um2"] == pytest.approx(diff)


_WELL = [(NWELL, (1.8, -0.2, 5.2, 1.2))]
_DEEP = (GF_DNWELL, (1.8, -0.2, 5.2, 1.2))


@pytest.mark.parametrize(
    "dopings,bodies,joined",
    [
        ((NPLUS, NPLUS), _WELL, True),
        ((NPLUS, NPLUS), [*_WELL, (RES_MK, (3.2, -0.4, 3.8, 1.4))], False),
        ((PPLUS, PPLUS), [], True),
        ((PPLUS, PPLUS), [(ISOSUB, (1.8, -0.2, 3.2, 1.2))], False),
        ((PPLUS, PPLUS), [_DEEP, (LVPWELL, (1.9, -0.1, 5.1, 1.1))], True),
        ((PPLUS, PPLUS), [_DEEP, (LVPWELL, (1.9, -0.1, 3.1, 1.1))], False),
    ],
    ids=["well", "well-resistor", "substrate", "isosub", "lvpwell", "split"],
)
def test_gf180_pickups_join_through_their_body(
    tmp_path, monkeypatch, dopings, bodies, joined
):
    block = _gate_block()
    block.add(METALS[0], (0.5, 0.0, 2.0, 1.0))
    for x, doping in zip((2.0, 4.0), dopings, strict=True):
        _gf180_pad(block, x, doping)
    for layer, rect in bodies:
        block.add(layer, rect)
    report, _ = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(_entry("RA", 0.5, 0.5), _entry("RB", 4.5, 0.5)),
        **_gf180_install("gf180mcuA"),
    )
    ra, rb = (_pin(report, name)["antenna"] for name in ("RA", "RB"))
    assert ra["gate_area_um2"] == pytest.approx(0.65)
    assert rb["gate_area_um2"] == pytest.approx(0.65 if joined else 0.0)
    if not joined:
        assert rb["partial_metal_area_um2"] == []


def test_gf180_abutting_implants_do_not_wire_one_comp(tmp_path, monkeypatch):
    block = _gate_block()
    block.add(METALS[0], (0.5, 0.0, 2.0, 1.0))
    _gf180_pad(block, 2.0, PPLUS)
    _gf180_pad(block, 3.2, NPLUS)
    block.add(COMP, (3.0, 0.0, 3.2, 1.0))
    block.add(NPLUS, (3.0, 0.0, 3.2, 1.0))  # N+ drain against the P+ tap
    report, _ = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(_entry("IN", 0.5, 0.5), _entry("D", 3.7, 0.5)),
        **_gf180_install("gf180mcuA"),
    )
    drain = _pin(report, "D")["antenna"]
    assert drain["gate_area_um2"] == 0.0
    assert drain["diff_area_um2"] == pytest.approx(1.2)
