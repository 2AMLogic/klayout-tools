"""``klt chip ring`` on the Chipathon 2026 die and the shipped
``gf180mcu_fd_io`` library against a real ``gf180mcuD`` install (issue
#11568): the acceptance criteria of ``docs/design/chip-assembly.md`` section
12, row 2b, end to end on ``examples/chip/eh_ring.json``.

Skipped when no ``gf180mcuD`` install resolves. The same behaviour on a
fabricated library is ``tests/test_chip_ring.py``.
"""

from __future__ import annotations

import collections
import json
import os
import re
from pathlib import Path

import pytest

from klayout_tools.chip_model import ORIENTATIONS, orient_box, placed_box, to_nm
from klayout_tools.chip_ring import run_ring
from klayout_tools.io_library_shapes import pin_shapes
from klayout_tools.io_library_stream import conductor_model
from klayout_tools.lef_header import parse_lef_header
from klayout_tools.pdk import PdkNotFoundError, find_pdk
from klayout_tools.place_and_route_gds_merge import read_routed_def
from klayout_tools.seam_check import run_seam_check

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = REPO_ROOT / "examples" / "chip"
PADRING_DEF = REPO_ROOT / "tests" / "data" / "chip" / "padring_chipathon2026_2935.def"


def _lef_dir() -> Path | None:
    try:
        info = find_pdk(variant="gf180mcuD")
    except PdkNotFoundError:
        return None
    libs_ref = info["assets"].get("libs_ref")
    if not libs_ref:
        return None
    path = Path(libs_ref) / "gf180mcu_fd_io" / "lef"
    return path if os.path.isdir(path) else None


pytestmark = pytest.mark.skipif(
    _lef_dir() is None,
    reason="needs a gf180mcuD install with libs.ref/gf180mcu_fd_io",
)


def _request(**changes) -> dict:
    document = json.loads((EXAMPLE / "eh_ring.json").read_text())
    document["die"]["path"] = str(EXAMPLE / "dies" / "chipathon2026_2935.json")
    document.update(changes)
    return document


def _build(directory: Path, document: dict) -> tuple[dict, Path]:
    path = directory / "request.json"
    path.write_text(json.dumps(document))
    return run_ring(str(path), str(directory / "out")), directory / "out"


@pytest.fixture(scope="module")
def ring(tmp_path_factory) -> tuple[dict, Path]:
    return _build(tmp_path_factory.mktemp("eh"), _request())


def _placements(text: str) -> dict[str, tuple[str, int, int, str]]:
    found = re.findall(
        r"-\s+(\S+)\s+(\S+)\s*\+\s*PLACED \( (\d+) (\d+) \)\s+(\S+) ;", text
    )
    return {name: (cell, int(x), int(y), o) for name, cell, x, y, o in found}


@pytest.fixture(scope="module")
def cells() -> dict[str, dict]:
    """Per cell: ``size`` in nm and LEF ``shapes`` by pin."""
    found = {}
    for path in _lef_dir().glob("gf180mcu_fd_io__*.lef"):
        text = path.read_text()
        shapes = pin_shapes(text)
        for macro in parse_lef_header(text)["macros"]:
            size = (
                to_nm(macro["width_um"], "w"),
                to_nm(macro["height_um"], "h"),
            )
            found[macro["name"]] = {"size": size, "shapes": shapes[macro["name"]]}
    return found


def test_the_five_pin_eh_request_writes_gds_def_and_netlist(ring):
    report, out = ring
    assert report["findings"] == []
    assert report["status"] == "pass"
    assert report["provenance"]["pdk"]["name"] == "gf180mcuD"
    assert {o["kind"] for o in report["outputs"]} == {"gds", "def", "verilog", "spice"}
    assert all((out / o["path"]).is_file() for o in report["outputs"])
    pads = {p["slot"]: p for p in report["stage_result"]["pads"]}
    assert [(pads[s]["cell"][16:], pads[s]["net"]) for s in ("W12", "W13")] == [
        ("dvdd", "core_DVDD"),
        ("dvss", "core_DVSS"),
    ]
    assert [(pads[s]["cell"][16:], pads[s]["net"]) for s in ("W14", "W15", "W16")] == [
        ("in_c", "clk"),
        ("bi_t", "dout"),
        ("asig_5p0", "vref"),
    ]


def test_slot_ch_succeeds_and_eh_with_ch_fails(tmp_path):
    document = _request()
    document["blocks"][0]["slot"] = "CH"
    (tmp_path / "ch").mkdir()
    assert _build(tmp_path / "ch", document)[0]["findings"] == []

    document["blocks"].append({**document["blocks"][0], "id": "eh", "slot": "EH"})
    (tmp_path / "both").mkdir()
    report, out = _build(tmp_path / "both", document)
    assert report["status"] == "fail" and not out.exists()
    assert {f["code"] for f in report["findings"]} == {
        "chip.pad_double_assigned",
        "chip.block_overlap",
    }


def test_every_pad_centre_equals_padrings(ring):
    """``padring``'s DEF gives the placement; the pad centre is the bond
    landing centre (37.5, 32) of the 75 x 350 um cell under it."""
    report, _ = ring
    oracle = {
        name: (x / 100, y / 100, o)
        for name, (_, x, y, o) in _placements(PADRING_DEF.read_text()).items()
        if not name.startswith("FILLER")
    }
    turned = {
        "N": (37.5, 32.0),
        "S": (37.5, 318.0),
        "E": (32.0, 37.5),
        "W": (318.0, 37.5),
    }
    result = report["stage_result"]
    assert len(result["pads"]) == 88
    for pad in result["pads"]:
        x, y, orientation = oracle[pad["slot"]]
        dx, dy = turned[orientation]
        assert pad["pad_center_um"] == pytest.approx([x + dx, y + dy], abs=0.005)
    ours = {
        row["slot"]: (*row["origin_um"], row["orientation"])
        for row in result["pads"] + result["corners"]
    }
    assert ours == oracle


def test_seam_check_passes_on_all_four_sides(ring):
    """An independent ``klt seam-check`` of the delivered stream: the two VSS
    stripes, which no breaker cuts, run solid along every side and into both
    corners (the stage itself checks every rail between its breaks)."""
    report, out = ring
    bands = []
    for low, high in ((246.01, 252.99), (318.01, 324.99)):
        bands += [
            (354.5, low, 2580.5, high),
            (354.5, 2935 - high, 2580.5, 2935 - low),
            (low, 354.5, high, 2580.5),
            (2935 - high, 354.5, 2935 - low, 2580.5),
        ]
    for layer in (42, 46, 81):
        result = run_seam_check(
            str(out / "eh_demo_padring.gds"), layer=(layer, 0), bands_um=bands
        )
        assert result["status"] == "pass", result["violations"][:3]


def test_breakers_appear_only_at_the_domain_boundaries(ring):
    report, _ = ring
    # The domain is W12..W16; the ring walks the west side downwards.
    assert report["stage_result"]["breaks"] == [
        {"after_slot": "W17", "cell": "gf180mcu_fd_io__brk5"},
        {"after_slot": "W12", "cell": "gf180mcu_fd_io__brk5"},
    ]


def test_each_gap_equals_its_fillers_widths(ring, cells):
    report, out = ring
    placed = _placements((out / "eh_demo.def").read_text())
    sides: dict[str, list] = collections.defaultdict(list)
    for name, (cell, x, y, orientation) in placed.items():
        box = orient_box((0, 0, *cells[cell]["size"]), orientation)
        x1, y1 = x + box[2] - box[0], y + box[3] - box[1]
        for side, touches, span in (
            ("S", y == 0, (x, x1)),
            ("E", x1 == 2935000, (y, y1)),
            ("N", y1 == 2935000, (x, x1)),
            ("W", x == 0, (y, y1)),
        ):
            if touches:
                sides[side].append((*span, name))
    for side, held in sides.items():
        held.sort()
        assert held[0][0] == 0 and held[-1][1] == 2935000, side
        assert all(a[1] == b[0] for a, b in zip(held, held[1:], strict=False)), side
    fillers = {f["cell"][16:]: f["count"] for f in report["stage_result"]["fillers"]}
    # 92 gaps of 25 um: 10 + 10 + 5, a breaker standing in for two of the 5s.
    assert fillers == {"fill10": 184, "fill5": 90}


def test_a_gap_with_a_remainder_fails_naming_side_and_width(tmp_path):
    die = json.loads((EXAMPLE / "dies" / "chipathon2026_2935.json").read_text())
    slot = next(s for s in die["pad_slots"] if s["name"] == "S02")
    slot["center_um"] = [517.55, 32]
    (tmp_path / "die.json").write_text(json.dumps(die))
    report, _ = _build(tmp_path, _request(die={"path": "die.json"}))
    first = report["findings"][0]
    assert first["code"] == "chip.ring_gap_not_decomposable"
    assert "side S" in first["message"] and "25.05 um wide" in first["message"]
    assert "0.05 um remains" in first["message"]


def test_the_def_reread_reproduces_every_component_origin(ring, cells):
    import klayout.db as kdb

    _, out = ring
    placed = _placements((out / "eh_demo.def").read_text())
    lefs = sorted(str(p) for p in _lef_dir().glob("gf180mcu_fd_io__*.lef"))
    layout, _ = read_routed_def(str(out / "eh_demo.def"), lefs, None, None)
    read = {}
    for inst in layout.top_cell().each_inst():
        box = kdb.Box(0, 0, *cells[inst.cell.name]["size"]).transformed(inst.trans)
        turned = (inst.trans.angle, inst.trans.is_mirror())
        read[inst.property(1)] = (inst.cell.name, box.left, box.bottom, turned)
    assert len(read) == len(placed) == 368
    assert read == {
        name: (cell, x, y, ORIENTATIONS[orientation])
        for name, (cell, x, y, orientation) in placed.items()
    }


def _netlist_cards(text: str) -> dict[str, dict[str, str]]:
    """``{instance: {pin: net}}`` of the ring's SPICE."""
    stubs, cards = {}, {}
    for line in text.replace("\n+", "").splitlines():
        tokens = line.split()
        if tokens and tokens[0] == ".SUBCKT":
            stubs[tokens[1]] = tokens[2:]
        elif tokens and tokens[0].startswith("X"):
            cards[tokens[0][1:]] = dict(
                zip(stubs[tokens[-1]], tokens[1:-1], strict=True)
            )
    return cards


def _extract_metal(model, gds: Path, top_name: str):
    """``(extractor, {LEF layer: region})`` of the stream's metal and vias."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds))
    top = layout.cell(top_name)
    extractor = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top, []))
    layers = {}
    for conductor in model.conductors:
        index = layout.find_layer(*conductor.drawing)
        if index is not None:
            layers[conductor.lef_layer] = extractor.make_polygon_layer(
                index, conductor.lef_layer
            )
            extractor.connect(layers[conductor.lef_layer])
    for via in model.vias:
        index = layout.find_layer(*via.drawing)
        if index is not None:
            region = extractor.make_polygon_layer(index, via.lef_layer)
            extractor.connect(region)
            for name in via.between:
                extractor.connect(region, layers[name])
    extractor.extract_netlist()
    # The layout and its shape iterator must outlive the probes.
    return extractor, layers, layout


def test_the_netlists_rail_nets_are_the_metals(ring, cells):
    """Metal-and-vias connectivity of the written ring: each supply net of the
    netlist is one net of the stream, and no two are the same one."""
    import klayout.db as kdb

    report, out = ring
    model = conductor_model(find_pdk(variant="gf180mcuD"))
    extractor, layers, _layout = _extract_metal(
        model, out / "eh_demo_padring.gds", "eh_demo_padring"
    )

    cards = _netlist_cards((out / "eh_demo_padring.spice").read_text())
    extracted: dict[str, set] = collections.defaultdict(set)
    for name, (cell, x, y, orientation) in _placements(
        (out / "eh_demo.def").read_text()
    ).items():
        for pin, shapes in cells[cell]["shapes"].items():
            if pin not in ("DVDD", "DVSS", "VDD", "VSS"):
                continue
            if cards[name][pin].endswith("_nc"):
                continue
            for shape in shapes:
                box = tuple(to_nm(v, cell) for v in shape["bbox_um"])
                box = placed_box(box, cells[cell]["size"], orientation, (x, y))
                point = kdb.DPoint((box[0] + box[2]) / 2000, (box[1] + box[3]) / 2000)
                net = extractor.probe_net(layers[shape["layer"]], point)
                assert net is not None, (name, pin)
                extracted[cards[name][pin]].add(net.cluster_id)
    segments = report["stage_result"]["rail_segments"]
    assert set(extracted) == {s["net"] for s in segments}
    assert set(extracted) == {
        "core_DVDD",
        "core_DVSS",
        "FLOAT_DVDD__1",
        "FLOAT_DVSS__1",
        "FLOAT_VDD__1",
    }
    assert all(len(nets) == 1 for nets in extracted.values()), extracted
    assert len(set().union(*extracted.values())) == len(extracted)
