"""Compact placement stacks mixed-size blocks into columns (#8880).

``placement.strategy: "compact"`` derives every block's origin from its
oriented footprint and the declared ``spacing_um`` -- the caller supplies no
``origins_um``. The three-cell fixture from the issue (two short blocks A/B
beside a tall block T) is the measurable first case: a ``"row"`` occupies
168 x 80 um, ``"compact"`` fits 104 x 80 um -- the outline the issue's
hand-written ``"explicit"`` placement reaches -- and its reported offsets
replay verbatim as ``"explicit"`` origins.
"""

import json
from itertools import permutations

import pytest

from klayout_tools.cli import main
from klayout_tools.gen_compose import _ORIENTATION_KDB_ARGS, GenComposeError, compose
from klayout_tools.gen_compose_compact import compute_compact_offsets
from test_gen_compose import (
    _composed_li1_boxes_um,
    _library_cell_ports,
    _write_library_gds,
    _write_offset_origin_library_gds,
)
from test_gen_compose import (
    _isolate as _isolate,
)
from test_gen_compose import (
    pdk_root as pdk_root,
)

SIZES = {"A": (60, 36), "B": (60, 36), "T": (40, 80)}
SPACING_UM = 4.0
IDENTITY_LINEAR = ((1, 0), (0, 1))
ABT_OFFSETS = {
    "A": {"x": 0.0, "y": 0.0},
    "B": {"x": 0.0, "y": 40.0},
    "T": {"x": 64.0, "y": 0.0},
}


def _box(x0, y0, x1, y1):
    return {"x0": float(x0), "y0": float(y0), "x1": float(x1), "y1": float(y1)}


def _mixed_bboxes():
    return {name: _box(0, 0, width, height) for name, (width, height) in SIZES.items()}


def _axis_gap_um(a, b):
    """Signed separation on the one axis the two footprints are apart on."""
    return max(
        a["x0"] - b["x1"], b["x0"] - a["x1"], a["y0"] - b["y1"], b["y0"] - a["y1"]
    )


def _write_mixed_fixture(path):
    """The issue's own three-cell stream: 1 nm dbu, one rectangle on 34/0."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.dbu = 0.001
    layer = layout.layer(34, 0)
    for name, (width_um, height_um) in SIZES.items():
        layout.create_cell(name).shapes(layer).insert(
            kdb.Box(0, 0, int(width_um * 1000), int(height_um * 1000))
        )
    layout.write(str(path))
    return str(path)


def _mixed_blocks(gds, names=SIZES):
    return [
        {"id": name, "cell": {"gds_path": gds, "cell_name": name, "ports": []}}
        for name in names
    ]


def _request(pdk_root, blocks, placement, output, options=(), **extra):
    return {
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "blocks": blocks,
        "placement": placement,
        "options": {"cell_name": "compact_0", "output": str(output), **dict(options)},
        **extra,
    }


def _compact(order, spacing=SPACING_UM, **extra):
    return {"strategy": "compact", "order": list(order), "spacing_um": spacing, **extra}


def _run_cli(tmp_path, capsys, request, name):
    """Run one request through the CLI; return its JSON report."""
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(request))
    assert main(["gen-compose", str(path), "--format", "json"]) == 0
    return json.loads(capsys.readouterr().out)


def _read_top(gds_path, cell_name="compact_0"):
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds_path))
    top = layout.cell(cell_name)
    assert top is not None, f"no cell '{cell_name}' in {gds_path}"
    return layout, top


def _linear_signature(trans):
    """Images of the unit vectors under ``trans``'s rotation/mirror part.

    GDS read-back may re-encode a mirrored ``kdb.Trans`` with a different
    ``(rot, mirrx)`` pair than it was written with, so compare behaviour.
    """
    import klayout.db as kdb

    return tuple(
        (v.x, v.y) for v in (trans * kdb.Vector(1, 0), trans * kdb.Vector(0, 1))
    )


def _instance_transforms(gds_path):
    """``{sub-cell name: (dx_um, dy_um, linear)}`` -- the written ``kdb.Trans``."""
    layout, top = _read_top(gds_path)
    return {
        inst.cell.name: (
            inst.trans.disp.x * layout.dbu,
            inst.trans.disp.y * layout.dbu,
            _linear_signature(inst.trans),
        )
        for inst in top.each_inst()
    }


def _li1_paths_um(gds_path):
    """Every li1 (67/20) path drawn under the top cell, as flat ``[x, y, ...]``."""
    layout, top = _read_top(gds_path)
    return sorted(
        [
            c
            for pt in shape.path.each_point()
            for c in (pt.x * layout.dbu, pt.y * layout.dbu)
        ]
        for shape in top.shapes(layout.layer(67, 20)).each()
        if shape.is_path()
    )


def _offsets(report):
    return {block["id"]: block["offset_um"] for block in report["blocks"]}


def _placement(report):
    """Per-ID offsets, per-block placed boxes and the outline of one report."""
    return _offsets(report), [b["bbox_um"] for b in report["blocks"]], report["bbox_um"]


def _assert_each_close(actual, expected):
    assert len(actual) == len(expected)
    for a, e in zip(actual, expected, strict=True):
        assert a == pytest.approx(e)


# --------------------------------------------------------------------------- #
# compute_compact_offsets() -- pure placement math
# --------------------------------------------------------------------------- #


def test_compute_compact_offsets_stacks_short_blocks_beside_the_tall_one():
    offsets = compute_compact_offsets(
        ["A", "B", "T"], _mixed_bboxes(), SPACING_UM, 0.001
    )
    # T's 80 um is the column height; A (36) + gap (4) + B (36) = 76 fits
    # beside it, and the 60 um column sits 4 um west of T.
    assert offsets == ABT_OFFSETS


def test_compute_compact_offsets_takes_the_first_column_with_room():
    # B fits under A even though T opened a second column in between: a
    # first-fit, not a "new column and never look back" fill.
    offsets = compute_compact_offsets(
        ["A", "T", "B"], _mixed_bboxes(), SPACING_UM, 0.001
    )
    assert offsets == ABT_OFFSETS


def test_compute_compact_offsets_is_deterministic_and_follows_the_declared_order():
    bboxes = _mixed_bboxes()
    first = compute_compact_offsets(["T", "B", "A"], bboxes, SPACING_UM, 0.001)
    assert first == compute_compact_offsets(["T", "B", "A"], bboxes, SPACING_UM, 0.001)
    # T leads, so T's 40 um column is first and the A/B column sits 44 um east.
    assert first == {
        "T": {"x": 0.0, "y": 0.0},
        "B": {"x": 44.0, "y": 0.0},
        "A": {"x": 44.0, "y": 40.0},
    }


def test_compute_compact_offsets_zero_spacing_lets_footprints_touch():
    offsets = compute_compact_offsets(["A", "B", "T"], _mixed_bboxes(), 0.0, 0.001)
    assert offsets == {
        "A": {"x": 0.0, "y": 0.0},
        "B": {"x": 0.0, "y": 36.0},
        "T": {"x": 60.0, "y": 0.0},
    }


def test_compute_compact_offsets_sums_decimal_edges_exactly():
    # a spans y 0.1..0.3: its height is exactly 0.2 um, but 0.3 - 0.1 in
    # binary floats is 0.19999999999999998. Under zero spacing b's lower
    # edge must land on a's *exact* upper edge -- a hair lower is a
    # positive-area overlap for options.check_placement.
    bboxes = {
        "a": _box(0, 0.1, 0.3, 0.3),
        "b": _box(0, 0, 0.3, 0.2),
        "c": _box(0, 0, 0.1, 0.5),
    }
    offsets = compute_compact_offsets(["a", "b", "c"], bboxes, 0.0, 0.001)
    assert str(offsets["b"]["y"]) == "0.2"
    assert offsets == {
        "a": {"x": 0.0, "y": -0.1},
        "b": {"x": 0.0, "y": 0.2},
        "c": {"x": 0.3, "y": 0.0},
    }


def test_compute_compact_offsets_encloses_off_grid_declarations():
    # A's x spans -0.2..1.2 nm. Its enclosing grid box is -1..2 nm, so
    # placing B beside it with a 0.4 nm gap uses the next grid line at 4 nm.
    boxes = {"a": _box(-0.0002, 0, 0.0012, 1), "b": _box(0, 0, 1, 1)}
    offsets = compute_compact_offsets(["a", "b"], boxes, 0.0004, 0.001)
    assert offsets == {"a": {"x": 0.001, "y": 0.0}, "b": {"x": 0.004, "y": 0.0}}


# --------------------------------------------------------------------------- #
# compose() -- "compact" placement.strategy
# --------------------------------------------------------------------------- #


ORDERS = [list(p) for p in sorted(permutations(SIZES))]


@pytest.mark.parametrize("order", ORDERS)
def test_compose_compact_fits_the_mixed_fixture_in_104x80_for_every_order(
    tmp_path, pdk_root, order
):
    gds = _write_mixed_fixture(tmp_path / "mixed.gds")
    output = tmp_path / "mixed_out.gds"
    report = compose(
        _request(
            pdk_root,
            _mixed_blocks(gds, order),
            _compact(order),
            output,
            options={"check_placement": True},
        )
    )

    assert [block["id"] for block in report["blocks"]] == order
    assert report["bbox_um"] == pytest.approx(_box(0, 0, 104, 80))
    placed = [block["bbox_um"] for block in report["blocks"]]
    for i, a in enumerate(placed):
        for b in placed[i + 1 :]:
            assert _axis_gap_um(a, b) >= SPACING_UM - 1e-9
    assert report["warnings"] == []

    # The written instance transforms carry the reported offsets.
    written = _instance_transforms(output)
    assert written.keys() == {f"{name}__{name}" for name in order}
    for block in report["blocks"]:
        dx, dy, linear = written[f"{block['id']}__{block['id']}"]
        assert (dx, dy) == pytest.approx(
            (block["offset_um"]["x"], block["offset_um"]["y"])
        )
        assert linear == IDENTITY_LINEAR


def test_cli_compact_mixed_fixture_matches_the_row_and_explicit_baselines(
    tmp_path, pdk_root, capsys
):
    # The issue's reproducer, end to end through the CLI, run twice for
    # "compact": identical per-ID offsets and placed boxes both times.
    gds = _write_mixed_fixture(tmp_path / "mixed.gds")
    runs = []
    for run, mode in enumerate(("row", "explicit", "compact", "compact")):
        placement = {"strategy": mode, "order": list(SIZES), "spacing_um": 4}
        if mode == "explicit":
            placement.pop("spacing_um")
            placement["origins_um"] = ABT_OFFSETS
        request = _request(
            pdk_root,
            _mixed_blocks(gds),
            placement,
            tmp_path / f"{run}.gds",
            connectivity=[],
        )
        runs.append(
            (mode, _placement(_run_cli(tmp_path, capsys, request, f"req{run}")))
        )

    assert runs[0][1][2] == _box(0, 0, 168, 80)
    assert runs[1][1][2] == _box(0, 0, 104, 80)
    assert runs[2] == runs[3]
    assert runs[2][1][0] == ABT_OFFSETS
    assert runs[2][1][2] == _box(0, 0, 104, 80)


def _routable_request(pdk_root, gds, placement, output):
    # u1/u2 (2 x 1.2) stack in one column beside the 2 x 4 block t; a net from
    # u2's east port to t's west port has to jog inside the 1 um channel.
    blocks = [
        {
            "id": name,
            "cell": {
                "gds_path": gds,
                "cell_name": name,
                "ports": _library_cell_ports(2.0, height),
            },
        }
        for name, height in {"u1": 1.2, "u2": 1.2, "t": 4.0}.items()
    ]
    return _request(
        pdk_root,
        blocks,
        placement,
        output,
        connectivity=[
            {
                "net": "N1",
                "pins": [{"block": "u2", "port": "Y"}, {"block": "t", "port": "A"}],
            }
        ],
        routing={"layer_role": "metal", "width_um": 0.17},
    )


def test_compose_compact_offsets_replay_as_explicit_origins(tmp_path, pdk_root):
    gds = _write_library_gds(
        tmp_path / "lib.gds", {"u1": (2.0, 1.2), "u2": (2.0, 1.2), "t": (2.0, 4.0)}
    )
    compact_output = tmp_path / "compact.gds"
    compact = compose(
        _routable_request(
            pdk_root, gds, _compact(["u1", "u2", "t"], 1.0), compact_output
        )
    )
    assert compact["unrouted_nets"] == []
    assert compact["nets"][0]["routed"] is True
    assert compact["drc_hints"]["min_spacing_um"] == 1.0

    replay_output = tmp_path / "replay.gds"
    replay = compose(
        _routable_request(
            pdk_root,
            gds,
            {
                "strategy": "explicit",
                "order": ["u1", "u2", "t"],
                "origins_um": _offsets(compact),
            },
            replay_output,
        )
    )

    # Placed boxes, written instance transforms and routed endpoints agree.
    _assert_each_close(
        [b["bbox_um"] for b in replay["blocks"]],
        [b["bbox_um"] for b in compact["blocks"]],
    )
    assert _instance_transforms(replay_output) == _instance_transforms(compact_output)
    assert replay["nets"][0]["route_length_um"] == pytest.approx(
        compact["nets"][0]["route_length_um"]
    )
    _assert_each_close(_li1_paths_um(replay_output), _li1_paths_um(compact_output))
    # u2's Y (local 2.0, 0.6) and t's A (local 0, 2.0) in the composed frame.
    backbone = _li1_paths_um(compact_output)[0]
    assert backbone[:2] == pytest.approx((2.0, 2.8))
    assert backbone[-2:] == pytest.approx((3.0, 2.0))


@pytest.mark.parametrize("orientation", ["none", "mirror_x", "mirror_y", "rotate_180"])
def test_compose_compact_anchors_an_oriented_cell_with_a_nonzero_local_origin(
    tmp_path, pdk_root, orientation
):
    # Both footprints are 1.2 um tall, so they cannot share a column: io's
    # oriented bbox lands 3 um east of lead whatever its local origin or
    # orientation -- only the raw instance translation differs.
    gds = _write_offset_origin_library_gds(
        tmp_path / "lib.gds",
        {"lead": (0.0, 0.0, 2.0, 1.2), "pdk_io": (-0.16, 0.0, 2.0, 1.2)},
    )
    blocks = [
        {"id": "lead", "cell": {"gds_path": gds, "cell_name": "lead"}},
        {
            "id": "io",
            "cell": {"gds_path": gds, "cell_name": "pdk_io"},
            "orientation": orientation,
        },
    ]
    output = tmp_path / "oriented.gds"
    report = compose(_request(pdk_root, blocks, _compact(["lead", "io"], 1.0), output))

    io = {b["id"]: b for b in report["blocks"]}["io"]
    assert io["orientation"] == orientation
    assert io["bbox_um"] == pytest.approx(_box(3.0, 0.0, 5.0, 1.2))
    assert report["bbox_um"] == pytest.approx(_box(0, 0, 5, 1.2))
    assert _composed_li1_boxes_um(output, "compact_0") == [
        pytest.approx(b) for b in [(0.0, 0.0, 2.0, 1.2), (3.0, 0.0, 5.0, 1.2)]
    ]
    dx, dy, linear = _instance_transforms(output)["io__pdk_io"]
    import klayout.db as kdb

    assert linear == _linear_signature(kdb.Trans(*_ORIENTATION_KDB_ARGS[orientation]))
    assert (dx, dy) == pytest.approx((io["offset_um"]["x"], io["offset_um"]["y"]))


def test_compose_compact_single_block_lands_its_bbox_at_the_origin(tmp_path, pdk_root):
    gds = _write_offset_origin_library_gds(
        tmp_path / "lib.gds", {"pdk_io": (-0.16, 0.0, 2.0, 1.2)}
    )
    report = compose(
        _request(
            pdk_root,
            [{"id": "io", "cell": {"gds_path": gds, "cell_name": "pdk_io"}}],
            _compact(["io"], 1.0),
            tmp_path / "single.gds",
        )
    )
    assert report["blocks"][0]["offset_um"] == pytest.approx({"x": 0.16, "y": 0.0})
    assert report["bbox_um"] == pytest.approx(_box(0, 0, 2, 1.2))


def test_compose_compact_ignores_declared_origins(tmp_path, pdk_root):
    gds = _write_library_gds(tmp_path / "lib.gds", {"u1": (2.0, 1.2), "u2": (2.0, 1.2)})
    report = compose(
        _request(
            pdk_root,
            _mixed_blocks(gds, ["u1", "u2"]),
            _compact(
                ["u1", "u2"],
                1.0,
                origins_um={"u1": {"x": 100.0, "y": 0.0}, "u2": {"x": 0.0, "y": 100.0}},
            ),
            tmp_path / "ignored.gds",
        )
    )
    assert _offsets(report) == {"u1": {"x": 0.0, "y": 0.0}, "u2": {"x": 3.0, "y": 0.0}}


def test_compose_compact_zero_spacing_edge_contact_passes_the_strict_gate(
    tmp_path, pdk_root
):
    gds = _write_mixed_fixture(tmp_path / "mixed.gds")
    report = compose(
        _request(
            pdk_root,
            _mixed_blocks(gds),
            _compact(SIZES, 0),
            tmp_path / "touching.gds",
            options={"check_placement": True},
        )
    )
    placed = {b["id"]: b["bbox_um"] for b in report["blocks"]}
    assert placed["B"]["y0"] == placed["A"]["y1"]
    assert placed["T"]["x0"] == placed["A"]["x1"]
    assert report["bbox_um"] == pytest.approx(_box(0, 0, 100, 80))
    # Nothing was routed, so there is no spacing in use to report.
    assert report["drc_hints"]["min_spacing_um"] is None


@pytest.mark.parametrize(
    ("spacing", "message"),
    [(-1, "must be >= 0"), ("wide", "must be a number"), (None, "must be a number")],
)
def test_compose_compact_rejects_invalid_spacing(tmp_path, pdk_root, spacing, message):
    gds = _write_mixed_fixture(tmp_path / "mixed.gds")
    request = _request(
        pdk_root,
        _mixed_blocks(gds, ["A"]),
        _compact(["A"], spacing),
        tmp_path / "bad.gds",
    )
    with pytest.raises(GenComposeError, match=f"spacing_um {message}"):
        compose(request)


def test_compose_compact_rejects_order_not_matching_blocks(tmp_path, pdk_root):
    gds = _write_mixed_fixture(tmp_path / "mixed.gds")
    for order in ([], ["A", "B"], ["T"]):
        request = _request(
            pdk_root,
            _mixed_blocks(gds, ["A"]),
            _compact(order, 1.0),
            tmp_path / "bad.gds",
        )
        with pytest.raises(GenComposeError, match="order"):
            compose(request)
