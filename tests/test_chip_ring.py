"""``klt chip ring`` on a fabricated I/O library (issue #11568; design note
``docs/design/chip-assembly.md`` section 12 row 2b). Supply domains are in
``tests/test_chip_ring_domains.py``; the real
``gf180mcu_fd_io`` acceptance run, against the ``padring`` DEF, is
``tests/test_chip_ring_gf180mcu.py``; the request, die and CLI contracts are
``tests/test_chip_ring_documents.py``.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from helpers.chip_ring_fixtures import codes, die, request
from helpers.chip_ring_fixtures import ring as ring
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.chip_model import ORIENTATIONS, orient_box
from klayout_tools.lef_header import parse_lef_header
from klayout_tools.place_and_route_gds_merge import read_routed_def

REPO_ROOT = Path(__file__).resolve().parent.parent


def _placed(report: dict) -> dict[str, dict]:
    result = report["stage_result"]
    return {row["slot"]: row for row in result["pads"] + result["corners"]}


def _components(out: Path) -> dict[str, tuple[str, int, int, str]]:
    text = (out / "mini_chip.def").read_text()
    return {
        name: (cell, int(x), int(y), orient)
        for name, cell, x, y, orient in re.findall(
            r"^- (\S+) (\S+) \+ PLACED \( (-?\d+) (-?\d+) \) (\S+) ;$", text, re.M
        )
    }


def _sizes(lib: Path) -> dict[str, tuple[int, int]]:
    sizes = {}
    for path in (lib / "lef").glob("*.lef"):
        for macro in parse_lef_header(path.read_text())["macros"]:
            sizes[macro["name"]] = (
                round(macro["width_um"] * 1000),
                round(macro["height_um"] * 1000),
            )
    return sizes


def test_the_ring_passes_and_writes_gds_def_and_netlists(ring):
    report, out = ring()
    assert report["findings"] == []
    assert report["status"] == "pass" and report["stage"] == "ring"
    assert report["chip"] == "mini_chip"
    assert [(o["kind"], o["path"]) for o in report["outputs"]] == [
        ("gds", "mini_chip_padring.gds"),
        ("def", "mini_chip.def"),
        ("verilog", "mini_chip_padring.v"),
        ("spice", "mini_chip_padring.spice"),
    ]
    assert all((out / o["path"]).is_file() for o in report["outputs"])
    assert {entry["role"] for entry in report["inputs"]} == {
        "request",
        "die",
        "io_library",
        "lef",
        "liberty",
        "gds",
    }
    assert [e["role"] for e in report["inputs"]].count("io_library") == 1
    result = report["stage_result"]
    assert len(result["pads"]) == 12 and len(result["corners"]) == 4
    assert result["netlist_path"] == "mini_chip_padring.spice"
    unused = next(p for p in result["pads"] if p["slot"] == "N01")
    assert unused["cell"] == "mini__pad" and unused["io_type"] is None


def test_the_envelope_validates_against_the_design_note_result_schema(ring):
    jsonschema = pytest.importorskip("jsonschema")
    note = (REPO_ROOT / "docs" / "design" / "chip-assembly.md").read_text()
    schema = next(
        block
        for block in map(json.loads, re.findall(r"```json\n(.*?)```", note, re.S))
        if block.get("title") == "klt chip result"
    )
    report, _ = ring()
    jsonschema.Draft202012Validator(schema).validate(report)
    failing = die()
    failing["pad_slots"][0]["center_um"] = [402.55, 32]
    jsonschema.Draft202012Validator(schema).validate(ring(die_doc=failing)[0])


def test_every_pad_centre_is_the_die_slot_and_faces_the_edge(ring):
    report, _ = ring()
    placed = _placed(report)
    for slot in die()["pad_slots"]:
        row = placed[slot["name"]]
        assert row["pad_center_um"] == slot["center_um"], slot["name"]
    assert {(s[0], placed[s]["orientation"]) for s in placed if s[1] == "0"} == {
        ("S", "N"),
        ("E", "W"),
        ("N", "S"),
        ("W", "E"),
    }


def test_a_mirrored_slot_keeps_its_place_and_reflects_the_cell(ring):
    mirrored = die()
    for slot in mirrored["pad_slots"]:
        slot["mirror"] = True
    report, _ = ring(die_doc=mirrored)
    assert report["status"] == "pass", report["findings"]
    placed = _placed(report)
    assert [placed[s]["orientation"] for s in ("S01", "E01", "N01", "W01")] == [
        "FN",
        "FW",
        "FS",
        "FE",
    ]
    plain = _placed(ring()[0])
    for name, row in placed.items():
        assert row["origin_um"] == plain[name]["origin_um"]


def test_the_def_reread_reproduces_every_component_origin(ring):
    import klayout.db as kdb

    mirrored = die()
    mirrored["pad_slots"][0]["mirror"] = True
    report, out = ring(die_doc=mirrored)
    assert report["status"] == "pass", report["findings"]
    components, sizes = _components(out), _sizes(ring.lib)
    lefs = sorted(str(p) for p in (ring.lib / "lef").glob("mini__*.lef"))
    layout, _ = read_routed_def(str(out / "mini_chip.def"), lefs, None, None)
    top = layout.top_cell()
    assert top.name == "mini_chip"
    read = {}
    for inst in top.each_inst():
        width, height = sizes[inst.cell.name]
        box = kdb.Box(0, 0, width, height).transformed(inst.trans)
        turned = (inst.trans.angle, inst.trans.is_mirror())
        read[inst.property(1)] = (inst.cell.name, box.left, box.bottom, turned)
    assert read == {
        name: (cell, x, y, ORIENTATIONS[orientation])
        for name, (cell, x, y, orientation) in components.items()
    }
    assert len(read) == len(report["stage_result"]["pads"]) + 4 + sum(
        f["count"] for f in report["stage_result"]["fillers"]
    ) + len(report["stage_result"]["breaks"])


def test_each_gap_is_exactly_its_fillers_widths(ring):
    report, out = ring()
    sizes = _sizes(ring.lib)
    spans: dict[str, list[tuple[int, int]]] = {side: [] for side in "SENW"}
    for _, (cell, x, y, orient) in _components(out).items():
        box = orient_box((0, 0, *sizes[cell]), orient)
        x1, y1 = x + box[2] - box[0], y + box[3] - box[1]
        if y == 0:
            spans["S"].append((x, x1))
        if x1 == 985000:
            spans["E"].append((y, y1))
        if y1 == 985000:
            spans["N"].append((x, x1))
        if x == 0:
            spans["W"].append((y, y1))
    for side, held in spans.items():
        held.sort()
        assert held[0][0] == 0 and held[-1][1] == 985000, side
        for left, right in zip(held, held[1:], strict=False):
            assert left[1] == right[0], (side, left, right)
    counts = {f["cell"]: f["count"] for f in report["stage_result"]["fillers"]}
    # 16 gaps: a 10 um filler each, a 5 um one except where a breaker stands.
    assert counts == {"mini__fill": 16, "mini__fill5": 14}


def test_a_gap_with_a_remainder_fails_naming_side_and_width(ring):
    shifted = die()
    shifted["pad_slots"][1]["center_um"] = [494.5, 32]  # S02, 2 um east
    report, out = ring(die_doc=shifted)
    assert report["status"] == "fail"
    assert set(codes(report)) == {"chip.ring_gap_not_decomposable"}
    first, second = report["findings"]
    assert "side S" in first["message"] and "17 um wide" in first["message"]
    assert "2 um remains" in first["message"]
    assert [s["name"] for s in first["subjects"]] == ["S01", "S02"]
    assert first["location_um"] == [440.0, 0.0, 457.0, 0.0]
    assert "13 um wide" in second["message"]
    assert report["outputs"] == [] and report["stage_result"] == {}
    assert not out.exists()


def test_alternative_slots_pass_alone_and_fail_together(ring):
    assert ring()[0]["status"] == "pass"
    other = request(ring.root)
    other["blocks"][0]["slot"] = "B"
    other["power_domains"][0]["pads"][1]["slot"] = "S01"
    other["power_domains"][0]["pads"][0]["slot"] = "W02"
    other["pads"] = []
    assert ring(request_doc=other)[0]["status"] == "pass"

    both = request(ring.root)
    both["blocks"].append(
        {"id": "twin", "slot": "B", "domain": "core", "supplies": {"vdd": "vdd"}}
    )
    report, _ = ring(request_doc=both)
    assert report["status"] == "fail"
    assert codes(report) == ["chip.pad_double_assigned", "chip.block_overlap"]
    overlap = report["findings"][1]
    assert overlap["location_um"] == [460.0, 360.0, 480.0, 480.0]
    assert [s["name"] for s in overlap["subjects"]] == ["dut", "twin"]


def test_the_block_gap_rule(ring):
    doc = request(ring.root)
    doc["blocks"].append(
        {"id": "far", "slot": "C", "domain": "core", "supplies": {"vdd": "vdd"}}
    )
    # A ends at x = y = 480 and C starts at 500: 28.28 um apart, corner to corner.
    doc["minimum_block_gap_um"] = 28.0
    assert ring(request_doc=doc)[0]["status"] == "pass"
    doc["minimum_block_gap_um"] = 29.0
    assert codes(ring(request_doc=doc)[0]) == ["chip.block_overlap"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda d: d["blocks"][0].update(slot="Z"), "chip.slot_unknown"),
        (lambda d: d["blocks"][0].update(domain="nope"), "chip.domain_unknown"),
        (lambda d: d["pads"][0].update(slot="X9"), "chip.slot_unknown"),
        (lambda d: d["pads"][0].update(slot="W01"), "chip.pad_double_assigned"),
        (lambda d: d["pads"][0].update(cell="nope"), "chip.cell_unknown"),
        (lambda d: d["pads"][0].update(cell="mini__pwr"), "chip.io_type_unknown"),
        (lambda d: d["pads"][0].update(io_type="analog"), "chip.io_type_unknown"),
        (
            lambda d: d["pads"][0]["connects"].update(block="ghost"),
            "chip.block_unknown",
        ),
        (lambda d: d["pads"][0].update(net="core_DVSS"), "chip.net_name_collision"),
        (
            lambda d: d["power_domains"][0]["pads"][0].update(rail="VDD"),
            "chip.feed_role_mismatch",
        ),
        (
            lambda d: d["power_domains"][0]["pads"][0].update(cell="mini__pad"),
            "chip.cell_unknown",
        ),
    ],
)
def test_assignment_findings(ring, change, code):
    doc = copy.deepcopy(request(ring.root))
    change(doc)
    report, _ = ring(request_doc=doc)
    assert report["status"] == "fail" and code in codes(report), report["findings"]


def test_two_cells_for_one_io_type_need_a_cell(ring):
    import klayout.db as kdb

    lef = (ring.lib / "lef" / "mini__pad.lef").read_text()
    (ring.lib / "lef" / "mini__pad2.lef").write_text(
        lef.replace("mini__pad", "mini__pad2")
    )
    stream = str(ring.lib / "gds" / "mini_io.gds")
    layout = kdb.Layout()
    layout.read(stream)
    layout.create_cell("mini__pad2").copy_tree(layout.cell("mini__pad"))
    layout.write(stream)
    twin = copy.deepcopy(ring.library["cells"][0])
    twin["name"] = "mini__pad2"
    del twin["pad_current"]
    twin["esd"] = {"structures": []}
    ring.library["cells"].append(twin)

    report, _ = ring()
    assert codes(report) == ["chip.io_type_ambiguous"]
    assert [s["name"] for s in report["findings"][0]["subjects"]] == [
        "W03",
        "mini__pad",
        "mini__pad2",
    ]
    doc = request(ring.root)
    doc["pads"][0]["cell"] = "mini__pad2"
    report, _ = ring(request_doc=doc)
    assert report["status"] == "pass", report["findings"]
    assert _placed(report)["W03"]["cell"] == "mini__pad2"


def test_pads_closer_than_the_cell_width_fail(ring):
    tight = die()
    tight["pad_slots"][1]["center_um"] = [470, 32]
    report, _ = ring(die_doc=tight)
    assert codes(report) == ["chip.die_pad_pitch"]


def test_a_die_without_four_corners_fails(ring):
    doc = die()
    del doc["corner_slots"][2]
    report, _ = ring(die_doc=doc)
    assert codes(report) == ["chip.die_corners_missing"]


def test_a_cut_rail_is_caught_on_the_written_metal(ring):
    """A filler whose stream drops the VSS stripe: its LEF still claims it, so
    only the check of the written GDS can see the ring is open."""
    import klayout.db as kdb

    stream = ring.lib / "gds" / "mini_io.gds"
    layout = kdb.Layout()
    layout.read(str(stream))
    cell = layout.cell("mini__fill5")
    shapes = cell.shapes(layout.find_layer(42, 0))
    cut = [s for s in shapes.each() if s.bbox().bottom == 246000]
    assert cut
    for shape in cut:
        shapes.erase(shape)
    layout.write(str(stream))

    report, out = ring()
    assert report["status"] == "fail"
    assert set(codes(report)) == {
        "chip.ring_seam_discontinuity",
        "chip.ring_not_closed",
    }
    closed = [f for f in report["findings"] if f["code"] == "chip.ring_not_closed"]
    assert len(closed) == 1 and "VSS" in closed[0]["message"]
    # The artifacts stay for inspection, listed with their hashes.
    assert (out / "mini_chip_padring.gds").is_file() and len(report["outputs"]) == 4


def test_two_runs_write_identical_artifacts(ring):
    first, _ = ring()
    second, _ = ring()
    assert first["outputs"] == second["outputs"]
    assert first["stage_result"] == second["stage_result"]
