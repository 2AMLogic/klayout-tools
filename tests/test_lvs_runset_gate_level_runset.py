"""Issue #11284: a gate-level Verilog reference through a real runset.

The companion of ``test_lvs_runset_gate_level``: the standalone ``klayout``
runs a real KLayout LVS script over a real stream whose abstract cells carry
pin labels *and supply pins*, kept hierarchical by ``deep`` mode -- the
"runset that preserves named cell instances and their supply pins" the
feature's contract names. ``INV`` and ``NAND2`` are pin-only in the stream
(standard cells abstracted), so neither side of the compare has a device:
the verdict rests on the paired cell instances, and ``power_connectivity``
grades the rails the extracted instances reach. Skipped without ``klayout``.
"""

from __future__ import annotations

import hashlib
import json
import shutil

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from helpers.lvs_runset_fixtures import GATE_LEVEL_PIN_ORDERS
from klayout_tools.lvs import LvsError, check_lvs_report, rerun_lvs_report, run_lvs

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

VERILOG = """module top (a, b, y);
  input a;
  input b;
  output y;
  INV u_inv (.A(a), .Y(n1));
  NAND2 u_nand (.A(n1), .B(b), .Y(y));
endmodule
"""

#: Not gate-level: a behavioural assign the converter refuses loudly.
BEHAVIOURAL = "module top (a, y);\ninput a;\noutput y;\nassign y = ~a;\nendmodule\n"

#: One signal connection changed: the NAND's ``A`` follows the primary input
#: instead of the inverter's output.
VERILOG_CHANGED = VERILOG.replace(".A(n1)", ".A(a)")

PIN_ORDERS = GATE_LEVEL_PIN_ORDERS + ".subckt NAND2 A B Y VPWR VGND\n.ends\n"

#: A runset that keeps the named cells and their pins. ``deep`` preserves the
#: hierarchy; a label on a conductor names the net, and a labelled access
#: that reaches the parent becomes a pin of the cell's circuit.
RUNSET = """source($input, $topcell)
schematic($schematic)
report_lvs($report)
deep
metal = input(68, 0)
pin_labels = labels(68, 5)
connect(metal, metal)
connect(metal, pin_labels)
align
netlist.make_top_level_pins
compare
"""

#: The same runset reading no pin label: the cells keep unnamed pins, so no
#: supply pin is identifiable and the power walk has nothing to grade.
RUNSET_NO_PIN_LABELS = RUNSET.replace("connect(metal, pin_labels)\n", "").replace(
    "pin_labels = labels(68, 5)\n", ""
)

EXPECTED = {"power_connectivity": {"expected_nets": {"vpwr": "VPWR", "vgnd": "VGND"}}}


def _cell(layout, name, pins):
    """An abstract cell: one metal pad per pin, each with its pin label."""
    cell = layout.create_cell(name)
    metal, labels = layout.layer(68, 0), layout.layer(68, 5)
    for i, pin in enumerate(pins):
        x = i * 2000
        cell.shapes(metal).insert(kdb.Box(x, 0, x + 1000, 1000))
        cell.shapes(labels).insert(kdb.Text(pin, kdb.Trans(x + 500, 500)))
    return cell


def _die(layout, wrong_rail):
    """Top wiring: ``a -> INV -> n1 -> NAND2 -> y``, ``b`` to the NAND, and a
    ``VPWR`` and a ``VGND`` rail to every supply pin. ``wrong_rail`` leaves
    the NAND's ``VPWR`` off its rail and on ``VGND`` instead."""
    inv = _cell(layout, "INV", ("A", "Y", "VPWR", "VGND"))
    nand = _cell(layout, "NAND2", ("A", "B", "Y", "VPWR", "VGND"))
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(inv.cell_index(), kdb.Trans()))
    top.insert(kdb.CellInstArray(nand.cell_index(), kdb.Trans(0, 4000)))

    def wire(x1, y1, x2, y2):
        top.shapes(layout.layer(68, 0)).insert(kdb.Box(x1, y1, x2, y2))

    wire(-3000, 0, 500, 1000)  # a to INV.A
    wire(2000, 0, 2100, 3100)  # n1: up from INV.Y ...
    wire(0, 3000, 2100, 3100)  # ... across ...
    wire(0, 3000, 100, 4100)  # ... and down to NAND2.A
    wire(2900, 4000, 3000, 6000)  # b: up from NAND2.B
    wire(1500, 5900, 3000, 6000)
    wire(4900, 4000, 5000, 7000)  # y: up from NAND2.Y
    wire(4900, 6900, 7000, 7000)
    wire(4000, 0, 4100, 3100)  # VPWR: up from INV.VPWR ...
    wire(4000, 3000, 6100, 3100)  # ... across
    wire(6900, 0, 7000, 2100)  # VGND: up from INV.VGND ...
    wire(6900, 2000, 8900, 2100)  # ... across ...
    wire(8800, 2000, 8900, 4100)  # ... and down to NAND2.VGND
    if wrong_rail:
        wire(6000, 4900, 8900, 5100)  # NAND2.VPWR bridged onto the VGND rail
    else:
        wire(6000, 3000, 6100, 4100)  # VPWR: down to NAND2.VPWR
    for name, x, y in (
        ("a", -2500, 500),
        ("b", 2000, 5950),
        ("y", 6000, 6950),
        ("VPWR", 5000, 3050),
        ("VGND", 7900, 2050),
    ):
        top.shapes(layout.layer(68, 5)).insert(kdb.Text(name, kdb.Trans(x, y)))


def _request(tmp, *, case="intact", deck=RUNSET, verilog=VERILOG, options=None):
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    layout = kdb.Layout()
    layout.dbu = 0.001
    _die(layout, wrong_rail=case == "wrong_rail")
    layout.write(str(tmp / "die.gds"))
    (tmp / "runset.lvs").write_text(deck)
    (tmp / "top.v").write_text(verilog)
    (tmp / "cells.sp").write_text(PIN_ORDERS)
    request = {
        "engine": "klayout-runset",
        "deck_file": str(tmp / "runset.lvs"),
        "layout": {"file": str(tmp / "die.gds"), "top": "TOP"},
        "reference": {
            "netlist": str(tmp / "top.v"),
            "top": "top",
            "form": "gate-level-verilog",
            "pin_order_files": [str(tmp / "cells.sp")],
        },
    }
    if options:
        request["options"] = options
    return json.dumps(request)


def _power(report):
    return report["power_connectivity"]


@pytest.mark.parametrize(
    ("case", "verilog", "deck", "status", "power", "rule"),
    [
        ("intact", VERILOG, RUNSET, "match", "match", None),
        ("intact", VERILOG_CHANGED, RUNSET, "mismatch", "match", None),
        ("wrong_rail", VERILOG, RUNSET, "match", "mismatch", "inconsistent_pin_net"),
        ("intact", VERILOG, RUNSET_NO_PIN_LABELS, "match", "unchecked", None),
    ],
)
def test_real_runset_verdicts(tmp_path, case, verilog, deck, status, power, rule):
    """The compare and the power walk are independent verdicts: a changed
    signal connection fails the compare alone, a wrong rail fails the power
    walk alone, and a runset that reads no pin label leaves the walk
    unchecked -- topologically the cells still compare."""
    report = run_lvs(_request(tmp_path, case=case, deck=deck, verilog=verilog))
    assert report["status"] == status, [m["description"] for m in report["mismatches"]]
    assert _power(report)["status"] == power
    if rule is None:
        assert _power(report)["findings"] == []
    else:
        [finding] = _power(report)["findings"]
        assert finding["rule"] == f"power.{rule}"
        assert finding["pin"] == "VPWR"
    assert report["coverage"]["nothing_checked"] is False
    # No device on either side: the cells are pin-only on both.
    assert report["device_census"]["layout"] == {}
    assert report["device_census"]["reference"] == {}
    if deck is RUNSET_NO_PIN_LABELS:
        assert _power(report)["reason"].startswith(
            "no subcircuit instance in the runset's extracted netlist declares a"
        )
    else:
        assert _power(report)["power_pins"] == ["VGND", "VPWR"]
        assert _power(report)["instance_count"] == 2
    if verilog is VERILOG:
        assert report["coverage"]["compared_cell_types"] == ["INV", "NAND2"]


def test_wrong_rail_is_named_with_expected_nets(tmp_path):
    """The offending pin, its instance and its cell are named, and the
    compare's own verdict is untouched."""
    report = run_lvs(_request(tmp_path, case="wrong_rail", options=EXPECTED))
    assert report["status"] == "match", "the signal verdict is independent"
    (finding,) = _power(report)["findings"]
    assert finding["rule"] == "power.unexpected_pin_net"
    assert (finding["pin"], finding["expected_net"]) == ("VPWR", "VPWR")
    (net,) = finding["nets"]
    assert net["net"] == "VGND"
    (instance,) = net["instances"]
    assert (instance["cell"], instance["circuit"]) == ("NAND2", "TOP")
    assert instance["instance"]  # the runset's own name for the NAND instance
    assert _power(report)["expected_nets"] == {"VGND": "VGND", "VPWR": "VPWR"}
    assert _power(report)["unchecked_expected_pins"] == []
    assert report["options"] == EXPECTED


def test_invalid_verilog_fails_before_the_runset_runs(tmp_path):
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    with pytest.raises(LvsError, match="could not convert") as refused:
        run_lvs(_request(tmp_path, verilog=BEHAVIOURAL))
    assert "gate-level-verilog" in str(refused.value)
    assert str(tmp_path / "top.v") in str(refused.value)


def test_check_and_rerun_bind_the_verilog_and_the_pin_order(tmp_path):
    report = run_lvs(_request(tmp_path))
    (source,) = report["provenance"]["pin_order_sources"]
    digest = hashlib.sha256((tmp_path / "cells.sp").read_bytes()).hexdigest()
    assert source["sha256"] == digest
    assert report["reference"] == str(tmp_path / "top.v")
    assert report["reference_conversion"]["pin_order_files"] == [
        {"path": "cells.sp", "scope": "repo"}
    ]
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    assert check_lvs_report(str(committed))["status"] == "match"
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result
    assert not result.get("drift"), result
    # A pin-order source edited after the run is stale evidence.
    (tmp_path / "cells.sp").write_text(PIN_ORDERS.replace("A B Y", "B A Y"))
    checked = check_lvs_report(str(committed))
    assert checked["status"] != "match"
    assert [c["field"] for c in checked["checks"] if not c["match"]] == [
        "provenance.pin_order_sources[0].sha256"
    ]
