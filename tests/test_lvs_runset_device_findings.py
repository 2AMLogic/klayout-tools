"""Device-pair diagnostics from the KLayout runset cross-reference (#7856,
#10564)."""

from functools import partial
from unittest.mock import Mock

import klayout.db as kdb
import pytest

from helpers import lvs_runset_fixtures as fx
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_runset_findings import (
    _classify,
    _device_findings,
    _pair_counts,
)

#: Two NMOS in series on one gate. M2's longer channel tells the two apart,
#: so every net of M1 is fixed by connectivity whatever M1's width is.
SPICE_SERIES = (
    ".subckt TOP\n"
    "M1 mid g n1 sub NMOS L=0.2u W=0.4u\n"
    "M2 n3 g mid sub NMOS L=0.4u W=0.4u\n"
    ".ends\n"
)

INVERTER = (
    ".SUBCKT INV A Y VDD VSS\n"
    "M1 Y A VDD VDD {pmos} W={width}u L=0.13u\n"
    "M2 Y A VSS VSS NMOS W=0.74u L=0.13u\n"
    ".ENDS\n"
)


def _tolerate_width(relative, *netlists):
    """What a runset's ``tolerance(class, "W", relative: ...)`` sets up: W
    compares within ``relative``, L exactly."""
    mos = kdb.DeviceClassMOS4Transistor
    for netlist in netlists:
        for cls in netlist.each_device_class():
            cls.equal_parameters = kdb.EqualDeviceParameters(
                mos.PARAM_W, 0.0, relative
            ) + kdb.EqualDeviceParameters(mos.PARAM_L)


def _series_report(tmp_path, m1_width):
    request = fx.request(
        tmp_path, 2, spice=SPICE_SERIES.replace("W=0.4u", f"W={m1_width}", 1)
    )
    # Redraw the fixture's two separate transistors as the series pair.
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell("TOP")
    act, poly, bulk = ly.layer(1, 0), ly.layer(2, 0), ly.layer(9, 0)
    top.shapes(bulk).insert(kdb.Box(-1000, -1000, 4000, 2000))
    top.shapes(act).insert(kdb.Box(0, 0, 2600, 400))
    top.shapes(poly).insert(kdb.Box(400, -100, 600, 500))
    top.shapes(poly).insert(kdb.Box(1400, -100, 1800, 500))
    top.shapes(poly).insert(kdb.Box(400, 500, 1800, 700))
    ly.write(str(tmp_path / "l.gds"))
    return run_lvs(request)


def _inverter_xref(tmp_path, width, pmos="PMOS"):
    """Compare the 1.12 um inverter against one whose M1 differs. The
    cross-reference does not own the netlists, so they are returned too."""
    netlists = []
    for side, card in (("layout", ("PMOS", "1.12")), ("reference", (pmos, width))):
        path = tmp_path / f"{side}.sp"
        path.write_text(INVERTER.format(pmos=card[0], width=card[1]))
        netlist = kdb.Netlist()
        netlist.read(str(path), kdb.NetlistSpiceReader())
        netlists.append(netlist)
    _tolerate_width(0.01, *netlists)
    xref = kdb.NetlistCrossReference()
    kdb.NetlistComparer().compare(*netlists, xref)
    return xref, netlists


def test_shorted_gate_with_equal_dimensions_reports_connectivity(tmp_path, monkeypatch):
    fx.install_fake_klayout(monkeypatch, tmp_path)
    # Connect gate to drain in the reference only. The fixture extracts the
    # transistor from GDS, compares it, writes a real .lvsdb and reads it back.
    shorted = fx.SPICE_ONE.replace("M1 c b a d", "M1 c c a d")
    report = run_lvs(fx.request(tmp_path, 1, spice=shorted))

    assert report["status"] == "mismatch"
    assert report["error_count"] == 8
    assert report["category_error_counts"] == {
        "device.connectivity": 1,
        "net.unmatched": 7,
    }
    (finding,) = (
        m for m in report["mismatches"] if m["category"] == "device.connectivity"
    )
    assert finding["side"] == "both"
    assert "terminal connectivity" in finding["description"]
    assert finding["details"] == {
        "layout_parameters": {"L": 0.2, "W": 0.4},
        "reference_parameters": {"L": 0.2, "W": 0.4},
    }


def test_paired_devices_with_different_primary_parameters_keep_property_finding():
    nl = kdb.Netlist()
    dc = kdb.DeviceClassMOS4Transistor()
    dc.name = "NMOS"
    nl.add(dc)
    circuit = kdb.Circuit()
    nl.add(circuit)
    layout = circuit.create_device(dc, "layout_mos")
    reference = circuit.create_device(dc, "reference_mos")
    layout.set_parameter("W", 1.0)
    reference.set_parameter("W", 2.0)
    pair = Mock()
    pair.first.return_value = layout
    pair.second.return_value = reference
    pair.status.return_value = kdb.NetlistCrossReference.Mismatch
    xref = Mock()
    xref.each_device_pair.return_value = [pair]

    (finding,) = _device_findings(xref, object(), {"layout": "TOP", "reference": "TOP"})
    assert finding["category"] == "device.property"
    assert finding["severity"] == "error"
    assert finding["side"] == "both"
    assert finding["description"] == (
        "devices 'layout_mos' / 'reference_mos' were paired but do not compare equal"
    )
    assert finding["details"] == {
        "layout_parameters": {"L": 0.0, "W": 1.0},
        "reference_parameters": {"L": 0.0, "W": 2.0},
    }


def test_stock_series_pair_matches(tmp_path, monkeypatch):
    fx.install_fake_klayout(monkeypatch, tmp_path)
    report = _series_report(tmp_path, "0.4u")

    assert report["status"] == "match"
    assert report["mismatches"] == []
    assert report["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 2}


def test_wrong_width_on_a_connectivity_paired_device_is_named(tmp_path, monkeypatch):
    """#10564: the layout, a real compare and the .lvsdb read back."""
    fx.install_fake_klayout(monkeypatch, tmp_path)
    report = _series_report(tmp_path, "0.42u")

    assert report["status"] == "mismatch"
    assert report["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 1}
    assert report["category_error_counts"] == {
        "device.property": 1,
        "net.unmatched": 4,
    }
    (finding,) = (m for m in report["mismatches"] if m["category"] == "device.property")
    assert finding["severity"] == "error"
    assert finding["side"] == "both"
    assert finding["device"] == {"layout": "1", "reference": "1", "class": "NMOS"}
    assert finding["description"] == (
        "devices '1' / '1' were paired by connectivity but their parameters "
        "do not compare equal (primary parameter values differ: W)"
    )
    assert finding["details"] == {
        "layout_parameters": {"L": 0.2, "W": 0.4},
        "reference_parameters": {"L": 0.2, "W": pytest.approx(0.42)},
    }


@pytest.mark.parametrize(
    ("m1_width", "status", "matched"),
    [("0.42u", "match", 2), ("0.6u", "mismatch", 1)],
)
def test_device_grade_follows_the_declared_tolerance(
    tmp_path, monkeypatch, m1_width, status, matched
):
    state = fx.install_fake_klayout(monkeypatch, tmp_path)
    state["netlist_options"] = {"configure_netlists": partial(_tolerate_width, 0.1)}
    report = _series_report(tmp_path, m1_width)

    assert report["status"] == status
    assert report["counts"]["devices"]["matched"] == matched
    assert report["category_error_counts"].get("device.property", 0) == 2 - matched


@pytest.mark.parametrize("width", ["1.12", "1.125"])
def test_inverter_width_within_one_percent_is_a_match(tmp_path, width):
    xref, _netlists = _inverter_xref(tmp_path, width)

    assert _pair_counts(xref)["devices"] == {"layout": 2, "reference": 2, "matched": 2}
    assert _classify(xref) == ([], False, False)


def test_inverter_width_beyond_one_percent_reports_property(tmp_path):
    xref, _netlists = _inverter_xref(tmp_path, "1.176")

    assert _pair_counts(xref)["devices"] == {"layout": 2, "reference": 2, "matched": 1}
    mismatches, any_error, not_compared = _classify(xref)
    assert (any_error, not_compared) == (True, False)
    assert sorted(m["category"] for m in mismatches) == [
        "device.property",
        "net.unmatched",
        "net.unmatched",
        "net.unmatched",
    ]
    finding = next(m for m in mismatches if m["category"] == "device.property")
    assert finding["device"] == {"layout": "1", "reference": "1", "class": "PMOS"}
    assert finding["circuit"] == {"layout": "INV", "reference": "INV"}
    assert finding["details"] == {
        "layout_parameters": {"L": 0.13, "W": 1.12},
        "reference_parameters": {"L": 0.13, "W": pytest.approx(1.176)},
    }


def test_inverter_device_class_difference_names_both_classes(tmp_path):
    xref, _netlists = _inverter_xref(tmp_path, "1.12", pmos="PMOS_HV")

    assert _pair_counts(xref)["devices"]["matched"] == 1
    (finding,) = (m for m in _classify(xref)[0] if m["category"].startswith("device."))
    assert finding["category"] == "device.property"
    assert finding["description"] == (
        "devices '1' / '1' were paired by connectivity but their device classes "
        "('PMOS' / 'PMOS_HV') or parameters do not compare equal"
    )
    assert finding["details"] == {
        "layout_parameters": {"L": 0.13, "W": 1.12},
        "reference_parameters": {"L": 0.13, "W": 1.12},
        "layout_class": "PMOS",
        "reference_class": "PMOS_HV",
    }
