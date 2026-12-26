"""``options.parameter_tolerance`` against *secondary* device parameters
(issue #11239).

``kdb.NetlistComparer`` compares a device pair's *primary* parameters only,
but the snap-and-recompare behind ``options.parameter_tolerance``
(:func:`klayout_tools.lvs_mismatch_tolerance._tolerated_device_pair`) treated
every differing parameter as a candidate and let any out-of-tolerance one veto
the pair's snap. A secondary parameter a reference card never states reads
``0`` against the layout's measured value -- a relative delta of ``1.0`` that
no tolerance absorbs -- so an inline extraction whose ``M`` card omitted
``AS``/``AD``/``PS``/``PD`` reported a false ``mismatch`` on a ``W`` well
inside the tolerance.

The MOS cases run inline extraction over a one-transistor sky130 GDS, the
issue's own shape. It extracts ``W=1.0``, ``L=0.4``, ``AS=AD=0.8`` and
``PS=PD=3.6``, and -- its NMOS body sitting on a ``vsubs`` net of its own --
it is a minimal cell (issue #282): the comparer pairs no device, so the pair
reaches the tolerance through the degraded ``device.unmatched``/
``net.unmatched`` recovery rather than through a
``match_devices_with_different_parameters`` event. The plain-element inverter
covers that clean-pairing route, and the resistor covers the rule on a class
whose secondary parameters are its geometry (``L``/``W``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import lvs
from klayout_tools.lvs import run_lvs

#: The issue's request: 0.1%, so a 0.04% width delta is inside it and every
#: zero-vs-nonzero or plainly wrong value below is outside.
TOLERANCE = 0.001

#: A card stating every junction parameter the extraction measures.
_MEASURED_JUNCTION = "AS=0.8P AD=0.8P PS=3.6U PD=3.6U"

_BARE_CARD = "M0 D G Q vsubs nfet W=1.0004U L=0.4U"


def _one_transistor_gds(path: Path) -> str:
    """Write the issue's one-transistor sky130 cell: an NMOS with its source
    tied to the body contact (``Q``) and labels ``D``/``G``/``Q`` on metal
    1."""
    import klayout.db as kdb

    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    boxes = {
        (65, 20): [(0, 0, 2000, 1000)],
        (93, 44): [(-100, -100, 2100, 1100)],
        (66, 20): [(800, -200, 1200, 1200)],
        (66, 44): [
            (100, 300, 300, 700),
            (1700, 300, 1900, 700),
            (900, 1050, 1100, 1150),
        ],
        (67, 20): [
            (0, 200, 400, 800),
            (1600, 200, 2000, 800),
            (850, 1000, 1150, 1200),
        ],
    }
    for (layer, datatype), shapes in boxes.items():
        for x1, y1, x2, y2 in shapes:
            top.shapes(layout.layer(layer, datatype)).insert(kdb.Box(x1, y1, x2, y2))
    for text, x, y in (("Q", 200, 500), ("D", 1800, 500), ("G", 1000, 1100)):
        top.shapes(layout.layer(67, 5)).insert(kdb.Text(text, kdb.Trans(x, y)))
    layout.write(str(path))
    return str(path)


def _run(tmp_path: Path, request: dict) -> dict:
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))
    return run_lvs(str(request_path))


def _inline_report(tmp_path: Path, card: str, **options) -> dict:
    """Inline extraction of the one-transistor GDS against a one-device
    reference, with ``options.parameter_tolerance`` and ``options``."""
    reference = tmp_path / "ref.spice"
    reference.write_text(f".subckt TOP D G Q vsubs\n{card}\n.ends\n")
    return _run(
        tmp_path,
        {
            "layout": {
                "file": _one_transistor_gds(tmp_path / "one.gds"),
                "deck": "sky130",
                "top": "TOP",
            },
            "reference": {"netlist": str(reference), "top": "TOP"},
            "options": {"parameter_tolerance": TOLERANCE, **options},
        },
    )


def _netlist_report(
    tmp_path: Path, layout_text: str, reference_text: str, top: str, **options
) -> dict:
    """A plain-element two-netlist compare, same options."""
    layout_path = tmp_path / "layout.spice"
    layout_path.write_text(layout_text)
    reference_path = tmp_path / "ref.spice"
    reference_path.write_text(reference_text)
    return _run(
        tmp_path,
        {
            "layout": {"netlist": str(layout_path), "top": top},
            "reference": {"netlist": str(reference_path), "top": top},
            "options": {"parameter_tolerance": TOLERANCE, **options},
        },
    )


def _tolerated(report: dict) -> dict[str, dict]:
    """``{<parameter>: <property>}`` for every ``device.parameter_tolerated``
    entry -- the parameters the snap actually absorbed."""
    return {
        entry["property"]["name"]: entry["property"]
        for entry in report["mismatches"]
        if entry["category"] == lvs.CATEGORY_DEVICE_PARAMETER_TOLERATED
    }


def _mos_coverage(report: dict) -> dict:
    return next(
        entry
        for entry in report["device_parameter_coverage"]
        if entry["class"].lower() == "nfet"
    )


# --------------------------------------------------------------------------- #
# MOS, inline extraction (the issue's shape): the degraded-pairing route
# --------------------------------------------------------------------------- #


def test_bare_card_width_inside_tolerance_matches(tmp_path):
    """The symptom: a reference card that omits ``AS``/``AD``/``PS``/``PD``
    reads ``0`` for all four against the measured values. The engine never
    compares them, so none may veto the snap -- ``W`` is inside the tolerance
    and the verdict is ``match``."""
    report = _inline_report(tmp_path, _BARE_CARD)

    assert report["status"] == "match"
    assert "device.property" not in report["category_counts"]
    # The collateral cascade the degraded pair produced is gone too: the
    # second compare pairs everything.
    assert "device.unmatched" not in report["category_counts"]
    assert "net.unmatched" not in report["category_counts"]
    tolerated = _tolerated(report)
    assert tolerated["w_um"]["layout"] == pytest.approx(1.0)
    assert tolerated["w_um"]["reference"] == pytest.approx(1.0004)
    # What the snap did not look at is still on record: a MOS class gets no
    # `device.geometry_not_compared` warning, only this block.
    coverage = _mos_coverage(report)
    assert coverage["compared"] == ["L", "W"]
    assert {item["parameter"] for item in coverage["not_compared"]} == {
        "AS",
        "AD",
        "PS",
        "PD",
    }
    assert {item["reason"] for item in coverage["not_compared"]} == {"secondary"}


def test_bare_card_width_outside_tolerance_still_mismatches(tmp_path):
    """Negative control: a primary parameter outside the tolerance is the
    veto the all-or-nothing rule exists for, bare card or not."""
    report = _inline_report(tmp_path, _BARE_CARD.replace("W=1.0004U", "W=1.08U"))

    assert report["status"] == "mismatch"
    assert report["category_counts"]["device.property"] == 1
    assert not _tolerated(report)


def test_stated_wrong_secondary_neither_vetoes_nor_is_disclosed(tmp_path):
    """A *stated* secondary value far outside the tolerance is not compared
    by the engine either, so it neither vetoes the ``W`` snap nor reads as
    tolerated: the flag decides, not "the reference is ``0``"."""
    wrong = "AS=2P AD=2P PS=6U PD=6U"
    report = _inline_report(tmp_path, f"{_BARE_CARD} {wrong}")

    assert report["status"] == "match"
    assert "device.property" not in report["category_counts"]
    tolerated = _tolerated(report)
    assert "w_um" in tolerated
    assert {"as", "ad", "ps", "pd"}.isdisjoint(tolerated)


def test_secondary_inside_tolerance_is_still_snapped_and_disclosed(tmp_path):
    """Unchanged half of the rule: a secondary parameter that *does* differ
    inside the tolerance is still snapped and disclosed as before."""
    stated = "AS=0.8004P AD=0.7996P PS=3.6U PD=3.6U"
    report = _inline_report(tmp_path, f"{_BARE_CARD} {stated}")

    assert report["status"] == "match"
    tolerated = _tolerated(report)
    assert {"w_um", "as", "ad"} <= set(tolerated)
    assert tolerated["as"]["layout"] == pytest.approx(0.8)
    assert tolerated["as"]["reference"] == pytest.approx(0.8004)


def test_secondary_promoted_by_compare_parameters_keeps_its_veto(tmp_path):
    """``options.compare_parameters`` makes a named parameter primary again,
    so the engine compares it and it regains its veto: a bare card's
    unstated ``AS`` (``0`` against the measured ``0.8``) now mismatches."""
    report = _inline_report(
        tmp_path, _BARE_CARD, compare_parameters={"nfet": ["W", "L", "AS"]}
    )

    # In the class's own declaration order, not the option's.
    assert _mos_coverage(report)["compared"] == ["L", "W", "AS"]
    assert report["status"] == "mismatch"
    assert not _tolerated(report)


def test_compare_parameters_scoped_to_the_primary_parameters_still_matches(tmp_path):
    """The issue's documented workaround keeps working: scoping the class to
    its primary parameters never reaches the secondary ones at all."""
    report = _inline_report(
        tmp_path, _BARE_CARD, compare_parameters={"nfet": ["W", "L"]}
    )

    assert report["status"] == "match"
    assert "w_um" in _tolerated(report)


# --------------------------------------------------------------------------- #
# MOS, clean pairing: the comparer itself pairs the devices
# --------------------------------------------------------------------------- #


_INVERTER_LAYOUT = """
.subckt inv A Y VPWR VGND
M1 Y A VGND VGND nfet W=0.65U L=0.15U
M2 Y A VPWR VPWR pfet W=1.0U L=0.15U
.ends
"""


def test_clean_pairing_route_agrees_with_the_degraded_one(tmp_path):
    """The same rule on the route the inverter has enough structure for:
    ``NetlistComparer`` pairs ``M2`` itself and reports differing
    parameters. The secondary ``AS`` on the reference card used to veto the
    snap there exactly as it did on the minimal cell."""
    reference = _INVERTER_LAYOUT.replace(
        "M2 Y A VPWR VPWR pfet W=1.0U L=0.15U",
        "M2 Y A VPWR VPWR pfet W=1.0009U L=0.15U AS=2P",
    )
    report = _netlist_report(tmp_path, _INVERTER_LAYOUT, reference, "inv")

    assert report["status"] == "match"
    assert "device.property" not in report["category_counts"]
    assert set(_tolerated(report)) == {"w_um"}


# --------------------------------------------------------------------------- #
# Resistor: secondary parameters are the geometry
# --------------------------------------------------------------------------- #

_RESISTOR_LAYOUT = ".subckt res_block A B\nR1 A B 1000 L=48.2U W=1U\n.ends\n"

#: `R` 0.04% off (inside the tolerance); the secondary `L`/`W` far outside
#: it, so either one alone used to veto the resistance snap.
_RESISTOR_REFERENCE = ".subckt res_block A B\nR1 A B 1000.4 L=60U W=10U\n.ends\n"


def _geometry_warning(report: dict) -> dict:
    (entry,) = [
        entry
        for entry in report["mismatches"]
        if entry["category"] == lvs.CATEGORY_DEVICE_GEOMETRY_NOT_COMPARED
    ]
    return entry


def test_resistor_secondary_geometry_does_not_veto_a_resistance_snap(tmp_path):
    """`R` inside the tolerance snaps although the secondary `L`/`W` differ
    by far more than it -- and the report still says, through
    ``device.geometry_not_compared``, that neither was verified."""
    report = _netlist_report(
        tmp_path, _RESISTOR_LAYOUT, _RESISTOR_REFERENCE, "res_block"
    )

    assert report["status"] == "match"
    assert "device.property" not in report["category_counts"]
    assert list(_tolerated(report)) == ["r"]
    assert _tolerated(report)["r"]["layout"] == pytest.approx(1000.0)
    assert _tolerated(report)["r"]["reference"] == pytest.approx(1000.4)
    warning = _geometry_warning(report)
    assert warning["severity"] == "warning"
    assert warning["device"]["class"] == "RES"
    assert warning["details"]["compared_parameters"] == ["R"]
    assert warning["details"]["not_compared_parameters"] == ["A", "L", "P", "W"]
    (coverage,) = report["device_parameter_coverage"]
    assert coverage["compared"] == ["R"]
    assert {item["parameter"] for item in coverage["not_compared"]} == {
        "A",
        "L",
        "P",
        "W",
    }


def test_resistor_resistance_outside_tolerance_still_mismatches(tmp_path):
    """The primary parameter keeps its veto on a resistor too."""
    report = _netlist_report(
        tmp_path,
        _RESISTOR_LAYOUT,
        _RESISTOR_REFERENCE.replace("1000.4", "1010"),
        "res_block",
    )

    assert report["status"] == "mismatch"
    assert not _tolerated(report)


def test_resistor_promoted_secondary_geometry_keeps_its_veto(tmp_path):
    """Naming `L` in ``options.compare_parameters`` makes it primary, so an
    out-of-tolerance `L` vetoes the `R` snap again."""
    report = _netlist_report(
        tmp_path,
        _RESISTOR_LAYOUT,
        _RESISTOR_REFERENCE,
        "res_block",
        compare_parameters={"RES": ["R", "L"]},
    )

    assert report["status"] == "mismatch"
    assert not _tolerated(report)
