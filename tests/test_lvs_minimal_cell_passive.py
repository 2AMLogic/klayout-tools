"""A wrong passive value on a minimal cell is a named ``device.property``.

Issue #9385. The issue #282 recovery turns a minimal cell's parameter-only
defect into a ``device.property`` entry, but tested "a parameter differs"
against the micron-scale float-noise epsilon. Every farad-scale capacitance
difference reads as equal under that floor, so a wrong capacitor was reported
as the bare unmatched cascade -- pointing at connectivity when the defect was
a number -- while the same shape with an ohm-scale resistor difference was
recovered.

The fixtures and the request helper are shared with ``tests/test_lvs.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools import lvs
from test_lvs import _tolerance_report

_MINIMAL_CAPACITOR_SPICE = """
.SUBCKT net A VSS
C1 A VSS 1.007478e-13
.ENDS net
"""

_MINIMAL_RESISTOR_SPICE = """
.subckt net A B
R1 A B 120000
.ends
"""


@pytest.mark.parametrize(
    ("layout", "reference", "name", "layout_value", "reference_value"),
    [
        (
            _MINIMAL_CAPACITOR_SPICE,
            _MINIMAL_CAPACITOR_SPICE.replace("1.007478e-13", "100f"),
            "c",
            1.007478e-13,
            1e-13,
        ),
        (
            _MINIMAL_CAPACITOR_SPICE,
            _MINIMAL_CAPACITOR_SPICE.replace("1.007478e-13", "90f"),
            "c",
            1.007478e-13,
            9e-14,
        ),
        (
            _MINIMAL_RESISTOR_SPICE,
            _MINIMAL_RESISTOR_SPICE.replace("120000", "121k"),
            "r",
            120000.0,
            121000.0,
        ),
    ],
    ids=["capacitor-0.7pct", "capacitor-10pct", "resistor"],
)
def test_minimal_cell_passive_value_change_reports_device_property(
    tmp_path, layout, reference, name, layout_value, reference_value
):
    """One ``device.property`` error naming the value that differs -- the
    capacitor's farad-scale difference exactly like the resistor's ohm-scale
    one -- and the unmatched cascade it causes is collateral, reported as
    warnings."""
    report = _tolerance_report(tmp_path, layout, reference, top="net")

    assert report["status"] == "mismatch"
    (entry,) = [
        m for m in report["mismatches"] if m["category"] == lvs.CATEGORY_DEVICE_PROPERTY
    ]
    assert entry["severity"] == "error"
    assert entry["side"] == "both"
    assert entry["property"] == {
        "name": name,
        "layout": pytest.approx(layout_value),
        "reference": pytest.approx(reference_value),
    }
    # The parameter entry is the only `error`: the unmatched device pair and
    # the four nets it dragged in are downgraded to warnings.
    assert [m for m in report["mismatches"] if m["severity"] == "error"] == [entry]
    cascade = [
        m["severity"]
        for m in report["mismatches"]
        if m["category"] in (lvs.CATEGORY_DEVICE_UNMATCHED, lvs.CATEGORY_NET_UNMATCHED)
    ]
    assert len(cascade) == 6
    assert set(cascade) == {"warning"}


@pytest.mark.parametrize("layout", [_MINIMAL_CAPACITOR_SPICE, _MINIMAL_RESISTOR_SPICE])
def test_minimal_cell_equal_passives_still_match(tmp_path, layout):
    """Negative control: two passives whose value really is equal pair
    cleanly, so the recovery manufactures nothing."""
    report = _tolerance_report(tmp_path, layout, layout, top="net")

    assert report["status"] == "match"
    assert "device.property" not in report["category_counts"]
    assert not [m for m in report["mismatches"] if m["severity"] == "error"]


def test_minimal_cell_passive_property_never_names_float_noise(tmp_path):
    """The recovery's difference test is exact, but a parameter is *named*
    only beyond relative float noise: here the secondary ``A`` differs by one
    ULP beside the real capacitance difference, and only ``c`` is reported.
    A bare ``!=`` would raise the round-trip noise to an error."""
    report = _tolerance_report(
        tmp_path,
        _MINIMAL_CAPACITOR_SPICE.replace(
            "1.007478e-13", "1.007478e-13 A=2.1000000000000005"
        ),
        _MINIMAL_CAPACITOR_SPICE.replace("1.007478e-13", "100f A=2.1"),
        top="net",
    )

    assert report["status"] == "mismatch"
    named = [
        m["property"]["name"]
        for m in report["mismatches"]
        if m["category"] == lvs.CATEGORY_DEVICE_PROPERTY
    ]
    assert named == ["c"]


def test_minimal_cell_rewired_capacitor_is_not_a_parameter_defect(tmp_path):
    """Negative control for the recovery itself, on the passive shape: a
    genuine connectivity defect (the capacitor moved from ``VSS`` to
    ``VDD``) with no value change is never recovered into a parameter
    finding, and no unmatched entry is downgraded to a warning."""
    layout = ".SUBCKT net A VSS VDD\nC1 A VSS 100f\n.ENDS net\n"
    report = _tolerance_report(
        tmp_path, layout, layout.replace("C1 A VSS", "C1 A VDD"), top="net"
    )

    assert report["status"] == "mismatch"
    assert "device.property" not in report["category_counts"]
    assert any(m["severity"] == "error" for m in report["mismatches"])
    cascade = [
        m
        for m in report["mismatches"]
        if m["category"] in (lvs.CATEGORY_DEVICE_UNMATCHED, lvs.CATEGORY_NET_UNMATCHED)
    ]
    assert all(m["severity"] == "error" for m in cascade)


def test_minimal_cell_capacitor_tolerance_still_recovers_the_pair(tmp_path):
    """``options.parameter_tolerance`` is unchanged: the issue's own fourth
    measurement, where the snap-and-recompare path already used the exact
    test (issue #2946) and reached ``match``."""
    report = _tolerance_report(
        tmp_path,
        _MINIMAL_CAPACITOR_SPICE,
        _MINIMAL_CAPACITOR_SPICE.replace("1.007478e-13", "100f"),
        tolerance=0.01,
        top="net",
    )

    assert report["status"] == "match"
    assert report["category_counts"][lvs.CATEGORY_DEVICE_PARAMETER_TOLERATED] == 1
    assert "device.property" not in report["category_counts"]
    assert "device.unmatched" not in report["category_counts"]
