"""Guards for the ``device_correspondence[]`` contract ``docs/cli/lvs.md``
states (issue #10999): which pairs have a row, what an engine that records no
pairing reports, and the order of the rows. The behaviour arrived with issue
#10568; these are the tests that fail if it changes. Lives beside
``test_lvs_device_correspondence.py`` to respect the file-size ratchet.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import klayout.db as kdb
import pytest

import test_lvs as lvs_tests
import test_lvs_device_correspondence as base
from helpers import lvs_runset_fixtures as fx
from klayout_tools import lvs_klayout_compare
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_device_correspondence import build_device_correspondence
from klayout_tools.lvs_device_identity import device_name

tmp_path = base.tmp_path  # pytest collects the fixture by module-level name

#: One MOS whose card name carries a backslash.
_BACKSLASH_CARD = ".subckt top d g s b\nM$x\\y d g s b nfet W=2u L=0.15u\n.ends\n"
_UNSORTED_LAYOUT = """
.subckt leafa d g s b
M9 d g s b nfet W=2u L=0.15u
R1 d s 1k
.ends
.subckt leafb d g s b
M1 d g s b nfet W=2u L=0.15u
.ends
.subckt top a y vgnd
X2 a y vgnd vgnd leafb
X1 y a vgnd vgnd leafa
.ends
"""
_UNSORTED_REFERENCE = """
.subckt leafa d g s b
MA d g s b nfet W=2u L=0.15u
RA d s 1k
.ends
.subckt leafb d g s b
MB d g s b nfet W=2u L=0.15u
.ends
.subckt top a y vgnd
X2 a y vgnd vgnd leafb
X1 y a vgnd vgnd leafa
.ends
"""


def _one_mos(width: str) -> str:
    return f".subckt top d g s b\nM1 d g s b nfet W={width} L=0.15u\n.ends\n"


def _key(side: dict[str, Any]) -> tuple[str, str, str]:
    return (side["circuit"], side["name"], side["class"])


def _device_key(device: Any) -> tuple[str, str, str]:
    return (device.circuit().name, device_name(device), device.device_class().name)


def _findings(report: dict[str, Any], category: str) -> list[dict[str, Any]]:
    return [m for m in report["mismatches"] if m["category"] == category]


def test_a_pair_with_a_differing_parameter_has_no_row(tmp_path):
    """One device on each side and no fold, so the W difference alone keeps
    the pair out: a ``device.property`` error, none matched, no row."""
    report = base._run(tmp_path, _one_mos("2u"), _one_mos("3u"))

    assert report["status"] == "mismatch"
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 0}
    (finding,) = _findings(report, "device.property")
    assert finding["property"] == {"name": "w_um", "layout": 2.0, "reference": 3.0}
    assert report["device_correspondence"] == []


def test_a_pair_within_parameter_tolerance_has_a_row(tmp_path):
    """The exception: the difference is absorbed, so the pair is listed and
    counted as matched, beside its ``device.parameter_tolerated`` warning."""
    report = base._run(
        tmp_path, _one_mos("2u"), _one_mos("2.01u"), {"parameter_tolerance": 0.01}
    )

    assert report["status"] == "match"
    assert report["counts"]["devices"]["matched"] == 1
    assert [m["category"] for m in report["mismatches"]] == [
        "device.parameter_tolerated"
    ]
    (row,) = report["device_correspondence"]
    assert base._instances(row["reference"]) == base._instances(row["layout"]) == ["M1"]


def test_a_timed_out_compare_reports_no_pair(tmp_path):
    """``[]`` beside ``matched: 0`` on a design that would match: the compare
    recorded nothing, which is not the same as no device matching."""
    report = base._run(
        tmp_path, _one_mos("2u"), _one_mos("2u"), {"compare_timeout_s": 1e-9}
    )

    assert report["status"] == "inconclusive"
    assert [m["category"] for m in report["mismatches"]] == ["compare.timeout"]
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 0}
    assert report["device_correspondence"] == []


def test_a_backslash_in_a_card_name_is_dropped(tmp_path):
    """KLayout's reader drops it, so no name of the member spells it."""
    report = base._run(tmp_path, _BACKSLASH_CARD, _one_mos("2u"))

    assert report["status"] == "match"
    (row,) = report["device_correspondence"]
    (member,) = row["layout"]["members"]
    assert (row["layout"]["name"], member["name"]) == ("$XY", "$XY")
    assert member["source"] == {"circuit": "TOP", "device": "$XY", "instance": "M$XY"}


@pytest.mark.parametrize(
    "engine",
    [pytest.param("netgen", marks=lvs_tests._SKIP_NO_NETGEN), "klayout-runset"],
)
def test_an_engine_that_records_no_pairing_reports_null(tmp_path, monkeypatch, engine):
    """``null``, never ``[]``, although the compare matched devices."""
    if engine == "netgen":
        netlist = tmp_path / "inv.spice"
        netlist.write_text(lvs_tests._INVERTER_SPICE)
        report = run_lvs(
            json.dumps(
                {
                    "engine": "netgen",
                    "layout": {"netlist": str(netlist), "top": "inv"},
                    "reference": {"netlist": str(netlist), "top": "inv"},
                }
            )
        )
    else:
        fx.install_fake_klayout(monkeypatch, tmp_path)
        report = run_lvs(fx.request(tmp_path, 1))

    assert report["engine"] == engine
    assert report["status"] == "match"
    assert report["counts"]["devices"]["matched"] > 0
    assert "device_correspondence" in report
    assert report["device_correspondence"] is None


def test_rows_are_sorted_by_reference_then_layout_on_circuit_name_and_class():
    """A stand-in for the logger hands the pairs over in the order the
    comparer happened to find them. Two share a reference device, which a
    real compare never does, so that the layout half of the key decides."""
    netlist = kdb.Netlist()
    circuits: dict[str, kdb.Circuit] = {}
    for name in ("LEAFB", "LEAFA"):
        circuit = kdb.Circuit()
        circuit.name = name
        netlist.add(circuit)
        circuits[name] = circuit
    classes: dict[str, Any] = {}
    for name, make in (
        ("RES", kdb.DeviceClassResistor),
        ("NFET", kdb.DeviceClassMOS4Transistor),
    ):
        device_class = make()
        device_class.name = name
        netlist.add(device_class)
        classes[name] = device_class

    def device(side: tuple[str, str, str]) -> Any:
        circuit, name, class_name = side
        return circuits[circuit].create_device(classes[class_name], name)

    logger = SimpleNamespace(
        device_matches=[
            (device(layout), device(reference))
            for layout, reference in (
                (("LEAFA", "9", "NFET"), ("LEAFA", "A", "NFET")),
                (("LEAFB", "1", "NFET"), ("LEAFB", "B", "NFET")),
                (("LEAFA", "1", "RES"), ("LEAFA", "A", "RES")),
                (("LEAFA", "2", "NFET"), ("LEAFA", "A", "NFET")),
            )
        ]
    )

    assert [
        (_key(row["reference"]), _key(row["layout"]))
        for row in build_device_correspondence(logger)
    ] == [
        (("LEAFA", "A", "NFET"), ("LEAFA", "2", "NFET")),
        (("LEAFA", "A", "NFET"), ("LEAFA", "9", "NFET")),
        (("LEAFA", "A", "RES"), ("LEAFA", "1", "RES")),
        (("LEAFB", "B", "NFET"), ("LEAFB", "1", "NFET")),
    ]


def test_the_report_sorts_pairs_the_comparer_made_out_of_order(tmp_path, monkeypatch):
    """The compare visits ``leafb`` first; the report does not list it first.
    The pairs are read inside the hook: a device the logger holds does not
    outlive the compare."""
    paired: list[tuple[Any, Any]] = []
    build = lvs_klayout_compare.build_device_correspondence

    def recording_build(logger: Any) -> list[dict[str, Any]]:
        paired.extend(
            (_device_key(reference), _device_key(layout))
            for layout, reference in logger.device_matches
        )
        return build(logger)

    monkeypatch.setattr(
        lvs_klayout_compare, "build_device_correspondence", recording_build
    )
    report = base._run(tmp_path, _UNSORTED_LAYOUT, _UNSORTED_REFERENCE)

    assert len(paired) == 3 and paired != sorted(paired), (
        "the fixture no longer pairs out of sorted order"
    )
    assert [
        (_key(row["reference"]), _key(row["layout"]))
        for row in report["device_correspondence"]
    ] == sorted(paired)
