"""Hierarchical compare of a generated regular array (issue #5310).

A scaled instance of the 50k-device case measured in ``docs/cli/lvs.md``
("Large regular arrays"): one repeated cell, kept as a subcircuit on both
sides, must give ``match`` for a clean array and ``mismatch`` for a top-level
wiring fault and for a cell-internal fault. Generator:
``scripts/lvs_array_bench.py``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import lvs_cmd, main, output
from klayout_tools.lvs import LvsError, run_lvs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "lvs_array_bench.py"
_spec = importlib.util.spec_from_file_location("lvs_array_bench", _SCRIPT)
assert _spec is not None and _spec.loader is not None
bench = importlib.util.module_from_spec(_spec)
sys.modules["lvs_array_bench"] = bench
_spec.loader.exec_module(bench)

ROWS = COLS = 12  # 864 devices: sub-second hierarchical, a few seconds flat


def _lvs(tmp_path: Path, broken: str | None) -> dict:
    layout = tmp_path / "layout.spice"
    reference = tmp_path / "ref.spice"
    layout.write_text(
        bench.anonymize(bench.build(ROWS, COLS, hier=True, broken=broken))
    )
    reference.write_text(bench.build(ROWS, COLS, hier=True, broken=None))
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": str(layout), "top": "ARRAY"},
                "reference": {"netlist": str(reference), "top": "ARRAY"},
            }
        )
    )
    return run_lvs(str(request))


def test_hierarchical_array_matches(tmp_path):
    assert _lvs(tmp_path, None)["status"] == "match"


@pytest.mark.parametrize("broken", ["wiring", "internal"])
def test_hierarchical_array_broken_instance_mismatches(tmp_path, broken):
    assert _lvs(tmp_path, broken)["status"] == "mismatch"


def test_bench_comparer_agrees_with_klt_lvs():
    clean = bench.run(ROWS, COLS, hier=True, broken=None)
    faulty = bench.run(ROWS, COLS, hier=True, broken="wiring")
    assert clean["match"] is True
    assert faulty["match"] is False


# Issue #5322: `options.flatten_reference` as a keep-list of circuit globs.
_LEAF = ".SUBCKT LEAF A B VSS\n.ENDS LEAF\n"
_LAYOUT = (
    _LEAF
    + ".SUBCKT TOP IN OUT VSS\n"
    + "X1 IN N1 VSS LEAF\nX2 N1 OUT VSS LEAF\n"
    + "M1 OUT IN VSS VSS nfet W=1U L=0.15U\n.ENDS TOP\n"
)
_REFERENCE = (
    _LEAF
    + ".SUBCKT MID I O VSS\nX1 I N1 VSS LEAF\nX2 N1 O VSS LEAF\n"
    + "M1 O I VSS VSS nfet W=1U L=0.15U\n.ENDS MID\n"
    + ".SUBCKT TOP IN OUT VSS\nXM IN OUT VSS MID\n.ENDS TOP\n"
)


def _flatten_lvs(tmp_path: Path, flatten, reference: str = _REFERENCE) -> dict:
    (tmp_path / "layout.spice").write_text(_LAYOUT)
    (tmp_path / "ref.spice").write_text(reference)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": str(tmp_path / "layout.spice"), "top": "TOP"},
                "reference": {"netlist": str(tmp_path / "ref.spice"), "top": "TOP"},
                "options": {"flatten_reference": flatten},
            }
        )
    )
    return run_lvs(str(request))


def test_flatten_reference_keep_list_spares_stub(tmp_path):
    report = _flatten_lvs(tmp_path, ["leaf"])  # case-insensitive glob
    assert report["status"] == "match"
    warn = [m for m in report["mismatches"] if m["category"] == "topology.flattened"]
    assert warn and "LEAF" in warn[0]["description"].upper()
    assert report["options"]["flatten_reference"] == ["leaf"]


def test_flatten_reference_bool_still_flattens_stub(tmp_path):
    assert _flatten_lvs(tmp_path, True)["status"] == "mismatch"


def test_flatten_reference_keep_list_no_match_flattens_all(tmp_path):
    assert _flatten_lvs(tmp_path, ["NOPE*"])["status"] == "mismatch"


def test_flatten_reference_empty_list_means_false(tmp_path):
    report = _flatten_lvs(tmp_path, [])
    assert report["options"]["flatten_reference"] is False


@pytest.mark.parametrize("bad", [[""], [1], ["ok", None]])
def test_flatten_reference_rejects_bad_entries(tmp_path, bad):
    with pytest.raises(LvsError, match="non-empty circuit-name glob"):
        _flatten_lvs(tmp_path, bad)


# Issue #5322: GDS-start abstracted array -> hierarchical compare in one request.
def _gds_abstract_lvs(tmp_path: Path, x2_y_net: str) -> dict:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_extract as te

    gds = te._write_gds(te._make_abstract_cells_layout(), tmp_path / "arr.gds")
    ref = (
        ".SUBCKT SC_BUF A Y\n.ENDS SC_BUF\n"
        ".SUBCKT MID I1A I1Y I2A I2Y\n"
        f"X1 I1A I1Y SC_BUF\nX2 I2A {x2_y_net} SC_BUF\n.ENDS MID\n"
        ".SUBCKT TOP INST1_A INST1_Y INST2_A INST2_Y\n"
        "XM INST1_A INST1_Y INST2_A INST2_Y MID\n.ENDS TOP\n"
    )
    (tmp_path / "ref.spice").write_text(ref)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {
                    "file": str(gds),
                    "deck": "sky130",
                    "top": "TOP",
                    "top_cell_pins": True,
                    "abstract_cells": ["SC_BUF"],
                },
                "reference": {"netlist": str(tmp_path / "ref.spice"), "top": "TOP"},
                "options": {"flatten_reference": ["SC_BUF"]},
            }
        )
    )
    return run_lvs(str(request))


def test_gds_abstracted_array_matches_with_keep_list(tmp_path):
    assert _gds_abstract_lvs(tmp_path, "I2Y")["status"] == "match"


def test_gds_abstracted_array_broken_top_wire_mismatches(tmp_path):
    assert _gds_abstract_lvs(tmp_path, "I1Y")["status"] == "mismatch"


_TWO_BUFFER_REFERENCE = (
    ".SUBCKT SC_BUF A Y\n.ENDS SC_BUF\n"
    ".SUBCKT MID I1A I1Y I2A I2Y\n"
    "X1 I1A I1Y SC_BUF\nX2 I2A I2Y SC_BUF\n.ENDS MID\n"
    ".SUBCKT TOP IN OUT\nXM IN WIRE WIRE OUT MID\n.ENDS TOP\n"
)

_A_SIDE = (kdb.Box(1700, 300, 1900, 700), kdb.Box(1600, 200, 2000, 800))
_Y_SIDE = (kdb.Box(100, 300, 300, 700), kdb.Box(0, 200, 400, 800))


def _two_buffer_gds(path: Path, *, cut: bool = False) -> str:
    """Two abstracted ``SC_BUF`` instances in series (issue #5322), on the
    sky130 layers ``test_extract._make_abstract_leaf_cell`` draws: ``IN``
    lands on the first instance's ``A``, ``OUT`` on the second's ``Y``, and
    one *unlabelled* met1 wire joins the first instance's ``Y`` to the
    second's ``A``. The wire runs over the top of both instances so it
    touches neither labelled pad, and no drawn label reaches it.

    ``cut`` (issue #9146) breaks the horizontal met1 bridge with a gap, so
    the wire becomes two dangling fragments and the second instance's input
    is driven by nothing."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_extract as te

    layout = kdb.Layout()
    leaf = te._make_abstract_leaf_cell(layout, "SC_BUF")
    top = layout.create_cell("TOP")
    first = kdb.Trans(kdb.Vector(0, 0))
    second = kdb.Trans(kdb.Vector(5000, 0))
    top.insert(kdb.CellInstArray(leaf.cell_index(), first))
    top.insert(kdb.CellInstArray(leaf.cell_index(), second))

    licon1 = top.shapes(layout.layer(67, 44))
    met1 = top.shapes(layout.layer(68, 20))
    labels = top.shapes(layout.layer(68, 5))

    def pad(trans: kdb.Trans, side: tuple, label: str | None) -> None:
        licon, metal = side
        licon1.insert(licon.transformed(trans))
        met1.insert(metal.transformed(trans))
        if label is not None:
            labels.insert(kdb.Text(label, kdb.Trans(trans * metal.center())))

    pad(first, _A_SIDE, "IN")
    pad(first, _Y_SIDE, None)
    pad(second, _A_SIDE, None)
    pad(second, _Y_SIDE, "OUT")
    met1.insert(kdb.Box(0, 200, 400, 2400))
    if cut:
        met1.insert(kdb.Box(0, 2000, 3000, 2400))
        met1.insert(kdb.Box(4000, 2000, 7000, 2400))
    else:
        met1.insert(kdb.Box(0, 2000, 7000, 2400))
    met1.insert(kdb.Box(6600, 300, 7000, 2400))
    return te._write_gds(layout, path)


def _unnamed_wire_name(gds: str) -> str:
    """The ``Net.expanded_name()`` of the two-buffer layout's inner wire:
    the name inline extraction gives it, read through the extraction
    function ``klt lvs`` itself calls."""
    from klayout_tools.extract import extract_netlist_from_layout

    netlist, *_ = extract_netlist_from_layout(
        gds,
        "sky130",
        top="TOP",
        top_cell_pins_only=True,
        abstract_cell_patterns=("SC_BUF",),
    )
    unnamed = [net for net in netlist.circuit_by_name("TOP").each_net() if not net.name]
    assert len(unnamed) == 1
    (wire,) = unnamed
    assert wire.cluster_id > 0
    assert wire.expanded_name() == f"${wire.cluster_id}"
    return wire.expanded_name()


def _two_buffer_lvs(
    tmp_path: Path,
    capsys,
    gds: str,
    *,
    same_nets: list | None = None,
    anchor_top_level_pins: bool | None = None,
    reference_text: str = _TWO_BUFFER_REFERENCE,
    extra_options: dict | None = None,
):
    """Run the two-buffer GDS request through the CLI; returns ``(exit code,
    parsed stdout on a verdict, parsed stderr on an application error)``."""
    reference = tmp_path / "ref.spice"
    reference.write_text(reference_text)
    request: dict = {
        "layout": {
            "file": gds,
            "deck": "sky130",
            "top": "TOP",
            "top_cell_pins": True,
            "abstract_cells": ["SC_BUF"],
        },
        "reference": {"netlist": str(reference), "top": "TOP"},
        "options": {"flatten_reference": ["SC_BUF"]},
    }
    if same_nets is not None:
        request["hints"] = {"same_nets": same_nets}
    if anchor_top_level_pins is not None:
        request["options"]["anchor_top_level_pins"] = anchor_top_level_pins
    if extra_options:
        request["options"].update(extra_options)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))

    exit_code = main(["lvs", str(request_path), "--format", "json"])
    captured = capsys.readouterr()
    if exit_code == output.ERROR_EXIT_CODE:
        return exit_code, json.loads(captured.err)
    assert exit_code in (lvs_cmd.EXIT_MATCH, lvs_cmd.EXIT_MISMATCH), captured
    return exit_code, json.loads(captured.out)


def test_gds_same_nets_hint_binds_an_unnamed_wire(tmp_path, capsys):
    gds = _two_buffer_gds(tmp_path / "two.gds")
    wire = _unnamed_wire_name(gds)

    exit_code, report = _two_buffer_lvs(
        tmp_path, capsys, gds, same_nets=[[wire, "WIRE"]]
    )

    assert exit_code == lvs_cmd.EXIT_MATCH == 0
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["same_nets_applied"] == [[wire, "WIRE"]]
    assert not [m for m in report["mismatches"] if m["category"] == "hints.rejected"]


def test_gds_same_nets_hint_refuses_a_wrong_pairing_of_an_unnamed_wire(
    tmp_path, capsys
):
    gds = _two_buffer_gds(tmp_path / "two.gds")
    wire = _unnamed_wire_name(gds)

    _, control = _two_buffer_lvs(tmp_path, capsys, gds, anchor_top_level_pins=True)
    assert control["status"] == "match"

    exit_code, report = _two_buffer_lvs(
        tmp_path,
        capsys,
        gds,
        same_nets=[[wire, "OUT"]],
        anchor_top_level_pins=True,
    )

    assert exit_code == lvs_cmd.EXIT_MISMATCH == 3
    assert report["status"] == "mismatch"
    assert report["category_counts"]["hints.rejected"] == 1
    (rejected,) = [m for m in report["mismatches"] if m["category"] == "hints.rejected"]
    assert rejected["severity"] == "error"
    assert [rejected["net"][k] for k in ("layout", "reference")] == [wire, "OUT"]
    assert rejected["details"] is None


def test_gds_same_nets_hint_unknown_unnamed_wire_is_an_application_error(
    tmp_path, capsys
):
    gds = _two_buffer_gds(tmp_path / "two.gds")
    wire = _unnamed_wire_name(gds)
    unknown = f"${int(wire[1:]) + 1000}"

    exit_code, error = _two_buffer_lvs(
        tmp_path, capsys, gds, same_nets=[[unknown, "WIRE"]]
    )

    assert exit_code == output.ERROR_EXIT_CODE == 1
    assert error["error"]["message"] == (
        f"hints.same_nets: layout net '{unknown}' not found"
    )
