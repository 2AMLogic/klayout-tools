"""``power_connectivity`` on disjoint supply nets that share one name (issue
#11196).

Inline extraction keeps one name per label text, so four unjoined rails each
labelled ``VDD`` are four ``kdb.Net`` objects all called ``VDD``. The check
groups by name, so they read as one supply and matched, while the same stream
compared through ``layout.netlist`` (``VDD``, ``VDD$1``, ... as the SPICE
writer spells them) reported the fragmentation.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_power import _power_connectivity_findings
from klayout_tools.lvs_power_domains import parse_power_domains
from klayout_tools.lvs_power_pins import _power_pin_connections
from lvs_power_domains_support import fake_pdk, write

_INCONSISTENT = "power.inconsistent_pin_net"
_UNEXPECTED = "power.unexpected_pin_net"


def _netlist(**circuits: list[str]) -> kdb.Netlist:
    """One circuit per keyword, holding one net per listed name -- repeated
    names included -- and one ``CELL`` instance ``X<i>`` on the ``i``-th."""
    netlist = kdb.Netlist()
    cell = kdb.Circuit()
    cell.name = "CELL"
    netlist.add(cell)
    pin = cell.create_pin("VDD")
    cell.connect_pin(pin, cell.create_net("VDD"))
    for circuit_name, net_names in circuits.items():
        circuit = kdb.Circuit()
        circuit.name = circuit_name
        netlist.add(circuit)
        for index, net_name in enumerate(net_names):
            instance = circuit.create_subcircuit(cell, f"X{index}")
            instance.connect_pin(pin, circuit.create_net(net_name))
    return netlist


def _rows(netlist: kdb.Netlist) -> list[dict]:
    return _power_pin_connections(netlist, frozenset({"VDD"}))


def _groups(finding: dict) -> list[tuple[str, int]]:
    return [(group["net"], group["instance_count"]) for group in finding["nets"]]


def test_same_named_nets_of_one_circuit_are_separate_supplies():
    rows = _rows(_netlist(TOP=["VDD"] * 4))
    (finding,) = _power_connectivity_findings(rows, None)
    assert finding["rule"] == _INCONSISTENT
    assert _groups(finding) == [("VDD", 1), ("VDD$1", 1), ("VDD$2", 1), ("VDD$3", 1)]


def test_expected_net_is_reached_by_one_of_the_same_named_nets_only():
    """Declaring the expected net did not avoid the false pass either."""
    rows = _rows(_netlist(TOP=["VDD"] * 4))
    (finding,) = _power_connectivity_findings(rows, {"VDD": "VDD"})
    assert finding["rule"] == _UNEXPECTED
    assert _groups(finding) == [("VDD$1", 1), ("VDD$2", 1), ("VDD$3", 1)]


def test_names_differing_only_in_case_do_not_both_satisfy_an_expected_net():
    """The findings compare upper-cased names, so ``vdd`` beside ``VDD`` is
    the same collision."""
    rows = _rows(_netlist(TOP=["VDD", "vdd"]))
    (finding,) = _power_connectivity_findings(rows, {"VDD": "VDD"})
    assert finding["rule"] == _UNEXPECTED
    assert _groups(finding) == [("vdd$1", 1)]


def test_a_domain_can_anchor_on_one_of_the_same_named_nets():
    domains = parse_power_domains(
        {
            "domains": [
                {
                    "pin": "VDD",
                    "instances": "X1",
                    "net": {"same_as": {"instance": "X1", "pin": "VDD"}},
                }
            ]
        }
    )
    rows = _rows(_netlist(TOP=["VDD", "VDD"]))
    assert _power_connectivity_findings(rows, {"VDD": "VDD"}, domains) == []


@pytest.mark.parametrize(
    "names",
    [["VDD"] * 4, ["VDD", "VDD", "VDD$1"], ["VDD$1", "VDD", "VDD"]],
    ids=["plain", "literal-suffix-last", "literal-suffix-first"],
)
def test_rows_spell_same_named_nets_as_the_written_spice(tmp_path, names):
    netlist = _netlist(TOP=names)
    writer = kdb.NetlistSpiceWriter()
    writer.use_net_names = True
    path = str(tmp_path / "written.spice")
    netlist.write(path, writer)
    reread = kdb.Netlist()
    reread.read(path, kdb.NetlistSpiceReader())

    spelled = [row["net"] for row in _rows(netlist)]
    assert spelled == [row["net"] for row in _rows(reread)]
    assert len(set(spelled)) == len(names)


def test_one_supply_net_per_circuit_still_groups_across_circuits():
    """The suffix is per circuit: each circuit's only ``VDD`` stays ``VDD``."""
    rows = _rows(_netlist(TOP=["VDD"], BLOCK=["VDD"]))
    assert [row["net"] for row in rows] == ["VDD", "VDD"]
    assert _power_connectivity_findings(rows, None) == []
    assert _power_connectivity_findings(rows, {"VDD": "VDD"}) == []


_LIBRARY = ".subckt mylib__pad A Y VDD VSS\n.ends\n"
_REFERENCE = """
module top(a0, y0, a1, y1, a2, y2, a3, y3);
  input a0, a1, a2, a3;
  output y0, y1, y2, y3;
  mylib__pad u0 (.A(a0), .Y(y0));
  mylib__pad u1 (.A(a1), .Y(y1));
  mylib__pad u2 (.A(a2), .Y(y2));
  mylib__pad u3 (.A(a3), .Y(y3));
endmodule
"""


def _pad_layout(path: str, *, joined: bool) -> None:
    """Four pads on one ``VSS`` rail. Their supply is two rails each labelled
    ``VDD`` -- three pads on one, the fourth on the other -- unless ``joined``
    draws it as one."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("mylib__pad")
    top = layout.create_cell("top")
    metal, labels = layout.layer(67, 20), layout.layer(67, 5)
    pads = {
        "A": (0, 0, 2000, 1000),
        "Y": (0, 4000, 2000, 5000),
        "VDD": (4000, 0, 6000, 1000),
        "VSS": (8000, 0, 10000, 1000),
    }
    for pin, (x0, y0, x1, y1) in pads.items():
        cell.shapes(metal).insert(kdb.Box(x0, y0, x1, y1))
        cell.shapes(labels).insert(
            kdb.Text(pin, kdb.Trans((x0 + x1) // 2, (y0 + y1) // 2))
        )
    for index in range(4):
        x = index * 20000
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x, 0)))
        top.shapes(metal).insert(kdb.Box(x + 4900, 400, x + 5100, 6200))
        top.shapes(metal).insert(kdb.Box(x + 8900, -1500, x + 9100, 100))
        for pin, y in (("a", 500), ("y", 4500)):
            top.shapes(labels).insert(kdb.Text(f"{pin}{index}", kdb.Trans(x + 1000, y)))
    top.shapes(metal).insert(kdb.Box(8500, -1500, 69500, -1300))
    top.shapes(labels).insert(kdb.Text("VSS", kdb.Trans(30000, -1400)))
    rails = [(4500, 65500)] if joined else [(4500, 45500), (64500, 65500)]
    for x0, x1 in rails:
        top.shapes(metal).insert(kdb.Box(x0, 6000, x1, 6200))
        top.shapes(labels).insert(kdb.Text("VDD", kdb.Trans(x0 + 500, 6100)))
    layout.write(path)


def _both_forms(tmp_path: Path, *, joined: bool, **options) -> list[dict]:
    """The ``power_connectivity`` blocks of one stream compared with inline
    extraction and through ``klt extract`` + ``layout.netlist``."""
    gds = str(tmp_path / "pads.gds")
    _pad_layout(gds, joined=joined)
    fake_pdk(tmp_path, _LIBRARY)
    reference = {
        "netlist": write(tmp_path / "ref.v", _REFERENCE),
        "top": "top",
        "form": "gate-level-verilog",
        "library": "mylib",
        "pdk": "myvariant",
        "pdk_root": str(tmp_path),
    }
    extracted = run_extract(gds, "sky130", abstract_cell_patterns=("mylib__pad*",))
    layouts = [
        {
            "file": gds,
            "deck": "sky130",
            "top": "top",
            "abstract_cells": ["mylib__pad*"],
        },
        {"netlist": extracted["netlist_path"], "top": "top"},
    ]
    blocks = []
    for layout in layouts:
        request = {"layout": layout, "reference": reference}
        if options:
            request["options"] = options
        blocks.append(run_lvs(json.dumps(request))["power_connectivity"])
    return blocks


def _verdict(block: dict) -> tuple:
    return (
        block["status"],
        [(f["rule"], f["pin"], _groups(f)) for f in block["findings"]],
    )


@pytest.mark.parametrize(
    "expected_nets,rule,groups",
    [
        (None, _INCONSISTENT, [("VDD", 3), ("VDD$1", 1)]),
        ({"VDD": "VDD"}, _UNEXPECTED, [("VDD$1", 1)]),
    ],
    ids=["consistency", "expected-nets"],
)
def test_inline_extraction_reports_the_fragmented_supply_like_pre_extracted(
    tmp_path, expected_nets, rule, groups
):
    options = (
        {"power_connectivity": {"expected_nets": expected_nets}}
        if expected_nets
        else {}
    )
    inline, pre_extracted = _both_forms(tmp_path, joined=False, **options)
    assert _verdict(inline) == ("mismatch", [(rule, "VDD", groups)])
    assert _verdict(pre_extracted) == _verdict(inline)


def test_a_supply_drawn_as_one_net_still_matches_in_both_forms(tmp_path):
    for block in _both_forms(
        tmp_path, joined=True, power_connectivity={"expected_nets": {"VDD": "VDD"}}
    ):
        assert _verdict(block) == ("match", [])
