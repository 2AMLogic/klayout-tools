"""Strict placement distinguishes decimal contact, actual overlap and bbox growth."""

import json

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.gen_compose import check_placement_overlap
from test_gen_compose import _write_library_gds, _write_offset_origin_library_gds
from test_gen_compose import pdk_root as pdk_root
from test_gen_compose_compact import (
    _compact,
    _instance_transforms,
    _mixed_blocks,
    _offsets,
    _placement,
    _read_top,
    _request,
    _routable_request,
    _run_cli,
)
from test_gen_compose_dbu import _write_place_and_route_style_gds
from test_gen_compose_dbu import both_pdk_root as both_pdk_root
from test_gen_compose_placement_gate import _gate_block

pytestmark = pytest.mark.usefixtures("pdk_isolation")


def _box(left, right):
    return {"x0": left, "x1": right, "y0": 0.0, "y1": 1.0}


def _run(tmp_path, pdk_root, blocks, placement):
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "pdk": {"variant": "sky130A", "root": str(pdk_root)},
                "blocks": blocks,
                "placement": placement,
                "options": {
                    "cell_name": "placed",
                    "output": str(tmp_path / "out.gds"),
                    "check_placement": True,
                },
            }
        )
    )
    return main(["gen-compose", str(request), "--format", "json"])


@pytest.mark.parametrize(
    "source,b_x",
    [("row", None), ("compact", None), ("origins_um", 0.5), ("target_bbox_um", 0.1)],
)
def test_decimal_edge_contact_after_translation(tmp_path, pdk_root, source, b_x):
    blocks = [
        {
            "id": name,
            "generator_report": _gate_block(
                tmp_path, name, _box(x0, x1), (x0, 0.0, x1, 1.0)
            ),
        }
        for name, x0, x1 in [("a", 0.0, 0.1), ("b", -0.4, 0.6)]
    ]
    placement = {"order": ["a", "b"]}
    if source in ("row", "compact"):
        placement.update(strategy=source, spacing_um=0.0)
    else:
        placement.update(strategy="explicit")
        placement[source] = {"a": {"x": 0, "y": 0}, "b": {"x": b_x, "y": 0}}
    assert _run(tmp_path, pdk_root, blocks, placement) == 0
    assert (tmp_path / "out.gds").is_file()


def test_compact_decimal_stack_contacts_the_exact_edge_under_the_strict_gate(
    tmp_path, pdk_root
):
    # a spans y 0.1..0.3: its height is exactly 0.2 um, which binary floats
    # subtract as 0.19999999999999998. Stacked under a at spacing 0 (#8880),
    # b's lower edge has to land on a's *exact* upper edge -- a hair lower is
    # a positive-area intersection for the gate.
    edges = ("x0", "y0", "x1", "y1")
    blocks = [
        {
            "id": name,
            "generator_report": _gate_block(
                tmp_path, name, dict(zip(edges, box, strict=True)), box
            ),
        }
        for name, box in [
            ("a", (0.0, 0.1, 0.3, 0.3)),
            ("b", (0.0, 0.0, 0.3, 0.2)),
            ("c", (0.0, 0.0, 0.1, 0.5)),
        ]
    ]
    placement = {"strategy": "compact", "order": ["a", "b", "c"], "spacing_um": 0.0}
    assert _run(tmp_path, pdk_root, blocks, placement) == 0
    assert (tmp_path / "out.gds").is_file()


@pytest.mark.parametrize("source", ["generator_report", "cell"])
@pytest.mark.parametrize("axis", ["x", "y"])
def test_invalid_box_produces_cli_error(tmp_path, pdk_root, capsys, source, axis):
    box = _box(0, 1)
    box[axis + "1"] = -1
    report = _gate_block(tmp_path, "a", box, (0, 0, 1, 1))
    block = (
        report
        if source == "generator_report"
        else {k: report[k] for k in ("gds_path", "cell_name", "bbox_um")}
    )
    code = _run(
        tmp_path,
        pdk_root,
        [{"id": "a", source: block}],
        {"strategy": "row", "order": ["a"]},
    )
    assert code == 1
    assert (
        "footprint of block 'a'"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert not (tmp_path / "out.gds").exists()


@pytest.mark.parametrize(
    "placement",
    [
        {"strategy": "row"},
        {"strategy": "compact"},
        {"strategy": "explicit", "origins_um": {"a": {"x": 0, "y": 0}}},
        {"strategy": "explicit", "target_bbox_um": {"a": {"x": 0, "y": 0}}},
        {
            "strategy": "array",
            "rows": 1,
            "cols": 1,
            "row_pitch_um": 1,
            "col_pitch_um": 1,
        },
    ],
)
@pytest.mark.parametrize(
    "source,edge,literal",
    [("cell", "x1", "1e309"), ("generator_report", "y0", "-" + "9" * 400)],
    ids=["overflowing-exponent", "oversized-integer"],
)
def test_out_of_range_bbox_edge_returns_json_error(
    tmp_path, pdk_root, capsys, placement, source, edge, literal
):
    report = _gate_block(tmp_path, "a", _box(0, 1), (0, 0, 1, 1))
    report["bbox_um"][edge] = "EDGE_LITERAL"
    if source == "cell":
        del report["generator"]
    output = tmp_path / "out.gds"
    request = _request(
        pdk_root,
        [{"id": "a", source: report}],
        {**placement, "order": ["a"]},
        output,
        options={"check_placement": True},
    )
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request).replace('"EDGE_LITERAL"', literal))

    assert main(["gen-compose", str(path), "--format", "json"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert f"blocks[0] (id 'a').{source}.bbox_um.{edge}" in message
    assert "finite" in message
    assert not output.exists()


@pytest.mark.parametrize("edge,sign", [("x0", -1), ("y0", -1), ("x1", 1), ("y1", 1)])
def test_growth_threshold_is_inclusive_on_each_edge(edge, sign):
    declared = {"x0": -2.0, "x1": 2.0, "y0": -2.0, "y1": 2.0}

    def check(distance):
        measured = {**declared, edge: declared[edge] + sign * distance}
        return check_placement_overlap({"a": declared}, {"a": measured})

    assert check(0.0001) == []
    assert len(check(0.00010001)) == 1


@pytest.mark.parametrize(
    "variant,expected_dbu,spacing,steps",
    [
        ("sky130A", 0.0005, 0.0004, 1),
        ("gf180mcuD", 0.001, 0.0004, 1),
        ("sky130A", 0.0005, 0.0011, 3),
        ("gf180mcuD", 0.001, 0.0011, 2),
    ],
)
def test_compact_subgrid_clearance_in_written_instances(
    tmp_path, both_pdk_root, capsys, variant, expected_dbu, spacing, steps
):
    # A and B stack beside T. The finest input and the PDK-required output
    # differ for gf180, so only the actual writer's grid works for both.
    blocks = []
    for name, height, dbu in [("a", 1, 0.001), ("b", 1, 0.0005), ("t", 3, 0.001)]:
        gds = _write_place_and_route_style_gds(
            tmp_path / f"{name}.gds", name, 1, height, dbu
        )
        blocks.extend(_mixed_blocks(gds, [name]))
    output = tmp_path / "compact.gds"
    request = _request(
        both_pdk_root,
        blocks,
        _compact(["a", "b", "t"], spacing),
        output,
        options={"check_placement": True},
    )
    request["pdk"]["variant"] = variant
    _run_cli(tmp_path, capsys, request, "compact")

    layout, top = _read_top(output)
    boxes = {inst.cell.name: inst.bbox() for inst in top.each_inst()}
    assert layout.dbu == expected_dbu
    assert boxes["b__b"].bottom - boxes["a__a"].top == steps
    assert boxes["t__t"].left - max(boxes[k].right for k in ("a__a", "b__b")) == steps


@pytest.fixture
def rotated_library_blocks(tmp_path):
    import klayout.db as kdb

    coarse = kdb.Layout()
    coarse.dbu = 0.01
    leaf = coarse.create_cell("leaf")
    leaf.shapes(coarse.layer(34, 0)).insert(kdb.Box(0, 0, 102, 102))
    coarse.create_cell("a").insert(
        kdb.CellInstArray(leaf.cell_index(), kdb.ICplxTrans(1, 45, False, 0, 0))
    )
    rotated = tmp_path / "rotated.gds"
    coarse.write(str(rotated))
    fine = _write_library_gds(tmp_path / "fine.gds", {"b": (1, 2), "t": (1, 8)})
    return _mixed_blocks(str(rotated), ["a"]) + _mixed_blocks(fine, ["b", "t"])


@pytest.mark.parametrize("gap_nm", [1, 4000])
def test_compact_reconciled_hierarchy_clearance_and_replay(
    tmp_path, pdk_root, capsys, rotated_library_blocks, gap_nm
):
    order = ["a", "b", "t"]
    output = tmp_path / "compact.gds"
    request = _request(
        pdk_root,
        rotated_library_blocks,
        _compact(order, gap_nm / 1000),
        output,
        options={"check_placement": True},
    )
    compact = _run_cli(tmp_path, capsys, request, "compact")
    layout, top = _read_top(output)
    boxes = {inst.cell.name: inst.bbox() for inst in top.each_inst()}
    a, b, t = (boxes[f"{name}__{name}"] for name in order)
    assert layout.dbu == 0.001
    assert (t.left - a.right, b.bottom - a.top) == (gap_nm, gap_nm)
    for block in compact["blocks"]:
        box = boxes[f"{block['id']}__{block['id']}"]
        assert block["bbox_um"] == {
            "x0": box.left / 1000,
            "y0": box.bottom / 1000,
            "x1": box.right / 1000,
            "y1": box.top / 1000,
        }

    replay_output = tmp_path / "replay.gds"
    request["options"]["output"] = str(replay_output)
    request["placement"] = {
        "strategy": "explicit",
        "order": order,
        "origins_um": _offsets(compact),
    }
    replay = _run_cli(tmp_path, capsys, request, "replay")
    assert _placement(compact) == _placement(replay)
    assert _instance_transforms(output) == _instance_transforms(replay_output)
    _, replay_top = _read_top(replay_output)
    assert {inst.cell.name: inst.bbox() for inst in replay_top.each_inst()} == boxes


def test_strict_gate_compares_declared_box_to_reconciled_hierarchy(
    tmp_path, pdk_root, capsys, rotated_library_blocks
):
    # A encloses its geometry on the source grid, but grows on the 1 nm grid.
    rotated_library_blocks[0]["cell"]["bbox_um"] = {
        "x0": -0.72,
        "y0": 0,
        "x1": 0.72,
        "y1": 1.44,
    }
    assert (
        _run(tmp_path, pdk_root, rotated_library_blocks, _compact(["a", "b", "t"], 4))
        == 1
    )
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "block 'a' measured footprint" in message
    assert "exceeds its declared bbox_um" in message
    assert not (tmp_path / "out.gds").exists()


def test_routed_compact_spacing_hint_matches_written_gaps(tmp_path, pdk_root, capsys):
    gds = _write_library_gds(
        tmp_path / "lib.gds", {"u1": (2.0, 1.2), "u2": (2.0, 1.2), "t": (2.0, 4.0)}
    )
    output = tmp_path / "compact.gds"
    request = _routable_request(
        pdk_root, gds, _compact(["u1", "u2", "t"], 1.0004), output
    )
    report = _run_cli(tmp_path, capsys, request, "routed")
    assert report["nets"][0]["routed"] is True

    layout, top = _read_top(output)
    boxes = {inst.cell.name: inst.bbox() for inst in top.each_inst()}
    x_gap = boxes["t__t"].left - boxes["u2__u2"].right
    y_gap = boxes["u2__u2"].bottom - boxes["u1__u1"].top
    assert layout.dbu == 0.001
    assert x_gap == y_gap == 1001
    assert report["drc_hints"]["min_spacing_um"] == pytest.approx(x_gap * layout.dbu)


@pytest.mark.parametrize("axis", ["x", "y"])
def test_compact_abutting_integer_dbu_edges(tmp_path, pdk_root, capsys, axis):
    sizes = dict(zip("abcd", [(w, 1) for w in (1.001, 1.025, 1.027, 1)], strict=True))
    if axis == "y":
        sizes = {name: (h, w) for name, (w, h) in sizes.items()}
        sizes["t"] = (1, 5)
    gds = _write_library_gds(tmp_path / "library.gds", sizes)
    output = tmp_path / "compact.gds"
    req = _request(
        pdk_root,
        _mixed_blocks(gds, sizes),
        _compact(sizes, 0),
        output,
        options={"check_placement": True},
    )
    compact = _run_cli(tmp_path, capsys, req, "compact")
    assert [_offsets(compact)[k][axis] for k in "abcd"] == [0, 1.001, 2.026, 3.053]
    _, top = _read_top(output)
    boxes = {inst.cell.name: inst.bbox() for inst in top.each_inst()}
    reported = {b["id"]: b["bbox_um"] for b in compact["blocks"]}
    for first, second in zip("abc", "bcd", strict=True):
        assert reported[first][axis + "1"] == reported[second][axis + "0"]
        a, b = boxes[f"{first}__{first}"], boxes[f"{second}__{second}"]
        assert (a.right == b.left) if axis == "x" else (a.top == b.bottom)


@pytest.mark.parametrize("axis", ["x", "y"])
def test_compact_offset_from_nonzero_corner_replays_through_strict_gate(
    tmp_path, pdk_root, capsys, axis
):
    cells = {"a": (0, 0, 0.1, 1), "b": (0.4, 0, 1, 1)}
    if axis == "y":
        cells = {name: (y, x, h, w) for name, (x, y, w, h) in cells.items()}
        cells["t"] = (0, 0, 1, 2)
    gds = _write_offset_origin_library_gds(tmp_path / "library.gds", cells)
    output = tmp_path / "compact.gds"
    request = _request(
        pdk_root,
        _mixed_blocks(gds, cells),
        _compact(cells, 0),
        output,
        options={"check_placement": True},
    )
    compact = _run_cli(tmp_path, capsys, request, "compact")
    origins = _offsets(compact)
    request["placement"] = {
        "strategy": "explicit",
        "order": list(cells),
        "origins_um": origins,
    }
    replay_output = tmp_path / "replay.gds"
    request["options"]["output"] = str(replay_output)
    replay = _run_cli(tmp_path, capsys, request, "replay")
    assert origins["b"][axis] == -0.3
    assert _placement(compact) == _placement(replay)
    assert _instance_transforms(output) == _instance_transforms(replay_output)


def test_compact_replays_with_nonterminating_grid_pitch(tmp_path, pdk_root, capsys):
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.dbu = 1 / 3000
    bounds = {"a": (-4, 3), "b": (-10, -1), "c": (-3, 5)}
    for name, (left, right) in bounds.items():
        layout.create_cell(name).shapes(layout.layer(34, 0)).insert(
            kdb.Box(left, 0, right, 3)
        )
    lib = tmp_path / "library.gds"
    layout.write(str(lib))
    output = tmp_path / "compact.gds"
    request = _request(
        pdk_root,
        _mixed_blocks(str(lib), bounds),
        _compact(bounds, 0),
        output,
        options={"check_placement": True},
    )
    compact = _run_cli(tmp_path, capsys, request, "compact")
    request["placement"] = {
        "strategy": "explicit",
        "order": list(bounds),
        "origins_um": _offsets(compact),
    }
    replay_output = tmp_path / "replay.gds"
    request["options"]["output"] = str(replay_output)
    replay = _run_cli(tmp_path, capsys, request, "replay")
    assert _placement(compact) == _placement(replay)
    assert _instance_transforms(output) == _instance_transforms(replay_output)
