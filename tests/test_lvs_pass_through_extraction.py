"""Regressions for port selection and wiring evidence from layout extraction."""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from test_lvs_pass_through import (
    _CORRECT,
    _GROUPING,
    _OPEN,
    _UNCHECKED,
    _WIRES_ONLY,
    _extracted,
    _gds,
    _of,
    _request,
)
from test_lvs_pass_through import tmp_path as tmp_path


@pytest.mark.parametrize(
    "replace_trailer", ["remove", "legacy-trailer", "invalid-json", "edit-deck"]
)
def test_ambiguous_legacy_or_stale_spice_groups_are_unchecked(
    tmp_path, capsys, replace_trailer
):
    layout = _extracted(tmp_path, capsys, _gds(tmp_path, _CORRECT))
    path = Path(layout["netlist"])
    text, trailer, record = path.read_text().partition("\n* klt-port-labels-v2 ")
    assert trailer
    if replace_trailer == "remove":
        path.write_text(text)
    elif replace_trailer == "legacy-trailer":
        digest, circuit, rows = json.loads(record)
        legacy = [digest, circuit, [names for row in rows for names in row]]
        path.write_text(text + "\n* klt-port-labels-v1 " + json.dumps(legacy) + "\n")
    elif replace_trailer == "invalid-json":
        path.write_text(text + trailer + "[]\n")
    else:
        edited = text.replace("i0|o0 i1|o1", "i1|o1 i0|o0")
        assert edited != text
        path.write_text(edited + trailer + record)

    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    assert report["counts"]["pins"]["layout"] == 2
    assert len(_of(report, _UNCHECKED)) == 2
    assert not _of(report, _GROUPING)


@pytest.mark.parametrize("can_share_wire", [False, True])
@pytest.mark.parametrize("route", ["inline", "netlist"])
def test_repeated_port_checks_for_a_common_conductor(
    tmp_path, capsys, can_share_wire, route
):
    lane = [["i0"], ["i0", "o0"]] if can_share_wire else [["i0"], ["i0"], ["o0"]]
    layout = _gds(tmp_path, [*lane, *_CORRECT[1:]])
    if route == "netlist":
        layout = _extracted(tmp_path, capsys, layout)
    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    if can_share_wire:
        (finding,) = _of(report, _UNCHECKED)
        assert finding["details"]["repeated_ports"] == ["I0"]
        assert not _of(report, _GROUPING)
    else:
        assert report["status"] == "mismatch"
        (finding,) = _of(report, _GROUPING)
        assert finding["details"]["reference_ports"] == ["I0", "O0"]
        assert {tuple(names) for names in finding["details"]["layout_groups"]} == {
            ("I0",),
            ("O0",),
        }
        assert not _of(report, _UNCHECKED)


@pytest.mark.parametrize("flatten", [False, True])
def test_layout_flatten_keeps_evidence_of_wired_abstract_pins(tmp_path, flatten):
    layout_spec = _gds(tmp_path, _CORRECT)
    layout = kdb.Layout()
    layout.read(layout_spec["file"])
    top = layout.top_cell()
    buf = layout.create_cell("BUF")
    for y, name in [(0, "A"), (2000, "Y")]:
        buf.shapes(layout.layer(68, 20)).insert(kdb.Box(9000, y, 10500, y + 300))
        buf.shapes(layout.layer(68, 5)).insert(
            kdb.Text(name, kdb.Trans(10200, y + 150))
        )
    top.insert(kdb.CellInstArray(buf.cell_index(), kdb.Trans()))
    layout.write(layout_spec["file"])
    layout_spec.update(top_cell_pins=True, abstract_cells=["BUF"])

    report = run_lvs(
        json.dumps(_request(tmp_path, layout_spec, _WIRES_ONLY, flatten_layout=flatten))
    )

    assert report["status"] == "mismatch"
    assert len(groupings := _of(report, _GROUPING)) == 2
    assert all(item["details"]["layout_wired"] for item in groupings)
    assert not _of(report, _UNCHECKED)


@pytest.mark.parametrize("selection", ["declared_pins", "def_pins"])
def test_wire_grouping_preserves_an_explicit_pin_interface(tmp_path, selection):
    layout = _gds(tmp_path, _CORRECT)
    def_path = tmp_path / "top.def"
    def_path.write_text(
        "VERSION 5.8 ;\nDESIGN top ;\nPINS 2 ;\n"
        "- i0 + NET i0 + DIRECTION INPUT ;\n"
        "- i1 + NET i1 + DIRECTION INPUT ;\n"
        "END PINS\nEND DESIGN\n"
    )
    layout[selection] = ["i0", "i1"] if selection == "declared_pins" else str(def_path)
    layout["rename_declared_pins"] = True

    report = run_lvs(
        json.dumps(
            _request(tmp_path, layout, _WIRES_ONLY, strict_top_level_pin_count=True)
        )
    )

    assert report["status"] == "mismatch"
    assert report["counts"]["pins"]["layout"] == 2
    assert _of(report, "pin.count")
    assert [m["details"]["missing_ports"] for m in _of(report, _UNCHECKED)] == [
        ["O0"],
        ["O1"],
    ]


@pytest.mark.parametrize("route", ["inline", "netlist"])
def test_selected_pad_cells_supply_port_names(tmp_path, capsys, route):
    layout = _gds(tmp_path, _CORRECT, in_pad_cells=True)
    names = ["pad_i0", "pad_i1", "pad_o0", "pad_o1"]
    if route == "netlist":
        layout = _extracted(
            tmp_path, capsys, layout, "--pin-source-cells", ",".join(names)
        )
    else:
        layout["pin_source_cells"] = names

    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["counts"]["pins"]["layout"] == 4
    assert not _of(report, _UNCHECKED)


@pytest.mark.parametrize("wires, expected", [(_CORRECT, "match"), (_OPEN, "mismatch")])
def test_well_labels_supply_port_names(tmp_path, wires, expected):
    layout = _gds(tmp_path, wires, layers=((64, 20), (64, 5)))

    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    assert report["status"] == expected
    assert bool(_of(report, _GROUPING)) is (expected == "mismatch")
    assert not _of(report, _UNCHECKED)


def test_export_preserves_evidence_when_ports_are_reordered(tmp_path, capsys):
    layout = _gds(tmp_path, _CORRECT)
    layout = _extracted(tmp_path, capsys, layout, "--pins", "i1,o1,i0,o0")
    text = Path(layout["netlist"]).read_text()
    header, separator, provenance = text.partition("\n* klt-port-labels-v2 ")
    assert ".SUBCKT top i1|o1 i0|o0" in header
    assert separator
    assert json.loads(provenance)[2] == [[["i1", "o1"]], [["i0", "o0"]]]

    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    assert report["status"] == "match"
    assert report["counts"]["pins"]["layout"] == 4
    assert not _of(report, _UNCHECKED)


def _port_rows(netlist: str) -> list[list[str]]:
    record = Path(netlist).read_text().partition("\n* klt-port-labels-v2 ")[2]
    return sorted(island for row in json.loads(record)[2] for island in row)


def test_netlist_export_reads_port_names_without_probing(tmp_path, capsys, monkeypatch):
    """Every netlist write collects port evidence, so it must cost no label
    probe: extraction's probe count is budgeted (issue #10077)."""
    layout = _gds(tmp_path, _CORRECT, child_labels=["o1", "o0"])
    probes = []
    real = kdb.LayoutToNetlist.probe_net

    def counting(l2n, *args):
        probes.append(args)
        return real(l2n, *args)

    monkeypatch.setattr(kdb.LayoutToNetlist, "probe_net", counting)

    netlist = _extracted(tmp_path, capsys, layout)["netlist"]

    assert probes == []
    assert _port_rows(netlist) == [["i0", "o0"], ["i1", "o1"]]


def test_hierarchical_extraction_reads_only_top_cell_port_names(tmp_path):
    layout = _gds(tmp_path, _CORRECT, child_labels=["o1", "o0"])
    layout["hierarchical"] = True

    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["counts"]["pins"]["layout"] == 4
    assert not _of(report, _UNCHECKED)
