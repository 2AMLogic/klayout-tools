"""``klt chip ring`` on a split-bondpad I/O library (issue #12385): the written
stream, DEF, netlist and report of a passing ring, and the ring-stage findings.
The load-time rules are ``tests/test_io_library_split_pad.py``; the fabricated
library is ``helpers/chip_split_pad_fixtures.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.chip_ring_fixtures import codes
from helpers.chip_ring_fixtures import ring as ring
from helpers.chip_split_pad_fixtures import (
    CENTRE_UM,
    MARGIN,
    PASSIV,
    companion_block,
    draw_terminals,
    split_die,
    write_companion,
)
from helpers.chip_split_pad_fixtures import split_ring as split_ring
from helpers.io_library_fixtures import MET5, RAILS
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.io_library_stream import conductor_model, ties_accesses
from klayout_tools.pdk import find_pdk

REPO_ROOT = Path(__file__).resolve().parent.parent
TOP = "mini_chip_padring"
_DEF_PIN = re.compile(
    r"^- (\S+) \+ NET (\S+) .*\n  \+ LAYER (\S+) \( 0 0 \) \( (\d+) (\d+) \)\n"
    r"  \+ PLACED \( (-?\d+) (-?\d+) \) N ;",
    re.M,
)


def _mirrored() -> dict:
    """The split die with a mirrored slot on two of its sides."""
    doc = split_die()
    for slot in doc["pad_slots"]:
        if slot["name"] in ("S02", "E01", "W03"):
            slot["mirror"] = True
    return doc


class _Stream:
    """The written ring stream."""

    def __init__(self, out: Path):
        import klayout.db as kdb

        self.kdb = kdb
        self.layout = kdb.Layout()
        self.layout.read(str(out / f"{TOP}.gds"))
        self.top = self.layout.cell(TOP)

    def instances(self, cell: str) -> list:
        return [i.dtrans for i in self.top.each_inst() if i.cell.name == cell]

    def shapes(self, cell, layer):
        index = self.layout.find_layer(*layer)
        return self.kdb.Region(cell.begin_shapes_rec(index))

    def opening(self, trans):
        """The opening of the ``bondpad`` instance placed by ``trans``, um."""
        shapes = self.shapes(self.layout.cell("bondpad"), PASSIV)
        return shapes.bbox().to_dtype(self.layout.dbu).transformed(trans)

    def point(self, x: float, y: float):
        return self.kdb.DPoint(x, y).to_itype(self.layout.dbu)

    def metal_at(self, x: float, y: float):
        """The merged Metal5 polygon of the whole ring covering ``(x, y)``."""
        hits = [
            p
            for p in self.shapes(self.top, MET5).merged().each()
            if p.inside(self.point(x, y))
        ]
        assert len(hits) == 1, (x, y)
        return hits[0]


def _cell_instance(stream: _Stream, row: dict):
    """The transform of ``row``'s I/O cell instance: the one whose companion
    centre lands on the reported pad centre."""
    hits = []
    for trans in stream.instances(row["cell"]):
        at = trans * stream.kdb.DPoint(*CENTRE_UM)
        if [round(at.x, 6), round(at.y, 6)] == row["pad_center_um"]:
            hits.append(trans)
    assert len(hits) == 1, row["slot"]
    return hits[0]


def test_each_companion_stands_outward_centred_on_its_slot(split_ring):
    report, out = split_ring(die_doc=_mirrored())
    assert report["findings"] == [] and report["status"] == "pass"
    stream = _Stream(out)
    companions = stream.instances("bondpad")
    pads = report["stage_result"]["pads"]
    assert len(companions) == len(pads) == 12
    slots = {s["name"]: s for s in split_die()["pad_slots"]}
    orientations = set()
    for row in pads:
        centre = slots[row["slot"]]["center_um"]
        assert row["pad_center_um"] == centre, row["slot"]
        orientations.add(row["orientation"])

        placed = row["bond_companion"]
        assert placed["cell"] == "bondpad"
        assert placed["orientation"] == row["orientation"]
        mine = [t for t in companions if [t.disp.x, t.disp.y] == placed["position_um"]]
        assert len(mine) == 1, row["slot"]
        opening = stream.opening(mine[0])
        assert [opening.center().x, opening.center().y] == pytest.approx(centre)

        # outward: the opening is wholly between the die edge and the cell
        cell = _cell_instance(stream, row)
        inner = cell * stream.kdb.DBox(0, 0, 75, 350)
        side = row["slot"][0]
        assert {
            "S": opening.top < inner.bottom,
            "N": opening.bottom > inner.top,
            "W": opening.right < inner.left,
            "E": opening.left > inner.right,
        }[side], row["slot"]

        # one conductor under the opening and at the cell's edge terminal
        terminal = cell * stream.kdb.DPoint(37.5, 1.5)
        under = stream.metal_at(*centre)
        assert under.inside(stream.point(terminal.x, terminal.y)), row["slot"]
    assert {"N", "W", "S", "E", "FN", "FW", "FE"} <= orientations


def test_two_runs_write_identical_artifacts(split_ring):
    first, _ = split_ring()
    second, _ = split_ring()
    assert first["status"] == "pass", first["findings"]
    assert first["outputs"] == second["outputs"]
    assert first["stage_result"] == second["stage_result"]


def test_the_def_pin_is_the_companion_landing(split_ring):
    report, out = split_ring(die_doc=_mirrored())
    assert report["status"] == "pass", report["findings"]
    pins = {
        m[0]: (m[1], m[2], *map(int, m[3:]))
        for m in _DEF_PIN.findall((out / "mini_chip.def").read_text())
    }
    for row in report["stage_result"]["pads"]:
        net, layer, width, height, x, y = pins[row["net"]]
        assert (net, layer) == (row["net"], "Metal5")
        assert (width, height) == (50000, 50000)
        assert [(x + width / 2) / 1000, (y + height / 2) / 1000] == row["pad_center_um"]
    # the companions are physical metal: DEF components stay the library's cells
    assert "bondpad" not in (out / "mini_chip.def").read_text()


def test_nets_core_access_and_rails_match_the_integrated_ring(ring, split_ring):
    integrated, integrated_out = ring()
    split, split_out = split_ring()
    assert split["status"] == integrated["status"] == "pass", split["findings"]

    for name in (f"{TOP}.v", f"{TOP}.spice"):
        assert (split_out / name).read_text() == (integrated_out / name).read_text()
    for key in ("rail_segments", "fillers", "breaks"):
        assert split["stage_result"][key] == integrated["stage_result"][key]

    def moved(value: float) -> float:
        return round(value + MARGIN, 6)

    before = integrated["stage_result"]["pads"]
    after = split["stage_result"]["pads"]
    for one, two in zip(before, after, strict=True):
        assert (two["slot"], two["cell"], two["net"]) == (
            one["slot"],
            one["cell"],
            one["net"],
        )
        assert two["origin_um"] == [moved(v) for v in one["origin_um"]]
        assert two["core_terminals"] == [
            {**t, "x": moved(t["x"]), "y": moved(t["y"])} for t in one["core_terminals"]
        ]


def test_a_split_supply_pad_still_feeds_its_rail(split_ring):
    report, out = split_ring()
    assert report["status"] == "pass", report["findings"]
    stream = _Stream(out)
    model = conductor_model(find_pdk(variant="gf180mcuD", root=split_ring.root))
    rows = {row["slot"]: row for row in report["stage_result"]["pads"]}

    def ties(slot: str, rail: str) -> bool:
        row = rows[slot]
        x, y = row["pad_center_um"]
        cell = _cell_instance(stream, row)
        _, y0, _, y1 = RAILS[rail]
        box = cell * stream.kdb.DBox(5, y0, 70, y1)
        return ties_accesses(
            stream.layout,
            TOP,
            model,
            [("Metal5", [x - 1, y - 1, x + 1, y + 1])],
            [("Metal3", [box.left, box.bottom, box.right, box.top])],
        )

    assert ties("W01", "DVDD")
    assert ties("W02", "DVSS")
    assert not ties("W03", "DVDD")  # the signal pad's net stays its own


def test_the_envelope_validates_against_the_design_note_result_schema(split_ring):
    jsonschema = pytest.importorskip("jsonschema")
    note = (REPO_ROOT / "docs" / "design" / "chip-assembly.md").read_text()
    schema = next(
        block
        for block in map(json.loads, re.findall(r"```json\n(.*?)```", note, re.S))
        if block.get("title") == "klt chip result"
    )
    report, _ = split_ring()
    jsonschema.Draft202012Validator(schema).validate(report)
    roles = [entry["role"] for entry in report["inputs"]]
    assert roles.count("companion_gds") == 1


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"opening": []}, "chip.bond_opening_missing"),
        (
            {"opening": [(-20, -20), (20, -20), (20, 20), (-20, 20)]},
            "chip.bond_opening_undersized",
        ),
    ],
    ids=["missing", "undersized"],
)
def test_a_bad_companion_opening_stops_the_ring_naming_the_cell(
    split_ring, changes, code
):
    write_companion(split_ring.companion, **changes)
    report, out = split_ring()
    assert report["status"] == "fail" and set(codes(report)) == {code}
    named = [f["subjects"][0] for f in report["findings"]]
    assert named == [
        {"kind": "cell", "name": name}
        for name in ("mini__pad", "mini__pwr", "mini__gnd")
    ]
    assert report["outputs"] == [] and not out.exists()


def test_a_broken_placed_seam_fails_naming_the_slots(split_ring):
    """``mini__pad``'s drawn terminal stops 1 um short of the edge its LEF
    claims: only the written ring can show the companion does not reach it."""
    draw_terminals(
        split_ring.lib / "gds" / "mini_io.gds",
        cells=("mini__pad",),
        strip=(5.0, 1.0, 70.0, 3.0),
    )
    report, out = split_ring()
    assert report["status"] == "fail"
    assert set(codes(report)) == {"chip.bond_seam_open"}
    slots = {
        row["slot"]
        for row in report["stage_result"]["pads"]
        if row["cell"] == "mini__pad"
    }
    named = {f["subjects"][0]["name"] for f in report["findings"]}
    assert named == slots and "W03" in slots and len(report["findings"]) == len(slots)
    assert report["findings"][0]["subjects"][1]["name"] == "mini__pad"
    assert report["findings"][0]["location_um"] is not None
    # as for a cut rail, the artifacts stay for inspection
    assert (out / f"{TOP}.gds").is_file() and len(report["outputs"]) == 4


def test_companions_wider_than_the_pitch_are_refused(split_ring):
    write_companion(split_ring.companion, metal=(90.0, 60.0))
    report, out = split_ring()
    assert report["status"] == "fail"
    assert set(codes(report)) == {"chip.die_pad_pitch"}
    assert [s["name"] for s in report["findings"][0]["subjects"]] == ["S01", "S02"]
    assert not out.exists()


def test_a_companion_past_the_die_edge_is_refused(split_ring):
    report, out = split_ring(die_doc=split_die(margin=50.0))
    assert report["status"] == "fail"
    assert set(codes(report)) == {"chip.die_pad_outside"}
    assert len(report["findings"]) == 12 and not out.exists()


def test_a_companion_in_the_library_stream_and_a_finer_grid_one(split_ring):
    import klayout.db as kdb

    stream = split_ring.lib / "gds" / "mini_io.gds"
    fine = write_companion(split_ring.tmp / "fine.gds", cell="fine_pad", dbu=0.0005)
    own = write_companion(split_ring.tmp / "own.gds", cell="own_pad")
    layout = kdb.Layout()
    layout.read(str(stream))
    source = kdb.Layout()
    source.read(str(own))
    layout.create_cell("own_pad").copy_tree(source.cell("own_pad"))
    layout.write(str(stream))

    library = split_ring.library
    library["bond_landing"]["companion"] = companion_block(stream, cell="own_pad")
    library["cells"][0]["bond_landing"] = {  # mini__pad overrides the default
        "layer": "Metal5",
        "min_side_um": 3,
        "companion": companion_block(fine, cell="fine_pad"),
    }
    report, out = split_ring()
    assert report["status"] == "pass", report["findings"]
    written = _Stream(out)
    pads = report["stage_result"]["pads"]
    assert len(written.instances("fine_pad")) == sum(
        p["cell"] == "mini__pad" for p in pads
    )
    assert len(written.instances("own_pad")) == 2  # the two supply pads
    fine_cell = written.layout.cell("fine_pad")
    assert fine_cell.dbbox().width() == 60.0  # rescaled, not reinterpreted
    companion_inputs = [e for e in report["inputs"] if e["role"] == "companion_gds"]
    assert [e["name"] for e in companion_inputs] == ["fine.gds"]
