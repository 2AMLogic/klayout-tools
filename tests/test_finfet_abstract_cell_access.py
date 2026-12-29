"""Pin accesses, supply evidence and probes at ASAP7 macro boundaries (#12082)."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from test_asap7_finfet import _write
from test_finfet_abstract_cells import _compare, _fixture


def _stack_on_vddpe(*, parent_vss):
    """An M1-V1-M2 stack on RAM's VDDPE pad, optionally wired to parent VSS."""

    def edit(layout):
        v1, m2 = layout.layer(21, 0), layout.layer(20, 0)
        master = layout.cell("RAM")
        master.shapes(v1).insert(kdb.Box(52, 492, 68, 508))
        master.shapes(m2).insert(kdb.Box(40, 480, 80, 520))
        if parent_vss:
            # Passes below the other M2 tracks to reach the VSS one.
            top = layout.cell("TOP")
            for box in (
                (1648, -100, 1672, 512),
                (1648, -100, 2612, -76),
                (2588, -100, 2612, 12),
            ):
                top.shapes(m2).insert(kdb.Box(*box))

    return edit


@pytest.mark.parametrize("pin_source", ["labels", "lef", "both"])
def test_short_through_another_layer_of_a_pin_access_is_seen(tmp_path, pin_source):
    edit = _stack_on_vddpe(parent_vss=True)
    report = _compare(tmp_path, pin_source=pin_source, edit=edit)
    assert report["status"] == "mismatch"
    assert report["power_connectivity"]["status"] != "match"


@pytest.mark.parametrize("pin_source", ["labels", "lef", "both"])
def test_an_unshorted_pin_stack_still_matches(tmp_path, pin_source):
    edit = _stack_on_vddpe(parent_vss=False)
    report = _compare(tmp_path, pin_source=pin_source, edit=edit)
    assert report["status"] == "match", report["mismatches"]
    assert report["power_connectivity"]["status"] == "match"


def test_lef_port_of_a_labelled_pin_is_an_access_too(tmp_path):
    # The LEF adds an M2 port to VDDPE that the GDS does not draw.
    spec = _fixture(tmp_path, pin_source="both")
    lef = tmp_path / "macro.lef"
    text = lef.read_text()
    head, tail = text.split("PIN VDDPE", 1)
    tail = tail.replace("END\n", "LAYER M2 ;\n RECT 0.01 0.12 0.02 0.13 ;\n END\n", 1)
    lef.write_text(head + "PIN VDDPE" + tail)
    layout = kdb.Layout()
    layout.read(spec["file"])
    top, m2 = layout.cell("TOP"), layout.layer(20, 0)
    top.shapes(m2).insert(kdb.Box(1648, 488, 1672, 512))
    top.shapes(layout.layer(20, 251)).insert(kdb.Text("LANDED", kdb.Trans(1660, 500)))
    layout.write(spec["file"])
    out = tmp_path / "top.spice"
    run_extract(
        spec["file"],
        "asap7",
        output=str(out),
        abstract_cell_patterns=("RAM",),
        abstract_cell_lef_paths=(str(lef),),
    )
    assert "LANDED|VDD" in out.read_text() or "VDD|LANDED" in out.read_text()


def test_supply_evidence_must_come_from_the_top_grid(tmp_path):
    report = _compare(tmp_path, rails=("SIGNAL_H", "SIGNAL_L"))
    assert report["status"] == "match", report["mismatches"]
    assert report["power_connectivity"]["status"] == "unchecked"


@pytest.mark.parametrize("fault", [None, "rail_swap"])
def test_equivalent_macro_pins_withhold_the_power_grade(tmp_path, fault):
    hints = {"equivalent_pins": {"RAM": [["VDDPE", "VSS"]]}}
    report = _compare(tmp_path, fault=fault, hints=hints)
    assert report["status"] == "match", report["mismatches"]
    assert report["power_connectivity"]["status"] == "unchecked"
    assert "equivalent_pins" in report["power_connectivity"]["reason"]


def test_probes_keep_each_placement_s_pin_join(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top = layout.create_cell("TOP")
    master = layout.create_cell("RAM")
    m1, labels = layout.layer(19, 0), layout.layer(19, 251)
    for x in (0, 200):
        master.shapes(m1).insert(kdb.Box(x, 0, x + 40, 40))
        master.shapes(labels).insert(kdb.Text("IO", kdb.Trans(x + 20, 20)))
    probes = []
    for i in range(2):
        top.insert(
            kdb.CellInstArray(master.cell_index(), kdb.Trans(kdb.Vector(1000 * i, 0)))
        )
        for x in (0, 200):
            at = 1000 * i + x + 20
            top.shapes(m1).insert(kdb.Box(at - 10, 20, at + 10, 200))
            probes.append(
                {"name": f"p{i}_{x}", "x": at * 0.00025, "y": 0.0375, "layer": "metal0"}
            )
    top.shapes(labels).insert(kdb.Text("BUS", kdb.Trans(20, 150)))
    report = run_extract(
        _write(layout, tmp_path),
        "asap7",
        output=str(tmp_path / "top.spice"),
        abstract_cell_patterns=("RAM",),
        probes=probes,
    )
    rows = report["probes"]
    assert all(row["found"] for row in rows)
    first, second, third, fourth = [(r["cluster_id"], r["net"]) for r in rows]
    assert first == second
    assert third == fourth
    assert first[0] != third[0]
    assert first[1] == "BUS|IO"
    assert third[1] == "IO"
