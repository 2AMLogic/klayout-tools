"""``blocks[].orientation`` quarter turns, ``rotate_90``/``rotate_270`` (#11831).

Point, direction and bbox math; the composed GDS instance and ports; placement
from the turned extents (``klt gen-compose`` and ``klt layout-plan``); and the
guard-ring checks, which must judge a turned ring on its placed sides.
"""

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen_compose import _parse_blocks, compose
from klayout_tools.gen_compose_base import (
    _ORIENTATION_KDB_ARGS,
    ORIENTATIONS,
    _apply_orientation_um,
    orient_bbox_um,
    orient_port,
    ring_side_as_generated,
    ring_side_as_placed,
)
from klayout_tools.gen_compose_routing import _ring_gap_ports, _ring_side_lines
from test_gen_compose import _DIFF_PAIR_GAP_E, _DIFF_PAIR_GAP_W, _gen_block
from test_gen_compose import pdk_root as pdk_root
from test_gen_compose_derived_frame import _compose as _compose_macro
from test_gen_compose_port_derivation import (
    ACCESS,
    _make_macro,
    _routed_access_request,
    _two_strip_macro,
)
from test_layout_plan_execute_placement_only import _execute, _inverter_request

pytestmark = pytest.mark.usefixtures("pdk_isolation")

QUARTER_TURNS = ("rotate_90", "rotate_270")
_ROOT = Path(__file__).resolve().parents[1]


def _turn(point, orientation):
    """The expected transform, written out independently of the code."""
    x, y = point
    return {"none": (x, y), "rotate_90": (-y, x), "rotate_270": (y, -x)}[orientation]


def _size(bbox):
    return bbox["x1"] - bbox["x0"], bbox["y1"] - bbox["y0"]


def _box(bbox):
    return [bbox[edge] for edge in ("x0", "y0", "x1", "y1")]


# -- point / direction / bbox math --------------------------------------------


@pytest.mark.parametrize(
    "orientation,expected", [("rotate_90", (-3.0, 10.0)), ("rotate_270", (3.0, -10.0))]
)
def test_point_transform_matches_kdb_trans(orientation, expected):
    assert _apply_orientation_um(10.0, 3.0, orientation) == expected
    rot, mirrx = _ORIENTATION_KDB_ARGS[orientation]
    got = kdb.Trans(rot, mirrx, 0, 0) * kdb.Point(10, 3)
    assert (got.x, got.y) == expected


@pytest.mark.parametrize("orientation,step", [("rotate_90", 90), ("rotate_270", 270)])
@pytest.mark.parametrize("direction", [0, 90, 180, 270])
def test_direction_advances_with_the_turn(orientation, step, direction):
    port = {"name": "D", "x_um": 1.0, "y_um": 2.0, "direction_deg": direction}
    assert orient_port(port, orientation)["direction_deg"] == (direction + step) % 360


@pytest.mark.parametrize("orientation", QUARTER_TURNS)
def test_bbox_swaps_width_and_height(orientation):
    bbox = {"x0": -1.0, "y0": -2.0, "x1": 5.0, "y1": 1.0}
    turned = orient_bbox_um(bbox, orientation)
    assert _size(turned) == (_size(bbox)[1], _size(bbox)[0])
    corners = [
        _turn((bbox[x], bbox[y]), orientation)
        for x in ("x0", "x1")
        for y in ("y0", "y1")
    ]
    xs, ys = zip(*corners, strict=True)
    assert _box(turned) == [min(xs), min(ys), max(xs), max(ys)]


@pytest.mark.parametrize("orientation", sorted(ORIENTATIONS))
def test_ring_side_mapping_follows_the_side_axis(orientation):
    outward = {"E": (1, 0), "N": (0, 1), "W": (-1, 0), "S": (0, -1)}
    for side, vector in outward.items():
        placed = ring_side_as_placed(side, orientation)
        x, y = _apply_orientation_um(*vector, orientation)
        assert (placed in ("E", "W")) == (y == 0)
        if orientation in QUARTER_TURNS:
            assert outward[placed] == (x, y)
        else:
            assert placed == side  # mirrors / 180 keep the port name's side
        assert ring_side_as_generated(placed, orientation) == side


@pytest.mark.parametrize(
    "orientation,lines,gap_side",
    [
        ("none", {"E": 5.0, "W": -5.0, "N": 2.0, "S": -2.0}, "E"),
        ("rotate_90", {"N": 5.0, "S": -5.0, "W": -2.0, "E": 2.0}, "N"),
        ("rotate_270", {"S": -5.0, "N": 5.0, "E": 2.0, "W": -2.0}, "S"),
    ],
)
def test_ring_side_lines_of_a_turned_ring(orientation, lines, gap_side):
    ring = {
        "TAP_W": (-5.0, 0.0),
        "TAP_N": (0.0, 2.0),
        "TAP_S": (0.0, -2.0),
        "GAP_E": (5.0, 0.0),
    }
    block = {
        "orientation": orientation,
        "ports": {
            name: orient_port(
                {"name": name, "x_um": x, "y_um": y, "width_um": 1.0}, orientation
            )
            for name, (x, y) in ring.items()
        },
    }
    assert _ring_side_lines(block) == lines
    assert list(_ring_gap_ports(block)) == [gap_side]


# -- composed GDS -------------------------------------------------------------


def _layer_region(layout, cell, layer, datatype):
    return kdb.Region(cell.begin_shapes_rec(layout.layer(layer, datatype)))


def _has_metal_at(layout, cell, port):
    x, y = (round(port[f"{axis}_um"] / layout.dbu) for axis in "xy")
    probe = kdb.Region(kdb.Box(x - 1, y - 1, x + 1, y + 1))
    layer = port["layer"]
    region = _layer_region(layout, cell, layer["layer"], layer["datatype"])
    return not region.interacting(probe).is_empty()


def _instance_boxes(layout, top):
    return [
        {"x0": b.left, "y0": b.bottom, "x1": b.right, "y1": b.top}
        for b in (inst.dbbox() for inst in top.each_inst())
    ]


@pytest.mark.parametrize("orientation", QUARTER_TURNS)
def test_compose_writes_a_turned_instance_of_the_same_cell(
    tmp_path, pdk_root, orientation
):
    report = _gen_block(tmp_path, pdk_root, "mos_array", "arr", rows=1, cols=3)
    source_box = report["bbox_um"]
    width, height = _size(source_box)
    assert width != pytest.approx(height)
    assert source_box["x0"] != 0.0 and source_box["y0"] != 0.0  # off-origin
    ports = [p for p in report["ports"] if p.get("layer")]
    output = tmp_path / "top.gds"
    offset = {"x": 10.0, "y": 20.0}
    response = compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [
                {"id": "a", "generator_report": report, "orientation": orientation}
            ],
            "placement": {
                "strategy": "explicit",
                "order": ["a"],
                "origins_um": {"a": offset},
            },
            "pins": [
                {"net": p["name"], "block": "a", "port": p["name"]} for p in ports
            ],
            "options": {"cell_name": "top", "output": str(output)},
        }
    )

    entry = response["blocks"][0]
    assert entry["orientation"] == orientation
    assert _size(entry["bbox_um"]) == pytest.approx((height, width))

    layout = kdb.Layout()
    layout.read(str(output))
    top = layout.cell("top")
    (inst,) = list(top.each_inst())
    assert inst.trans == kdb.Trans(
        1 if orientation == "rotate_90" else 3,
        False,
        round(offset["x"] / layout.dbu),
        round(offset["y"] / layout.dbu),
    )
    (written,) = _instance_boxes(layout, top)
    assert _box(written) == pytest.approx(_box(entry["bbox_um"]))

    # The instantiated cell is the source definition, neither turned nor
    # flattened: every layer matches the source stream unrotated.
    source = kdb.Layout()
    source.read(report["gds_path"])
    source_cell = source.cell(report["cell_name"])
    for index in source.layer_indexes():
        info = source.get_info(index)
        difference = _layer_region(
            layout, inst.cell, info.layer, info.datatype
        ) ^ _layer_region(source, source_cell, info.layer, info.datatype)
        assert difference.is_empty(), info

    reported = {p["name"]: p for p in response["ports"]}
    assert len(reported) == len(ports) > 0
    for port in ports:
        got = reported[port["name"]]
        x, y = _turn((port["x_um"], port["y_um"]), orientation)
        assert (got["x_um"], got["y_um"]) == pytest.approx(
            (x + offset["x"], y + offset["y"])
        )
        assert _has_metal_at(layout, top, got), port["name"]


@pytest.mark.parametrize("orientation", QUARTER_TURNS)
def test_navigable_regions_turn_with_the_ports(orientation):
    report = {
        "generator": "diff_pair",
        "cell_name": "c",
        "gds_path": "c.gds",
        "bbox_um": {"x0": -1.0, "y0": -1.0, "x1": 9.0, "y1": 3.0},
        "ports": [{"name": "D", "x_um": 7.0, "y_um": 0.5, "direction_deg": 0}],
        "navigable_regions": [{"x0_um": 6.0, "y0_um": 0.0, "x1_um": 8.0, "y1_um": 1.0}],
    }
    block = _parse_blocks(
        [{"id": "a", "generator_report": report, "orientation": orientation}]
    )["a"]
    (region,) = block["navigable_regions"]
    port = block["ports"]["D"]
    assert (port["x_um"], port["y_um"]) == _turn((7.0, 0.5), orientation)
    assert region["x0"] < port["x_um"] < region["x1"]
    assert region["y0"] < port["y_um"] < region["y1"]
    assert _size(region) == (1.0, 2.0)


@pytest.mark.parametrize("orientation", QUARTER_TURNS)
def test_derived_ports_composed_fields_turn_with_the_block(
    tmp_path, pdk_root, orientation
):
    origin = {"x": 500.0, "y": 300.0}
    response = _compose_macro(
        _two_strip_macro(tmp_path),
        tmp_path,
        pdk_root,
        origin,
        orientation=orientation,
        access=ACCESS,
        pins=[{"net": "A", "block": "m", "port": "A"}],
    )
    derived = response["blocks"][0]["derived_ports"][0]
    (port,) = response["ports"]

    def framed(x, y):
        x, y = _turn((x, y), orientation)
        return x + origin["x"], y + origin["y"]

    label = derived["label_um"]
    composed = derived["label_composed_um"]
    assert (composed["x"], composed["y"]) == pytest.approx(
        framed(label["x"], label["y"])
    )
    landing = derived["landing"]
    at = (landing["x_composed_um"], landing["y_composed_um"])
    assert at == pytest.approx(framed(landing["x_um"], landing["y_um"]))
    assert at == pytest.approx((port["x_um"], port["y_um"]))


@pytest.mark.parametrize("orientation", ("none",) + QUARTER_TURNS)
def test_label_derived_via_array_turns_with_the_metal(tmp_path, pdk_root, orientation):
    met1, via1 = (68, 20), (68, 44)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    strip = [(met1, (0.0, 0.0, 10.0, 0.6))]
    gds_a = _make_macro(tmp_path / "a", strip, [((68, 5), "A", 5.0, 0.3)])
    gds_b = _make_macro(tmp_path / "b", strip, [])
    output = tmp_path / "top.gds"
    request = _routed_access_request(gds_a, gds_b, pdk_root, [1, 3], output)
    for block in request["blocks"]:
        block["orientation"] = orientation
    origins = {"m": (0.0, 0.0), "n": (13.0, 0.0)}
    request["placement"] = {
        "strategy": "explicit",
        "order": ["m", "n"],
        "origins_um": {
            key: dict(zip("xy", _turn(at, orientation), strict=True))
            for key, at in origins.items()
        },
    }
    response = compose(request)
    assert response["unrouted_nets"] == [], _reason(response)

    layout = kdb.Layout()
    layout.read(str(output))
    top = layout.top_cell()
    landing = response["blocks"][0]["derived_ports"][0]["landing"]
    x, y = (round(landing[f"{a}_composed_um"] / layout.dbu) for a in "xy")
    window = kdb.Region(kdb.Box(x - 600, y - 600, x + 600, y + 600))
    cuts = _layer_region(layout, top, *via1) & window
    assert cuts.count() == 3
    # Three cuts in a line along the strip, wherever the strip now runs.
    box = cuts.bbox()
    assert (box.width() > box.height()) == (orientation == "none")
    assert (cuts - _layer_region(layout, top, *met1)).is_empty()


# -- placement from the turned extents ----------------------------------------


def _compose_blocks(tmp_path, pdk_root, blocks, placement):
    output = tmp_path / "placed.gds"
    response = compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": blocks,
            "placement": placement,
            "options": {"cell_name": "placed", "output": str(output)},
        }
    )
    layout = kdb.Layout()
    layout.read(str(output))
    return response, layout, layout.cell("placed")


@pytest.mark.parametrize("orientation", QUARTER_TURNS)
def test_row_of_turned_blocks_keeps_the_requested_spacing(
    tmp_path, pdk_root, orientation
):
    report = _gen_block(tmp_path, pdk_root, "mos_array", "arr", rows=1, cols=3)
    blocks = [
        {"id": name, "generator_report": report, "orientation": orientation}
        for name in ("a", "b")
    ]
    response, layout, top = _compose_blocks(
        tmp_path,
        pdk_root,
        blocks,
        {"strategy": "row", "order": ["a", "b"], "spacing_um": 1.0},
    )
    a, b = (block["bbox_um"] for block in response["blocks"])
    assert _size(a)[0] == pytest.approx(_size(report["bbox_um"])[1])
    assert b["x0"] - a["x1"] == pytest.approx(1.0)
    written = sorted(_instance_boxes(layout, top), key=lambda box: box["x0"])
    assert written[1]["x0"] - written[0]["x1"] == pytest.approx(1.0)


def test_array_of_a_turned_block_steps_in_the_composed_frame(tmp_path, pdk_root):
    report = _gen_block(tmp_path, pdk_root, "mos_array", "arr", rows=1, cols=3)
    height, width = _size(report["bbox_um"])
    response, layout, top = _compose_blocks(
        tmp_path,
        pdk_root,
        [{"id": "a", "generator_report": report, "orientation": "rotate_270"}],
        {
            "strategy": "array",
            "order": ["a"],
            "rows": 3,
            "cols": 1,
            "row_pitch_um": round(height + 1.0, 3),
            "col_pitch_um": 50.0,
        },
    )
    union = response["blocks"][0]["bbox_um"]
    assert _size(union) == pytest.approx((width, 3 * height + 2.0))
    (box,) = _instance_boxes(layout, top)
    assert _box(box) == pytest.approx(_box(union))


@pytest.mark.parametrize("orientation", QUARTER_TURNS)
def test_layout_plan_execute_places_a_turned_group_without_overlap(
    tmp_path, pdk_root, orientation
):
    request = _inverter_request(
        tmp_path, pdk_root, {"enabled": False}, p_orientation=orientation
    )
    groups = {g["id"]: g for g in _execute(tmp_path, request)["device_groups"]}
    n, p = groups["n"]["bbox_um"], groups["p"]["bbox_um"]
    assert _size(p) == pytest.approx((_size(n)[1], _size(n)[0]), abs=0.3)
    # Row spacing 1.0um, with the origin snapped up onto the 0.005um grid.
    assert 1.0 - 1e-9 <= p["x0"] - n["x1"] <= 1.005 + 1e-9
    assert p["y0"] == pytest.approx(n["y0"], abs=0.005)


def test_layout_plan_schema_enum_matches_orientations():
    schema = json.loads(
        (_ROOT / "docs/schemas/layout-plan-request.schema.json").read_text()
    )
    group = schema["properties"]["device_groups"]["items"]
    assert set(group["properties"]["orientation"]["enum"]) == ORIENTATIONS


# -- guard rings --------------------------------------------------------------


def _ringed_pair(tmp_path, pdk_root, orientation, a_params, b_params, name):
    """#434's two ringed pairs, a row wired drain to source, with the whole
    arrangement turned by ``orientation``. ``net.layer_role`` pins the route
    to the ring's own plane unless ``a_params`` is ``None``."""
    pinned = a_params is not None
    a = _gen_block(
        tmp_path,
        pdk_root,
        "diff_pair",
        f"a_{name}",
        mirror=True,
        splits=2,
        **(a_params or {}),
    )
    b = _gen_block(
        tmp_path, pdk_root, "diff_pair", f"b_{name}", mirror=False, splits=2, **b_params
    )
    # The unturned row: b sits 1um to the right of a.
    b_offset = (a["bbox_um"]["x1"] - b["bbox_um"]["x0"] + 1.0, 0.0)
    offsets = {"a": (0.0, 0.0), "b": b_offset}
    origins = {
        key: dict(zip("xy", _turn((round(x, 3), y), orientation), strict=True))
        for key, (x, y) in offsets.items()
    }
    net = {
        "net": "N1",
        "pins": [{"block": "a", "port": "M1_1_D"}, {"block": "b", "port": "Q1_1_S"}],
    }
    if pinned:
        net["layer_role"] = "metal"
    output = tmp_path / f"{name}.gds"
    report = compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [
                {"id": key, "generator_report": gen, "orientation": orientation}
                for key, gen in (("a", a), ("b", b))
            ],
            "placement": {
                "strategy": "explicit",
                "order": ["a", "b"],
                "origins_um": origins,
            },
            "connectivity": [net],
            "pins": [{"net": "VSS", "block": "a", "port": _a_tap(a)}],
            "routing": {"layer_role": "metal", "width_um": 0.17},
            "options": {"cell_name": name, "output": str(output)},
        }
    )
    return a, report, output


def _a_tap(report):
    return next(p["name"] for p in report["ports"] if p["name"].startswith("TAP_"))


def _reason(report):
    return " ".join(report["drc_hints"]["notes"])


@pytest.mark.parametrize("orientation", ("none",) + QUARTER_TURNS)
def test_route_passes_through_the_turned_ring_opening(tmp_path, pdk_root, orientation):
    a, report, output = _ringed_pair(
        tmp_path, pdk_root, orientation, _DIFF_PAIR_GAP_E, _DIFF_PAIR_GAP_W, "gap"
    )
    assert report["unrouted_nets"] == [], _reason(report)
    # Reported names are the port's own, whatever side the turn moved it to.
    assert [p["name"] for p in report["ports"]] == ["VSS"]
    assert a["ports"][-1]["name"] == "GAP_E"

    # The drawn wire stays clear of block a's ring metal.
    layout = kdb.Layout()
    layout.read(str(output))
    top = layout.cell("gap")
    merged = _layer_region(layout, top, 67, 20).merged()
    offsets = {b["id"]: b["offset_um"] for b in report["blocks"]}

    def polygon_at(name):
        port = next(p for p in a["ports"] if p["name"] == name)
        x, y = _turn((port["x_um"], port["y_um"]), orientation)
        x, y = x + offsets["a"]["x"], y + offsets["a"]["y"]
        at = (round(x / layout.dbu), round(y / layout.dbu))
        return merged.interacting(
            kdb.Region(kdb.Box(at[0] - 1, at[1] - 1, at[0] + 1, at[1] + 1))
        )

    ring, drain = polygon_at("TAP_N"), polygon_at("M1_1_D")
    assert not ring.is_empty() and not drain.is_empty()
    assert (ring & drain).is_empty()


@pytest.mark.parametrize(
    "orientation,placed_side",
    [("none", "E"), ("rotate_90", "N"), ("rotate_270", "S")],
)
def test_route_across_turned_ring_metal_is_rejected(
    tmp_path, pdk_root, orientation, placed_side
):
    # The opening is cut on a's north side; the route still leaves east.
    wrong = dict(_DIFF_PAIR_GAP_E, ring_gap_side="N", ring_gap_offset_um=0.0)
    _a, report, _output = _ringed_pair(
        tmp_path, pdk_root, orientation, wrong, _DIFF_PAIR_GAP_W, "wrong"
    )
    assert report["unrouted_nets"] == ["N1"]
    reason = _reason(report)
    assert f"block 'a''s ring on its {placed_side} side" in reason
    assert "params.ring_gap_side: 'E'" in reason


@pytest.mark.parametrize("orientation", QUARTER_TURNS)
def test_closed_turned_ring_is_still_rejected(tmp_path, pdk_root, orientation):
    _a, report, _output = _ringed_pair(
        tmp_path, pdk_root, orientation, {}, {}, "closed"
    )
    assert report["unrouted_nets"] == ["N1"]
    assert "has a closed guard/collector ring" in _reason(report)


@pytest.mark.parametrize("orientation", ("none",) + QUARTER_TURNS)
def test_higher_plane_still_flies_over_a_turned_closed_ring(
    tmp_path, pdk_root, orientation
):
    # Unpinned (#1960 / #6912): the clearance test reads all four ring lines.
    _a, report, _output = _ringed_pair(
        tmp_path, pdk_root, orientation, None, {}, "over"
    )
    assert report["unrouted_nets"] == [], _reason(report)
