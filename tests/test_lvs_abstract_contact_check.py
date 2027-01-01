"""Parent routing on an abstracted cell's internal metal is reported (#12497).

With ``layout.abstract_cells``, a parent wire can short two internal nodes of
one placed cell and ``klt lvs`` still reports ``match``: every pin keeps its
connection, and a standalone compare of the cell never sees the parent's
shape. ``layout.abstract_cell_contact_check`` adds a warning naming the cell,
the placement and the contact. These tests pin the warning, the verdicts it
must not change, and the cases that must stay silent.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract_abstract import collect_abstract_instances
from klayout_tools.extract_abstract_contacts import (
    connected_layers,
    parent_contact_warnings,
)
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from klayout_tools.lvs_abstract_cells import (
    _layout_abstraction_replay,
    _LayoutAbstraction,
)
from klayout_tools.lvs_checkpoint import extraction_identity
from klayout_tools.lvs_pin_options import parse_layout_pin_options

_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "lvs_array_bench", _ROOT / "scripts" / "lvs_array_bench.py"
)
assert _spec is not None and _spec.loader is not None
bench = importlib.util.module_from_spec(_spec)
sys.modules["lvs_array_bench"] = bench
_spec.loader.exec_module(bench)

FIELD = "abstract_cell_contact_check"
PINS = ("BL", "BLB", "WL", "VDD", "VSS")
# Each net's Metal1 pad: its Metal2 rail runs right from there. Q, QB: no pin.
PADS = {
    net: (-i * 1000, 2000 + i * 1000) for i, net in enumerate((*PINS, "Q", "QB"), 1)
}
DX, DY = 35000, 12000  # placement pitch of the 2x2 array
M1, VIA1, M2, LABEL = (34, 0), (35, 0), (36, 0), (34, 10)
# Parent-only shapes, at placement (0, 0): what each one joins.
FAULTS = {
    "clean": [],
    "q_qb": [(M1, (-7100, 7900, -5900, 9100))],
    "q_vss": [(M1, (-6100, 6900, -4900, 8100))],
    "overpass": [(M2, (2350, 1950, 6650, 2250))],
    "via": [
        (M2, (2350, 1950, 6650, 2250)),
        (VIA1, (2420, 2020, 2580, 2180)),
        (VIA1, (6420, 2020, 6580, 2180)),
    ],
    "bl_blb": [(M1, (-2100, 2900, -900, 4100))],
}


def _rect(layout, cell, layer, *box):
    cell.shapes(layout.layer(*layer)).insert(kdb.Box(*box))


def _label(layout, cell, name, x, y):
    cell.shapes(layout.layer(*LABEL)).insert(kdb.Text(name, kdb.Trans(x, y)))


def _bitcell(layout: kdb.Layout) -> kdb.Cell:
    """The six-transistor cell of ``scripts/lvs_array_bench.py``: one Metal2
    rail per net, each device terminal strapped to its rail in Metal1, and a
    label on the pad of each of the five pins."""
    leaf = layout.create_cell("BITCELL")
    for net, (x, y) in PADS.items():
        _rect(layout, leaf, M2, x - 150, y - 150, 25000, y + 150)
        _rect(layout, leaf, VIA1, x - 100, y - 100, x + 100, y + 100)
        _rect(layout, leaf, M1, x - 150, y - 150, x + 150, y + 150)
        if net in PINS:
            _label(layout, leaf, net, x, y)

    def terminal(x, y, net):
        rail = PADS[net][1]
        _rect(layout, leaf, (33, 0), x - 60, y - 60, x + 60, y + 60)
        _rect(layout, leaf, M1, x - 150, y - 150, x + 150, rail + 150)
        _rect(layout, leaf, VIA1, x - 100, rail - 100, x + 100, rail + 100)

    _rect(layout, leaf, (21, 0), 15500, -500, 25000, 1800)
    for i, (_, drain, gate, source, _, model) in enumerate(bench.CELL_DEVICES):
        x = i * 4000
        _rect(layout, leaf, (22, 0), x, 0, x + 3000, 1000)
        _rect(layout, leaf, (32 if model == "nfet" else 31, 0), x, 0, x + 3000, 1000)
        _rect(layout, leaf, (30, 0), x + 1425, -300, x + 1575, 1800)
        terminal(x + 500, 500, drain)
        terminal(x + 1500, 1500, gate)
        terminal(x + 2500, 500, source)
    for x, implant, net in ((11500, 31, "VSS"), (24500, 32, "VDD")):
        for mask in (22, implant):
            _rect(layout, leaf, (mask, 0), x - 200, 300, x + 200, 700)
        terminal(x, 500, net)
    return leaf


def _array_gds(path: Path, fault: str, at: tuple[int, int] = (0, 0)) -> None:
    """A 2x2 GF180MCU array of :func:`_bitcell`: bit lines and supplies as
    Metal1 columns, word lines and supplies as Metal2 rows, and ``fault``'s
    shapes drawn in the parent at column and row ``at``."""
    layout = kdb.Layout()
    leaf, top = _bitcell(layout), layout.create_cell("ARRAY")
    top.insert(
        kdb.CellInstArray(
            leaf.cell_index(), kdb.Trans(), kdb.Vector(DX, 0), kdb.Vector(0, DY), 2, 2
        )
    )
    for net in ("BL", "BLB", "VDD", "VSS"):
        x, y = PADS[net]
        for col in range(2):
            xx = x + col * DX
            _rect(layout, top, M1, xx - 100, y - 100, xx + 100, y + DY + 100)
            if net in ("BL", "BLB"):
                _label(layout, top, f"{net}{col}", xx, y)
    for net in ("WL", "VDD", "VSS"):
        x, y = PADS[net]
        for row in range(2):
            yy = y + row * DY
            _rect(layout, top, M2, x - 100, yy - 100, x + DX + 100, yy + 100)
            if net == "WL" or row == 0:
                _label(layout, top, f"WL{row}" if net == "WL" else net, x, yy)
    shift = kdb.Vector(at[0] * DX, at[1] * DY)
    for layer, box in FAULTS[fault]:
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*box).moved(shift))
    layout.write(str(path / "array.gds"))


def _lvs(tmp_path, fault, *, abstract, check=True, at=(0, 0), **layout_keys) -> dict:
    """``klt lvs`` on the array: flat against the full reference, or with
    ``BITCELL`` abstracted against a pin-only stub of it."""
    _array_gds(tmp_path, fault, at)
    reference = bench.build(2, 2, hier=True, broken=None)
    layout = {"file": "array.gds", "deck": "gf180mcu", "top": "ARRAY"}
    layout.update(top_cell_pins=True, **layout_keys)
    if abstract:
        layout["abstract_cells"] = ["BITCELL"]
        if check:
            layout[FIELD] = True
        reference = "".join(
            line + "\n" for line in reference.splitlines() if not line.startswith("M")
        )
    (tmp_path / "ref.spice").write_text(reference)
    request = {
        "layout": layout,
        "reference": {"netlist": "ref.spice", "top": "ARRAY"},
        "options": {"flatten_reference": not abstract},
    }
    (tmp_path / "request.json").write_text(json.dumps(request))
    return run_lvs(str(tmp_path / "request.json"))


def _nets(report: dict) -> tuple[int, int]:
    return report["counts"]["nets"]["layout"], report["counts"]["nets"]["reference"]


@pytest.mark.parametrize(
    ("fault", "flat", "abstract", "warned"),
    [
        ("clean", ("match", (16, 16)), ("match", (8, 8)), False),
        ("q_qb", ("mismatch", (15, 16)), ("match", (8, 8)), True),
        ("q_vss", ("mismatch", (15, 16)), ("match", (8, 8)), True),
        ("via", ("mismatch", (15, 16)), ("match", (8, 8)), True),
        # The same Metal2 with no via joins nothing, and is not reported.
        ("overpass", ("match", (16, 16)), ("match", (8, 8)), False),
        # A short between two pins is the pin compare's to report, and it does.
        ("bl_blb", ("mismatch", (15, 16)), ("mismatch", (7, 8)), False),
    ],
)
def test_warning_leaves_flat_and_abstract_verdicts_alone(
    tmp_path, fault, flat, abstract, warned
):
    flat_report = _lvs(tmp_path, fault, abstract=False)
    assert (flat_report["status"], _nets(flat_report)) == flat
    assert flat_report["warnings"] == []  # no abstraction, no abstraction warning
    assert FIELD not in flat_report

    report = _lvs(tmp_path, fault, abstract=True)
    assert (report["status"], _nets(report)) == abstract
    assert report[FIELD] is True
    assert len(report["warnings"]) == (1 if warned else 0)
    if fault == "bl_blb":
        assert report["category_counts"].get("pin.short")
    if warned:
        (warning,) = report["warnings"]
        assert "1 of 4 placement(s) of cell 'BITCELL'" in warning
        assert "BITCELL_0 (r0 at (0.000, 0.000) um)" in warning
        assert "pin comparison cannot verify" in warning
        # The warning is informational: it adds no finding and no error.
        assert report["error_count"] == 0


def test_contact_names_its_layers_and_location(tmp_path):
    (bridge,) = _lvs(tmp_path, "q_qb", abstract=True)["warnings"]
    # One parent Metal1 rectangle over the Q pad and the QB pad, each with
    # its Via1: two contacts, not four.
    assert "parent 34/0 on internal 34/0, 35/0 at (-6.025, 8.025) um" in bridge
    assert "parent 34/0 on internal 34/0, 35/0 at (-6.975, 8.975) um" in bridge
    assert bridge.count("parent 34/0 on") == 2

    (via,) = _lvs(tmp_path, "via", abstract=True)["warnings"]
    assert "parent 35/0 on internal 34/0 at (2.500, 2.100) um" in via
    assert "parent 35/0 on internal 34/0 at (6.500, 2.100) um" in via
    assert "parent 36/0" not in via  # the Metal2 above touches no internal metal


def test_only_the_affected_translated_placement_is_named(tmp_path):
    report = _lvs(tmp_path, "q_qb", abstract=True, at=(1, 1))
    assert report["status"] == "match"
    (warning,) = report["warnings"]
    assert "1 of 4 placement(s)" in warning
    assert "BITCELL_3 (r0 at (35.000, 12.000) um)" in warning
    assert "at (28.975, 20.025) um" in warning  # Q pad, moved by the pitch
    assert "at (28.025, 20.975) um" in warning  # QB pad
    assert not any(f"BITCELL_{index} " in warning for index in range(3))


def test_check_is_off_unless_requested(tmp_path):
    report = _lvs(tmp_path, "q_qb", abstract=True, check=False)
    assert report["status"] == "match"
    assert report["warnings"] == []
    assert FIELD not in report
    explicit = _lvs(tmp_path, "q_qb", abstract=True, check=False, **{FIELD: False})
    assert explicit["warnings"] == [] and FIELD not in explicit


def test_report_echo_validates_and_replays(tmp_path):
    report = _lvs(tmp_path, "q_qb", abstract=True)
    schema = json.loads((_ROOT / "docs/schemas/lvs-response.schema.json").read_text())
    jsonschema.validate(report, schema)
    assert _layout_abstraction_replay(report) == {
        "abstract_cells": ["BITCELL"],
        FIELD: True,
    }
    # `--check --rerun` rebuilds the request from the report and gets the
    # same warning back, so a committed report with the check does not drift.
    (tmp_path / "lvs.json").write_text(json.dumps(report))
    result = rerun_lvs_report(
        str(tmp_path / "lvs.json"),
        layout_path=str(tmp_path / "array.gds"),
        reference_path=str(tmp_path / "ref.spice"),
    )
    assert result["drift"] == []
    assert result["fresh"]["warnings"] == report["warnings"] != []


def test_a_resumed_extraction_keeps_the_warning(tmp_path):
    _array_gds(tmp_path, "q_qb")
    (tmp_path / "ref.spice").write_text(
        "".join(
            line + "\n"
            for line in bench.build(2, 2, hier=True, broken=None).splitlines()
            if not line.startswith("M")
        )
    )

    def run(check: bool, **options) -> dict:
        layout = {"file": "array.gds", "deck": "gf180mcu", "top": "ARRAY"}
        layout.update(top_cell_pins=True, abstract_cells=["BITCELL"])
        if check:
            layout[FIELD] = True
        request = {
            "layout": layout,
            "reference": {"netlist": "ref.spice", "top": "ARRAY"},
            "options": options,
        }
        (tmp_path / "request.json").write_text(json.dumps(request))
        return run_lvs(str(tmp_path / "request.json"))

    first = run(True, keep_extracted=True)
    resumed = run(True, resume_extract=True)
    assert resumed["layout_checkpoint"]["resumed"] is True
    assert resumed["warnings"] == first["warnings"] != []
    # A checkpoint written with the check cannot stand for a run without it,
    # or the other way round: the stored warnings would be wrong.
    unchecked = run(False, resume_extract=True)
    assert unchecked["layout_checkpoint"]["resumed"] is False
    assert unchecked["warnings"] == []


def test_identity_is_unchanged_without_the_check():
    def identity(abstraction):
        return extraction_identity(
            deck="gf180mcu",
            deck_options=None,
            label_layers=None,
            abstraction=abstraction,
            def_net_names=False,
            def_pins=None,
            join_same_named_nets=False,
            top="ARRAY",
            pin_options=parse_layout_pin_options({}, engine="klayout"),
            ignore_devices_in_cells=(),
            apply_resistor_fixed_offset=True,
            engine="klayout",
            hierarchical=False,
        )

    plain = identity(_LayoutAbstraction(("BITCELL",), (), {}, {}))
    assert FIELD not in plain
    checked = identity(_LayoutAbstraction(("BITCELL",), (), {}, {}, True))
    assert checked == {**plain, FIELD: True}


@pytest.mark.parametrize(
    ("layout", "message"),
    [
        ({FIELD: "yes", "abstract_cells": ["BITCELL"]}, "must be a boolean"),
        ({FIELD: 1, "abstract_cells": ["BITCELL"]}, "must be a boolean"),
        ({FIELD: True}, "abstract_cells is empty"),
    ],
)
def test_malformed_requests_are_refused(tmp_path, layout, message):
    with pytest.raises(LvsError, match=f"layout.{FIELD} {message}|{message}"):
        _lvs(tmp_path, "clean", abstract=False, **layout)


def test_check_needs_a_layout_to_read(tmp_path):
    (tmp_path / "a.spice").write_text(".SUBCKT TOP A\n.ENDS TOP\n")
    request = {
        "layout": {"netlist": "a.spice", "top": "TOP", FIELD: True},
        "reference": {"netlist": "a.spice", "top": "TOP"},
    }
    (tmp_path / "request.json").write_text(json.dumps(request))
    with pytest.raises(LvsError, match="applies only to inline extraction"):
        run_lvs(str(tmp_path / "request.json"))


def test_runset_engine_refuses_the_check(tmp_path):
    # The runset runs its own extraction, so the check would silently not run.
    request = {
        "engine": "klayout-runset",
        "layout": {"file": "array.gds", "abstract_cells": ["BITCELL"], FIELD: True},
        "reference": {"netlist": "ref.spice", "top": "ARRAY"},
    }
    with pytest.raises(LvsError, match=f"layout.{FIELD} is not supported by engine"):
        run_lvs(json.dumps(request))


# --- the check itself, on a hand-drawn cell --------------------------------

POLY, CONTACT = (30, 0), (33, 0)
# LEAF, cell-local: pin A's labelled pad reaches a second pad through poly;
# N carries a Via1 with no Metal2 above it; N2 is a bare pad. N, N2: no pin.
A_PAD, A_SECOND = (0, 0, 400, 400), (1900, 0, 2300, 400)
N_PAD, N_VIA, N2_PAD = (
    (0, 1000, 400, 1400),
    (100, 1100, 300, 1300),
    (1900, 1000, 2300, 1400),
)
PLACEMENTS = (  # sorted as extraction names them: LEAF_0, LEAF_1, LEAF_2
    kdb.Trans(kdb.Trans.M0, 0, -5000),
    kdb.Trans(0, 0),
    kdb.Trans(10000, 0),
)


def _leaf_layout(parent=(), *, labelled=True) -> tuple[kdb.Layout, kdb.Cell]:
    """Three placements of ``LEAF`` -- one mirrored, one translated -- with a
    parent Metal1 stub abutting pin A's second pad in each, plus ``parent``:
    ``(layer, placement index, cell-local box)`` shapes drawn in the top."""
    layout = kdb.Layout()
    leaf, top = layout.create_cell("LEAF"), layout.create_cell("TOP")

    def rect(cell, layer, box):
        cell.shapes(layout.layer(*layer)).insert(box)

    for layer, box in (
        (M1, A_PAD),
        (CONTACT, (140, 140, 260, 260)),
        (POLY, (100, 100, 2200, 300)),
        (CONTACT, (2040, 140, 2160, 260)),
        (M1, A_SECOND),
        (M1, N_PAD),
        (VIA1, N_VIA),
        (M1, N2_PAD),
    ):
        rect(leaf, layer, kdb.Box(*box))
    if labelled:
        leaf.shapes(layout.layer(*LABEL)).insert(kdb.Text("A", kdb.Trans(200, 200)))
    stubs = [(M1, index, (2300, 100, 3000, 300)) for index in range(3)]
    for trans in PLACEMENTS:
        top.insert(kdb.CellInstArray(leaf.cell_index(), trans))
    for layer, index, box in (*stubs, *parent):
        rect(top, layer, PLACEMENTS[index] * kdb.Box(*box))
    return layout, top


def _warnings(layout, top, lef_paths=()) -> list[str]:
    deck = get_extraction_deck("gf180mcu")
    instances = collect_abstract_instances(layout, top, ("LEAF",))
    return parent_contact_warnings(layout, top, deck, instances, ("LEAF",), lef_paths)


def test_pin_reached_through_local_wiring_is_legal_access():
    # Every placement's parent stub lands on A's second pad, which only the
    # cell's own poly ties to the labelled one. N and N2 are left untouched.
    assert _warnings(*_leaf_layout()) == []


def test_mirrored_placement_is_told_apart_from_clean_copies():
    # Parent Metal1 abutting N's left edge, in the mirrored placement only.
    (warning,) = _warnings(*_leaf_layout([(M1, 0, (-500, 1100, 0, 1300))]))
    assert "1 of 3 placement(s) of cell 'LEAF'" in warning
    assert "LEAF_0 (m0 at (0.000, -5.000) um)" in warning
    assert "parent 34/0 on internal 34/0 at (0.000, -6.200) um" in warning
    assert "LEAF_1" not in warning and "LEAF_2" not in warning


def test_parent_metal_over_an_internal_via_and_a_plain_overpass():
    found = _warnings(
        *_leaf_layout(
            [
                (M2, 2, (0, 1000, 400, 1400)),  # lands on N's Via1
                (M2, 1, (1900, 1000, 2300, 1400)),  # over N2: no via, no contact
            ]
        )
    )
    (warning,) = found
    assert "LEAF_2 (r0 at (10.000, 0.000) um)" in warning
    assert "parent 36/0 on internal 35/0 at (10.200, 1.200) um" in warning
    assert "LEAF_1" not in warning


def test_long_lists_are_cut_with_a_count():
    everywhere = [(M1, index, (-500, 1100, 0, 1300)) for index in range(3)]
    everywhere += [(M1, 1, (x, 1400, x + 50, 1500)) for x in range(0, 400, 80)]
    (warning,) = _warnings(*_leaf_layout(everywhere))
    assert "3 of 3 placement(s)" in warning
    assert "+2 more contact(s)" in warning  # LEAF_1: six contacts, four listed


def test_lef_port_marks_pin_metal(tmp_path):
    def lef(*pins: tuple[str, tuple[float, ...]]) -> str:
        lines = ["VERSION 5.7 ;", "MACRO LEAF", "  ORIGIN 0.000 0.000 ;"]
        for name, box in pins:
            rect = " ".join(f"{value:.3f}" for value in box)
            lines += [f"  PIN {name}", "    PORT", "      LAYER Metal1 ;"]
            lines += [f"        RECT {rect} ;", "    END", f"  END {name}"]
        path = tmp_path / f"leaf{len(pins)}.lef"
        path.write_text("\n".join([*lines, "END LEAF", ""]))
        return str(path)

    on_n = [(M1, 1, (-500, 1100, 0, 1300))]
    a_only = lef(("A", (0.0, 0.0, 0.4, 0.4)))
    with_n = lef(("A", (0.0, 0.0, 0.4, 0.4)), ("N", (0.0, 1.0, 0.4, 1.4)))
    # Unlabelled cell, pins from the LEF: N is internal until the LEF declares it.
    (warning,) = _warnings(*_leaf_layout(on_n, labelled=False), (a_only,))
    assert "LEAF_1 (r0 at (0.000, 0.000) um)" in warning
    assert _warnings(*_leaf_layout(on_n, labelled=False), (with_n,)) == []


def test_connected_layers_follow_the_deck_stack():
    joined = connected_layers(get_extraction_deck("gf180mcu"))
    assert joined[M1] == [M1, CONTACT, VIA1]
    assert joined[VIA1] == [VIA1, M1, M2]
    assert joined[CONTACT] == [CONTACT, M1]


def test_no_parent_routing_means_no_work():
    layout, top = _leaf_layout()
    for index in list(layout.layer_indexes()):
        top.shapes(index).clear()
    assert _warnings(layout, top) == []
