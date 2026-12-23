"""``klt extract --probe`` on a FinFET layout that places child cells (#10828).

Such a layout is extracted hierarchically: a net inside a child carries an id
from its own circuit, and the report's ``nets[]`` lists the top cell only. The
probes are therefore answered on a flattened copy, with negated ``cluster_id``
values. Split from ``tests/test_asap7_finfet_probe.py`` to stay under the
file-size ratchet.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.extract_abstract import DEF_NET_NAME_PROPERTY_ID
from test_asap7_finfet import (
    ACTIVE,
    DBU,
    FIN,
    GATE,
    GATE_PIN,
    LIG,
    M1,
    M1_PIN,
    NSEL,
    _Canvas,
    _draw_device,
    _write,
)
from test_asap7_finfet_probe import (
    _by_name,
    _lig_wired_gate,
    _probe,
    _run,
    _with_dummy_gate,
)


def _empty_top() -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = DBU
    layout.create_cell("TOP")
    return layout


def _unlabelled_gate() -> kdb.Layout:
    layout = _draw_device(fins=2)
    layout.cell("TOP").shapes(layout.layer(*GATE_PIN)).clear()
    return layout


def _labelled_wire(label: str = "W") -> kdb.Layout:
    """A named M1 wire and nothing else: a child with no device."""
    layout = _empty_top()
    top = layout.cell("TOP")
    top.shapes(layout.layer(*M1)).insert(kdb.Box(0, 0, 80, 500))
    top.shapes(layout.layer(*M1_PIN)).insert(kdb.Text(label, 10, 250))
    return layout


def _place(
    parent: kdb.Layout, child: kdb.Layout, *xs: int, name: str = "DEV"
) -> kdb.Layout:
    """``child``'s ``TOP`` as the cell ``name``, placed in ``parent``'s ``TOP``
    once at each ``x`` (database units)."""
    cell = parent.create_cell(name)
    cell.copy_tree(child.cell("TOP"))
    for x in xs:
        parent.cell("TOP").insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x, 0)))
    return parent


def _device_probes(x: int, tag: str) -> list[dict]:
    return [
        _probe(f"gate{tag}", "poly", x + 324, 150),
        _probe(f"source{tag}", "metal0", x + 216, -125),
        _probe(f"drain{tag}", "metal0", x + 432, 500),
    ]


def _flattened(layout: kdb.Layout) -> kdb.Layout:
    flat = layout.dup()
    flat.cell("TOP").flatten(True)
    return flat


def _partition(rows: list[dict]) -> list[tuple]:
    """What a probe report says, independent of the numbering: each row's
    label (``None`` for a flat ``$N`` placeholder and for the hierarchical
    ``null`` standing in for it) and which earlier rows share its net."""
    order: list[int] = []
    out = []
    for row in rows:
        if row["found"] and row["cluster_id"] not in order:
            order.append(row["cluster_id"])
        net = row["net"]
        out.append(
            (
                row["name"],
                row["found"],
                None if net and net.startswith("\\$") else net,
                order.index(row["cluster_id"]) if row["found"] else None,
            )
        )
    return out


def test_floating_gates_of_two_placed_copies_are_two_found_nets(tmp_path):
    """A real floating gate in a placed cell must not read like a dummy, and
    no two of the copies' unconnected nets may share an id."""
    layout = _place(_empty_top(), _unlabelled_gate(), 0, 2000)
    report = _run(tmp_path, layout, _device_probes(0, "0") + _device_probes(2000, "1"))
    probes = _by_name(report)
    assert all(entry["found"] for entry in probes.values())
    assert probes["gate0"]["net"] is None and probes["gate1"]["net"] is None
    assert probes["source0"]["net"] == probes["source1"]["net"] == "S"
    ids = [entry["cluster_id"] for entry in probes.values()]
    assert len(set(ids)) == len(ids)
    # None of these nets is in the report, which lists the top cell only.
    assert all(cluster_id < 0 for cluster_id in ids)
    assert not set(ids) & {net["net_id"] for net in report["nets"]}


def test_nested_and_top_level_devices_do_not_share_ids(tmp_path):
    layout = _place(_draw_device(fins=2), _unlabelled_gate(), 4000)
    report = _run(
        tmp_path, layout, _device_probes(0, "_top") + _device_probes(4000, "_child")
    )
    probes = _by_name(report)
    assert probes["gate_top"]["net"] == "G"
    assert probes["gate_child"]["found"] is True
    assert probes["source_top"]["net"] == probes["source_child"]["net"] == "S"
    ids = [entry["cluster_id"] for entry in probes.values()]
    assert len(set(ids)) == len(ids) and all(cluster_id < 0 for cluster_id in ids)


def test_gate_wired_inside_a_placed_cell_shares_its_sources_id(tmp_path):
    layout = _place(_empty_top(), _lig_wired_gate(), 0, 2000)
    report = _run(tmp_path, layout, _device_probes(0, "0") + _device_probes(2000, "1"))
    probes = _by_name(report)
    for tag in "01":
        assert (
            probes[f"gate{tag}"]["cluster_id"] == probes[f"source{tag}"]["cluster_id"]
        )
        assert probes[f"gate{tag}"]["cluster_id"] != probes[f"drain{tag}"]["cluster_id"]
    assert probes["gate0"]["cluster_id"] != probes["gate1"]["cluster_id"]


def test_labelled_nets_of_a_device_free_child_placed_twice_stay_apart(tmp_path):
    """The purge drops such a child's placements, which leaves the
    hierarchical graph unable to tell the two wires apart."""
    layout = _place(_draw_device(fins=2), _labelled_wire(), 2000, 3000)
    report = _run(
        tmp_path,
        layout,
        [
            _probe("first", "metal0", 2040, 100),
            _probe("first_end", "metal0", 2040, 400),
            _probe("second", "metal0", 3040, 100),
        ],
    )
    first, first_end, second = report["probes"]
    assert first["net"] == second["net"] == "W"
    assert first["cluster_id"] == first_end["cluster_id"] != second["cluster_id"]


@pytest.mark.parametrize(
    ("layout", "xs"),
    [
        (lambda: _place(_empty_top(), _draw_device(fins=2), 0), (0,)),
        (lambda: _place(_empty_top(), _lig_wired_gate(), 0, 2000), (0, 2000)),
        (lambda: _place(_draw_device(fins=2), _unlabelled_gate(), 4000), (0, 4000)),
        (lambda: _place(_draw_device(fins=2), _with_dummy_gate(), 4000), (0, 4000)),
    ],
    ids=["one-child", "two-copies", "nested-and-top", "child-with-dummy"],
)
def test_probes_on_placed_cells_read_what_the_flattened_file_reads(
    tmp_path, layout, xs
):
    built = layout()
    probes = [probe for i, x in enumerate(xs) for probe in _device_probes(x, str(i))]
    probes.append(_probe("dummy", "poly", xs[-1] + 1040, 250))
    nested = _run(tmp_path, built, probes)["probes"]
    flat = _run(tmp_path, _flattened(built), probes)["probes"]
    assert _partition(nested) == _partition(flat)
    assert all(row["cluster_id"] < 0 for row in nested if row["found"])
    assert all(row["cluster_id"] > 0 for row in flat if row["found"])


def test_probes_do_not_change_the_report_of_a_layout_with_placed_cells(tmp_path):
    layout = _place(_draw_device(fins=2), _unlabelled_gate(), 4000)
    # One file for both runs: a GDS header holds the write time, so a second
    # write could change `provenance.input.content_hash`.
    path, spice = _write(layout, tmp_path), tmp_path / "o.spice"
    plain = run_extract(path, "asap7", output=str(spice), probes=[])
    netlist = spice.read_text()
    probed = run_extract(
        path, "asap7", output=str(spice), probes=_device_probes(4000, "")
    )
    assert spice.read_text() == netlist
    assert probed.pop("probes") and plain.pop("probes") == []
    plain.pop("timing"), probed.pop("timing")
    assert probed == plain


def test_declared_pins_apply_to_probes_on_placed_cells(tmp_path):
    """``--pins`` demotes an undeclared net, and the purge then drops a
    device-free one, as it does on the flattened file."""
    layout = _place(_draw_device(fins=2), _labelled_wire(), 2000)
    probe = [_probe("wire", "metal0", 2040, 100)]
    (kept,) = _run(tmp_path, layout, probe)["probes"]
    (dropped,) = _run(tmp_path, layout, probe, declared_pins=frozenset({"G"}))["probes"]
    assert kept["net"] == "W" and dropped["found"] is False


@pytest.mark.parametrize(("depth", "expected"), [(1, "routed"), (2, "W")])
def test_def_net_names_reach_probes_only_at_the_depth_the_run_reads(
    tmp_path, depth, expected
):
    """``--def-net-names`` reads the top cell and its direct children; the
    flattened copy behind the probes must not reach further."""
    wire = _labelled_wire()
    for shape in wire.cell("TOP").shapes(wire.layer(*M1)).each():
        shape.set_property(DEF_NET_NAME_PROPERTY_ID, "routed")
    for level in range(1, depth):
        wire = _place(_empty_top(), wire, 0, name=f"WRAP{level}")
    layout = _place(_draw_device(fins=2), wire, 2000)
    (row,) = _run(
        tmp_path, layout, [_probe("wire", "metal0", 2040, 100)], def_net_names=True
    )["probes"]
    assert row["net"] == expected


def test_probes_reach_a_device_two_levels_down(tmp_path):
    cell = _place(_empty_top(), _unlabelled_gate(), 0)
    layout = _place(_empty_top(), cell, 0, name="WRAP")
    probes = _by_name(_run(tmp_path, layout, _device_probes(0, "")))
    assert all(entry["found"] for entry in probes.values())
    assert probes["source"]["net"] == "S" and probes["drain"]["net"] == "D"
    assert len({entry["cluster_id"] for entry in probes.values()}) == 3


def _floating_gate_beside_a_placed_lig() -> kdb.Layout:
    """One unlabelled device drawn in ``TOP`` with nothing on its gate, and a
    child holding only a stray ``LIG`` strip. The hierarchical run and the
    flattened copy number this device's three nets differently."""
    child, top = _Canvas(0.00025), _Canvas(0.00025)
    child.box(LIG, 184, 440, 264, 490)
    top.box(FIN, -20000, 256, -19236, 284)
    top.box(NSEL, -20000, -300, -19236, 824)
    top.box(ACTIVE, -19816, 108, -19536, 324)
    top.box(GATE, -19716, -20, -19636, 484)
    return _place(top.layout, child.layout, 0, name="C")


def test_unnamed_net_is_not_reported_under_another_nets_placeholder(tmp_path):
    """The copy's ``$N`` for this floating gate is the run's ``$N`` for the
    drain: quoting it would make the gate read as wired in ``devices[]``."""
    layout = _floating_gate_beside_a_placed_lig()
    gate = {"name": "gate", "layer": "poly", "x": -19676 * 0.00025, "y": 0.058}
    report = _run(tmp_path, layout, [gate])
    (row,) = report["probes"]
    assert row["found"] is True and row["cluster_id"] < 0
    assert row["net"] is None
    (device,) = report["devices"]
    assert len({device["nets"][pin] for pin in ("g", "s", "d")}) == 3


def test_text_output_names_an_unnamed_net_by_its_cluster_id(tmp_path, capsys):
    path = _write(_place(_empty_top(), _unlabelled_gate(), 0), tmp_path)
    spec = f"name=g,layer=poly,x={324 * DBU},y={150 * DBU}"
    code = main(
        ["extract", path, "--deck", "asap7", "-o", str(tmp_path / "o.spice")]
        + ["--format", "text", "--probe", spec]
    )
    assert code == 0
    assert "-> unnamed net (cluster_id -" in capsys.readouterr().out
