"""The optional guard ring's report block shared by ``mos_array``, ``diff_pair``
and ``esd_device`` (issue #8952).

Each of the three generators composes its own automatically-sized tap ring
behind ``add_guard_ring`` and reports it through one private helper,
:func:`klayout_tools.gen_ring_ports._optional_guard_ring_report` -- the
``TAP_<side>``/``GAP_<side>`` ports and the ring-gap notes. These tests pin
that shared block through the public ``generate()`` envelope, because the
regression risk of sharing it is a change in the order or content of the
public ``ports[]`` and ``drc_hints.notes`` arrays: the ring ports close the
generator's own device ports, the gap note leads ``notes``, each generator
keeps its own ring-disabled note policy, and a ring-less gf180mcu array's
``TAP_PAD<k>`` tie pads keep their place.

PDK resolution runs against a **fabricated** open_pdks-layout install under
``tmp_path`` (mirrors ``test_gen.py``); the ``_isolate`` autouse fixture scrubs
the host search space so the results are hermetic.
"""

import pytest

from klayout_tools import pdk
from klayout_tools.gen import generate
from klayout_tools.gen_base import RING_SIDE_DIRECTIONS
from klayout_tools.gen_layer_params import GUARD_RING_DEFAULT_WIDTH_UM, PDK_ROLE_LAYERS

GENERATORS = ("mos_array", "diff_pair", "esd_device")

#: ``(variant, PDK family, strap-window width a 1.0 um opening leaves)``: the
#: window is the opening inset by the deck's minimum same-layer metal spacing
#: -- 0.17 um on sky130's li1, 0.23 um on gf180mcu's met1.
DECKS = [("sky130A", "sky130", 0.66), ("gf180mcuD", "gf180mcu", 0.54)]

#: A 1.0 um opening centred on the ring's north side: the side's midpoint tap
#: falls inside it, so ``TAP_N`` is the port the ``GAP_N`` marker replaces.
GAP_N = {"ring_gap_side": "N", "ring_gap_um": 1.0}

GAP_NOTE = (
    "the ring carries a 1.0um routing opening on its 'N' side "
    "(params.ring_gap_side) -- it is a connected C-shaped conductor rather than "
    "a closed loop, so substrate isolation is interrupted there in exchange for "
    "letting a route reach the enclosed devices through the reported GAP_N position"
)
NO_RING_GAP_NOTE = (
    "params.ring_gap_side is 'N' but no ring is drawn -- no opening was cut"
)
#: Each generator's own note when its ring is opted out of. ``mos_array``'s
#: ring defaults to off, so it stays quiet (issue #1493).
RINGLESS_NOTE = {
    "mos_array": None,
    "diff_pair": (
        "no guard ring drawn (params.add_guard_ring is false) -- isolation from "
        "adjacent structures is the caller's responsibility"
    ),
    "esd_device": (
        "no tap ring drawn (params.add_guard_ring is false) -- substrate "
        "isolation from adjacent structures is the caller's responsibility"
    ),
}
RING_NOTES = (GAP_NOTE, NO_RING_GAP_NOTE) + tuple(
    note for note in RINGLESS_NOTE.values() if note
)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Scrub PDK env vars and empty the host search space -- see test_gen.py."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def both_pdk_root(tmp_path):
    """Fabricate open_pdks variant directories for the PDK resolver."""
    root = tmp_path / "pdk_install"
    for variant, _, _ in DECKS:
        (root / variant / "libs.tech").mkdir(parents=True)
    return root


def _generate(tmp_path, root, generator, params, variant="sky130A"):
    return generate(
        {
            "generator": generator,
            "pdk": {"variant": variant, "root": str(root)},
            "params": params,
            "options": {"output": str(tmp_path / f"{generator}.gds")},
        }
    )


def _ring_ports(report):
    """The ``TAP_<side>``/``GAP_<side>`` ports in report order -- never the
    ``TAP_PAD<k>`` tie pads a ring-less gf180mcu array draws instead."""
    return [
        port
        for port in report["ports"]
        if port["name"].startswith(("TAP_", "GAP_"))
        and not port["name"].startswith("TAP_PAD")
    ]


def _ring_notes(report):
    """The notes the ring report contributes, in report order."""
    return [note for note in report["drc_hints"]["notes"] if note in RING_NOTES]


def _metal_layer(family):
    layer, datatype = PDK_ROLE_LAYERS[family]["metal"]
    return {"layer": layer, "datatype": datatype, "name": None}


def _unplaced(port):
    """A ring port with its placement taken out: drops ``x_um``/``y_um`` and
    reduces a gap marker's ``strap_window_um`` box to its size."""
    unplaced = {
        key: value for key, value in port.items() if key not in ("x_um", "y_um")
    }
    if "strap_window_um" in port:
        box = port["strap_window_um"]
        unplaced["strap_window_um"] = (
            round(box["x1"] - box["x0"], 6),
            round(box["y1"] - box["y0"], 6),
        )
    return unplaced


def _device_names(report):
    """Every port name that is neither a ring port nor a tie pad."""
    return [
        port["name"]
        for port in report["ports"]
        if not port["name"].startswith(("TAP_", "GAP_"))
    ]


@pytest.mark.parametrize("generator", GENERATORS)
@pytest.mark.parametrize(("variant", "family", "window_um"), DECKS)
def test_closed_ring_ports_close_the_port_list(
    tmp_path, both_pdk_root, generator, variant, family, window_um
):
    """A drawn ring reports one ``TAP_<side>`` per side after the generator's
    own device ports -- on the metal role, at the ring's width, with the
    side's outward direction -- and no ring note fires."""
    report = _generate(
        tmp_path, both_pdk_root, generator, {"add_guard_ring": True}, variant
    )
    ring = _ring_ports(report)
    assert [port["name"] for port in ring] == ["TAP_N", "TAP_S", "TAP_E", "TAP_W"]
    assert ring == report["ports"][-4:]
    for port in ring:
        assert port["net"] is None
        assert port["layer"] == _metal_layer(family)
        assert port["width_um"] == GUARD_RING_DEFAULT_WIDTH_UM
        assert port["direction_deg"] == RING_SIDE_DIRECTIONS[port["name"][4:]]
        assert "strap_window_um" not in port
    assert _ring_notes(report) == []


@pytest.mark.parametrize("generator", GENERATORS)
@pytest.mark.parametrize(("variant", "family", "window_um"), DECKS)
def test_ring_opening_replaces_its_tap_port_and_leads_the_notes(
    tmp_path, both_pdk_root, generator, variant, family, window_um
):
    """An opening drops the ``TAP_<side>`` port of the side it cuts, appends
    the ``GAP_<side>`` marker after the surviving taps and puts the gap note
    first in ``notes``."""
    report = _generate(
        tmp_path, both_pdk_root, generator, {"add_guard_ring": True, **GAP_N}, variant
    )
    ring = _ring_ports(report)
    assert [port["name"] for port in ring] == ["TAP_S", "TAP_E", "TAP_W", "GAP_N"]
    assert ring == report["ports"][-4:]
    gap = ring[-1]
    assert gap["net"] is None
    assert gap["layer"] == _metal_layer(family)
    assert gap["width_um"] == 1.0
    assert gap["direction_deg"] == RING_SIDE_DIRECTIONS["N"]
    box = gap["strap_window_um"]
    assert box["x1"] - box["x0"] == pytest.approx(window_um)
    assert box["y1"] - box["y0"] == pytest.approx(GUARD_RING_DEFAULT_WIDTH_UM)
    assert report["drc_hints"]["notes"][:1] == [GAP_NOTE]
    assert _ring_notes(report) == [GAP_NOTE]


@pytest.mark.parametrize("generator", GENERATORS)
@pytest.mark.parametrize("gap", [{}, GAP_N], ids=["no-opening", "opening"])
def test_ring_opted_out_reports_no_ring_ports_and_leads_with_its_own_notes(
    tmp_path, both_pdk_root, generator, gap
):
    """``add_guard_ring=False`` reports no ring port. ``mos_array`` stays
    quiet unless an opening was asked for; ``diff_pair`` and ``esd_device``
    add their own ring-disabled note after the opening note."""
    report = _generate(
        tmp_path, both_pdk_root, generator, {"add_guard_ring": False, **gap}
    )
    assert _ring_ports(report) == []
    expected = ([NO_RING_GAP_NOTE] if gap else []) + (
        [RINGLESS_NOTE[generator]] if RINGLESS_NOTE[generator] else []
    )
    assert report["drc_hints"]["notes"][: len(expected)] == expected
    assert _ring_notes(report) == expected


@pytest.mark.parametrize("gap", [{}, GAP_N], ids=["closed", "opening"])
def test_ring_block_is_the_same_for_every_generator(tmp_path, both_pdk_root, gap):
    """Apart from where the ring encloses each generator's own devices, the
    three report one block: the same ports (names, nets, layers, widths,
    directions and strap-window size) and the same notes."""
    blocks = {}
    notes = {}
    for generator in GENERATORS:
        report = _generate(
            tmp_path, both_pdk_root, generator, {"add_guard_ring": True, **gap}
        )
        blocks[generator] = [_unplaced(port) for port in _ring_ports(report)]
        notes[generator] = _ring_notes(report)
    assert blocks["mos_array"] == blocks["diff_pair"] == blocks["esd_device"]
    assert notes["mos_array"] == notes["diff_pair"] == notes["esd_device"]


@pytest.mark.parametrize("generator", ["mos_array", "diff_pair"])
def test_gf180mcu_tie_pads_hold_the_ring_ports_place_when_the_ring_is_off(
    tmp_path, both_pdk_root, generator
):
    """A ring-less gf180mcu array draws contacted ``TAP_PAD<k>`` tie pads
    instead of a ring (#4143). In drawn order they follow the device ports,
    exactly where a drawn ring's ports go, and never appear alongside them."""
    ringless = _generate(
        tmp_path, both_pdk_root, generator, {"add_guard_ring": False}, "gf180mcuD"
    )
    ringed = _generate(
        tmp_path, both_pdk_root, generator, {"add_guard_ring": True}, "gf180mcuD"
    )
    pads = [port for port in ringless["ports"] if port["name"].startswith("TAP_PAD")]
    assert [port["name"] for port in pads] == [
        "TAP_PAD0",
        "TAP_PAD1",
        "TAP_PAD2",
        "TAP_PAD3",
    ]
    assert pads == ringless["ports"][-4:]
    assert _ring_ports(ringless) == []
    assert not [port for port in ringed["ports"] if port["name"].startswith("TAP_PAD")]
    assert _ring_ports(ringed) == ringed["ports"][-4:]
    assert _device_names(ringless) == _device_names(ringed)
