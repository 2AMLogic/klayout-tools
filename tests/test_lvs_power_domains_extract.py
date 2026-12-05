"""``options.power_connectivity.domains`` against a real extraction (issue
#8996): the shape the issue reported -- abstracted cells whose second supply
domain carries no top-level label, so its net is anonymous.

Three ``mylib__pad`` black boxes on one ground rail and one ``VPWR`` rail,
each tying its body pin ``VPB`` to its supply; the third sits on an
unlabelled island of its own. Modelled on
``tests/test_abstract_well_connectivity.py`` (sky130 deck, inline
extraction, a fake PDK library).
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb

from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from lvs_power_domains_support import fake_pdk, write

_LIBRARY = ".subckt mylib__pad A Y VPWR VPB VGND\n.ends\n"
_REFERENCE = """
module top(a0, y0, a1, y1, a2, y2);
  input a0, a1, a2;
  output y0, y1, y2;
  mylib__pad u0 (.A(a0), .Y(y0));
  mylib__pad u1 (.A(a1), .Y(y1));
  mylib__pad u2 (.A(a2), .Y(y2));
endmodule
"""
#: The island's supply and body pin each anchor on the other, as
#: :data:`~lvs_power_domains_support.SWITCHED` does.
_ISLAND = [
    {
        "pin": "VPWR",
        "instances": "mylib__pad_2",
        "net": {"same_as": {"instance": "mylib__pad_2", "pin": "VPB"}},
    },
    {
        "pin": "VPB",
        "instances": "mylib__pad_2",
        "net": {"same_as": {"instance": "mylib__pad_2", "pin": "VPWR"}},
    },
]


def _pad_layout(
    *, island_on_main_rail=False, island_label=None, order=(0, 20000, 40000)
):
    """The three pads, ``order`` being their placement insertion order. The
    island is strapped to the ``VPWR`` rail like the others when
    ``island_on_main_rail`` is set, and carries a top-level label of its own
    (whose case an in-process extraction keeps) when ``island_label`` is."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("mylib__pad")
    top = layout.create_cell("top")
    metal, labels = layout.layer(67, 20), layout.layer(67, 5)
    pads = {
        "A": (0, 0, 2000, 1000),
        "Y": (0, 4000, 2000, 5000),
        "VPWR": (4000, 0, 6000, 1000),
        "VPB": (4000, 4000, 6000, 5000),
        "VGND": (8000, 0, 10000, 1000),
    }
    for pin, (x0, y0, x1, y1) in pads.items():
        cell.shapes(metal).insert(kdb.Box(x0, y0, x1, y1))
        cell.shapes(labels).insert(
            kdb.Text(pin, kdb.Trans((x0 + x1) // 2, (y0 + y1) // 2))
        )
    for x in order:
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x, 0)))
    top.shapes(metal).insert(kdb.Box(8500, -1500, 49500, -1300))
    top.shapes(labels).insert(kdb.Text("VGND", kdb.Trans(30000, -1400)))
    top.shapes(metal).insert(
        kdb.Box(4500, 6000, 45500 if island_on_main_rail else 25500, 6200)
    )
    top.shapes(labels).insert(kdb.Text("VPWR", kdb.Trans(15000, 6100)))
    if island_label is not None:
        top.shapes(labels).insert(kdb.Text(island_label, kdb.Trans(45000, 2500)))
    for index in range(3):
        x = index * 20000
        top.shapes(metal).insert(kdb.Box(x + 4900, 400, x + 5100, 4600))
        top.shapes(metal).insert(kdb.Box(x + 8900, -1500, x + 9100, 100))
        if index < 2 or island_on_main_rail:
            top.shapes(metal).insert(kdb.Box(x + 4900, 4900, x + 5100, 6200))
        for pin, y in (("a", 500), ("y", 4500)):
            top.shapes(labels).insert(kdb.Text(f"{pin}{index}", kdb.Trans(x + 1000, y)))
    return layout


def _request(tmp_path, *, island_on_main_rail=False, island_label=None, **options):
    """The inline-extraction issue shape: ``layout.abstract_cells`` black-boxes
    the pads and ``klt lvs`` extracts the GDS itself."""
    tmp_path = Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    gds = str(tmp_path / "pads.gds")
    _pad_layout(
        island_on_main_rail=island_on_main_rail, island_label=island_label
    ).write(gds)
    fake_pdk(tmp_path, _LIBRARY)
    request = {
        "layout": {
            "file": gds,
            "deck": "sky130",
            "top": "top",
            "abstract_cells": ["mylib__pad*"],
        },
        "reference": {
            "netlist": write(tmp_path / "ref.v", _REFERENCE),
            "top": "top",
            "form": "gate-level-verilog",
            "library": "mylib",
            "pdk": "myvariant",
            "pdk_root": str(tmp_path),
        },
    }
    if options:
        request["options"] = options
    return request


def _power(tmp_path, *, island_on_main_rail=False, island_label=None, **options):
    request = _request(
        tmp_path,
        island_on_main_rail=island_on_main_rail,
        island_label=island_label,
        **options,
    )
    return run_lvs(json.dumps(request))["power_connectivity"]


def test_extracted_instance_names_follow_placement_not_insertion_order(tmp_path):
    """The selector's anchor: ``klt extract`` names an abstracted instance
    ``<cell>_<index>`` by its rank under its cell type, whatever order the
    stream lists the placements in."""
    names = []
    for tag, order in (("a", (0, 20000, 40000)), ("b", (40000, 20000, 0))):
        gds = str(tmp_path / f"{tag}.gds")
        _pad_layout(order=order).write(gds)
        netlist = run_extract(gds, "sky130", abstract_cell_patterns=("mylib__pad*",))
        names.append(
            [
                line.split()[0]
                for line in Path(netlist["netlist_path"]).read_text().splitlines()
                if line.startswith("Xmylib__pad")
            ]
        )
    assert names == [["Xmylib__pad_0", "Xmylib__pad_1", "Xmylib__pad_2"]] * 2


def test_two_domain_extraction_matches_with_same_as(tmp_path):
    """The issue's shape end to end: abstract cells, no top-level label on the
    second domain's supply, `status: match` from a request spelling no `$N`."""
    before = _power(tmp_path / "before")
    assert before["status"] == "mismatch"
    assert {f["pin"] for f in before["findings"]} == {"VPB", "VPWR"}
    assert "$" in json.dumps(before["findings"])

    request = _request(tmp_path / "after", power_connectivity={"domains": _ISLAND})
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match"
    power = report["power_connectivity"]
    assert power["status"] == "match"
    assert power["findings"] == []
    assert power["unmatched_domains"] == []
    assert "$" not in json.dumps(request)


def test_extracted_domain_shorted_to_the_rail_is_merged(tmp_path):
    """The negative control: with the island strapped to the main rail the
    same declaration reports one merged domain per pin, not two clean ones."""
    power = _power(
        tmp_path, island_on_main_rail=True, power_connectivity={"domains": _ISLAND}
    )
    assert power["status"] == "mismatch"
    assert [f["rule"] for f in power["findings"]] == [
        "power.merged_domains",
        "power.merged_domains",
    ]
    assert [f["domain_index"] for f in power["findings"]] == [1, 0]
    assert all(f["instance_count"] == 3 for f in power["findings"])


def test_same_as_domain_on_a_lowercase_net_label_matches(tmp_path):
    """An in-process extraction keeps a label's case: the island's net is
    ``vdd_sw`` here, and the ``same_as`` domain must still read as clean."""
    power = _power(
        tmp_path, island_label="vdd_sw", power_connectivity={"domains": _ISLAND}
    )
    assert power["status"] == "match"
    assert power["findings"] == []
    assert power["unmatched_domains"] == []


def test_same_as_domain_shorted_onto_a_lowercase_net_label_is_merged(tmp_path):
    """The negative control of the one above: strapped to the rail, the
    island's net carries the lowercase label too, and the short is still
    reported rather than suppressed by the case mismatch."""
    power = _power(
        tmp_path,
        island_on_main_rail=True,
        island_label="vdd_sw",
        power_connectivity={"domains": _ISLAND},
    )
    assert power["status"] == "mismatch"
    assert [f["rule"] for f in power["findings"]] == ["power.merged_domains"] * 2
    assert [f["domain_index"] for f in power["findings"]] == [1, 0]
