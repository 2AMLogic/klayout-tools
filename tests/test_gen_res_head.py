"""``res_array`` end-head length regressions (issue #5704).

sky130 ``high``/``xhigh`` precision poly resistors draw their contacted end
heads 2.16um long -- the PDK's ``licon.1c + li.5`` contact-extension rule --
resolved per (PDK family, flavor) by :mod:`klayout_tools.gen_res_head`. Split
from ``test_gen.py`` (file-size ratchet); the sibling precision-resistor tests
(``test_sky130_precision_res_*``) stay there.
"""

from itertools import pairwise

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen
from klayout_tools.gen import generate

pytestmark = pytest.mark.usefixtures("pdk_isolation")

# sky130 li1 (local interconnect) drawing layer; gf180mcu Contact layer.
_SKY130_LI1_LAYER = (67, 20)
_GF180_CONTACT_LAYER = (33, 0)


def _install(tmp_path, *variants):
    """Fabricate open_pdks variant directories for the PDK resolver."""
    root = tmp_path / "pdk_install"
    for variant in variants:
        (root / variant / "libs.tech").mkdir(parents=True)
    return root


@pytest.fixture()
def pdk_root(tmp_path):
    return _install(tmp_path, "sky130A")


@pytest.fixture()
def both_pdk_root(tmp_path):
    return _install(tmp_path, "sky130A", "gf180mcuD")


def _drawn_boxes_dbu(path, layer_pair):
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    top.flatten(True)
    return [
        s.box for s in top.shapes(layout.layer(*layer_pair)).each() if s.is_box()
    ], layout.dbu


def _gen_sky130_res(tmp_path, pdk_root, flavor, extra=None):
    output = tmp_path / f"res_{flavor}.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": {"flavor": flavor, "num": 2, "dummy": 0, **(extra or {})},
            "options": {"output": str(output)},
        }
    )
    return output, report


@pytest.mark.parametrize("flavor", ["high", "xhigh"])
def test_sky130_precision_res_head_is_2160nm_long(tmp_path, pdk_root, flavor):
    """Issue #5704: the end head extends the body by the PDK's 2.16um
    precision-resistor contact-extension rule (``licon.1c + li.5`` -- the
    foundry's ``res_to_endcont 1.985 + end_contact_size/2 + poly_surround``),
    by default, resolved from a PDK table with no new request parameter.
    Only the heads and the unit pitch move: the recognised body segment (and
    so the extracted ``L``/``R``), the pad height and the centred
    0.19um x 2.0um slot are unchanged."""
    output, report = _gen_sky130_res(
        tmp_path, pdk_root, flavor, {"length_um": 9.765, "width_um": 1.41, "num": 1}
    )
    pads, dbu = _drawn_boxes_dbu(output, _SKY130_LI1_LAYER)
    assert dbu == 0.001
    # One head pad per end: each 2.16um long along x.
    assert len(pads) == 2
    assert {p.width() for p in pads} == {2160}
    # The body marker (poly.res 66/13) still spans exactly the requested
    # length -- the extracted L/R cannot have moved.
    body, _ = _drawn_boxes_dbu(output, (66, 13))
    assert {b.width() for b in body} == {9765}
    # Ports sit at the drawn head centres: head_len/2 in from each edge.
    xs = sorted(p["x_um"] for p in report["ports"])
    assert xs[0] == pytest.approx(2.16 / 2)
    assert xs[-1] == pytest.approx(2.0 * 2.16 + 9.765 - 2.16 / 2)
    # The describe report discloses the head length.
    assert any("extended to 2.16um" in n for n in report["drc_hints"]["notes"])


def test_res_unit_head_len_extends_pitch_without_touching_body():
    """Issue #5704: ``head_len_um`` is a pure ``max()`` floor on the end-head
    region -- the body segment, pad height and centred contact are identical
    to the ``0.0`` (generic) call."""
    base = gen._res_unit_layout(2.0, 1.41, 0.0, 0.0, 0.19, 2.0)
    headed = gen._res_unit_layout(2.0, 1.41, 0.0, 0.0, 0.19, 2.0, head_len_um=2.16)
    assert base["total_len_um"] == pytest.approx(2.0 + 2 * 0.39)
    assert headed["total_len_um"] == pytest.approx(2.0 + 2 * 2.16)
    # The body segment's size is unchanged; only its offset (behind the
    # longer head) and the unit pitch move.
    assert [(b[2] - b[0], b[3] - b[1]) for b in headed["boxes_um"]["marker"]] == [
        (b[2] - b[0], b[3] - b[1]) for b in base["boxes_um"]["marker"]
    ]
    assert headed["pad_height_um"] == base["pad_height_um"]


def test_res_head_len_resolved_from_pdk_table():
    """Issue #5704: the 2.16um head resolves from a per-(family, flavor)
    table -- sky130 high/xhigh only; generic, other families and
    ``metal_level`` requests keep the 0.0 (generic enclosure-derived) head."""
    from klayout_tools.gen_res_head import _res_head_len_um

    assert _res_head_len_um("sky130", "high") == 2.16
    assert _res_head_len_um("sky130", "xhigh") == 2.16
    assert _res_head_len_um("sky130", "generic") == 0.0
    assert _res_head_len_um("gf180mcu", "1k") == 0.0
    assert _res_head_len_um("sg13g2", "rhigh") == 0.0
    assert _res_head_len_um("sky130", "high", metal_level=1) == 0.0


def test_res_head_len_uses_generic_and_gf180mcu_clearances(tmp_path, both_pdk_root):
    """Issue #5704 control: families/flavours outside the head-length table
    use their own clearances -- a generic sky130 head stays
    0.42um (0.22 + 2 x 0.1) and a gf180mcu ``generic`` head is 0.66um
    (0.22 + 2 x 0.22 PRES.7 SAB clearance, issue #10168), with ports at
    the head centres. The gf180mcu high-sheet ``1k`` head is 0.86um since
    #10214, by its own HRES.8 clearance (see
    ``tests/test_gen_res_array_gf180mcu_hres.py``)."""
    output = tmp_path / "generic.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "sky130A", "root": str(both_pdk_root)},
            "params": {
                "length_um": 2.0,
                "width_um": 1.0,
                "num": 1,
                "dummy": 0,
                "flavor": "generic",
            },
            "options": {"output": str(output)},
        }
    )
    pads, dbu = _drawn_boxes_dbu(output, _SKY130_LI1_LAYER)
    assert {(p.width(), p.height()) for p in pads} == {
        (round(0.42 / dbu), round(1.0 / dbu))
    }
    assert sorted(p["x_um"] for p in report["ports"]) == pytest.approx(
        [0.42 / 2, 2.0 + 2 * 0.42 - 0.42 / 2]
    )
    gf_output = tmp_path / "gf180.gds"
    gf_report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "gf180mcuD", "root": str(both_pdk_root)},
            "params": {
                "length_um": 2.0,
                "width_um": 1.0,
                "num": 1,
                "dummy": 0,
                "flavor": "generic",
            },
            "options": {"output": str(gf_output)},
        }
    )
    contacts, _ = _drawn_boxes_dbu(gf_output, _GF180_CONTACT_LAYER)
    assert {(c.width(), c.height()) for c in contacts} == {(220, 220)}
    assert sorted(p["x_um"] for p in gf_report["ports"]) == pytest.approx(
        [0.66 / 2, 2.0 + 2 * 0.66 - 0.66 / 2]
    )


def _assert_mask_grid(gds, layer, *, merged_count=None):
    """Check the raw vertices, including edges hidden inside merged masks."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds))
    drawn = kdb.Region(layout.top_cell().begin_shapes_rec(layout.layer(*layer)))
    drawn.merged_semantics = False
    assert not drawn.is_empty()
    assert layout.dbu == 0.001
    assert drawn.grid_check(5, 5).is_empty(), layer
    if merged_count is not None:
        merged = drawn.merged()
        assert merged.count() == merged_count, layer
        assert merged.space_check(10).is_empty(), layer


@pytest.mark.parametrize(
    ("flavor", "spacing", "num", "rows", "length", "width"),
    [
        *((f, 0.405, 1, 1, 80, 1) for f in ("1k", "2k", "3k")),
        *((f, 0.445, 4, 1, 80, 1) for f in ("1k", "2k", "3k")),
        ("1k", 0.395, 16, 2, 80, 1),
        ("1k", 0.805, 1, 1, 20, 1),
        ("generic", 0.605, 4, 2, 20, 1),
        # Odd grid-step dimensions expose a 5 nm gap in Pplus with nearest rounding.
        ("generic", 0.605, 4, 1, 20.005, 1.005),
    ],
)
def test_gf180_masks_on_grid_across_column_gap(
    tmp_path, both_pdk_root, flavor, spacing, num, rows, length, width
):
    from klayout_tools.drc import run_drc

    output = tmp_path / "res.gds"
    generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "gf180mcuD", "root": str(both_pdk_root)},
            "params": {
                "flavor": flavor,
                "spacing_um": spacing,
                "num": num,
                "rows": rows,
                "width_um": width,
                "length_um": length,
                "dummy": 0,
            },
            "options": {"output": str(output)},
        }
    )
    columns = num // rows
    # Each pair of facing high-sheet heads merges. Generic Pplus is continuous.
    _assert_mask_grid(
        output, (31, 0), merged_count=1 if flavor == "generic" else columns + 1
    )
    _assert_mask_grid(output, (49, 0))  # SAB over the body
    if flavor != "generic":
        _assert_mask_grid(output, (62, 0), merged_count=1)  # whole-unit Resistor
    bars, dbu = _drawn_boxes_dbu(output, (30, 0))
    first_row = sorted((b.left, b.right) for b in bars if b.bottom == 0)
    assert len(first_row) == columns
    for (_, right), (left, _) in pairwise(first_row):
        assert left - right == round(spacing / dbu)
    drc = run_drc(str(output), "gf180mcu")
    # The fold below HRES.3's 0.4um reports its 14 gaps, as the PDK deck does.
    expected = {"hres.space.poly2.1": 14} if spacing == 0.395 else {}
    assert drc["rule_counts"] == expected


@pytest.mark.parametrize("width", [0.35, 0.355])
def test_sky130_precision_masks_on_grid_at_odd_grid_spacing(tmp_path, pdk_root, width):
    output, _ = _gen_sky130_res(
        tmp_path,
        pdk_root,
        "high",
        {"length_um": 5, "width_um": width, "spacing_um": 0.405, "num": 1},
    )
    for layer in ((86, 20), (94, 20), (95, 20)):
        _assert_mask_grid(output, layer, merged_count=1)


@pytest.mark.parametrize(
    "params",
    [
        {"num": 3, "width_um": 0.35, "length_um": 5, "spacing_um": 0.445},
        {
            "num": 2,
            "rows": 2,
            "width_um": 0.69,
            "length_um": 5.005,
            "spacing_um": 0.435,
        },
    ],
    ids=["one-row", "two-rows"],
)
def test_sky130_xhigh_masks_on_grid_without_a_urpm_ongrid_rule(
    tmp_path, pdk_root, params
):
    """Issue #10431: neither the curated deck nor ``sky130A_mr.drc`` grid-checks
    urpm, so its facing edges used to be rounded to the dbu one by one and left
    a 1 nm gap. ``dummy: 2`` puts dummy boundaries in the merged mask too."""
    import klayout.db as kdb

    output, _ = _gen_sky130_res(tmp_path, pdk_root, "xhigh", {"dummy": 2, **params})
    for layer in ((79, 20), (94, 20), (95, 20)):  # urpm, psdm, npc
        _assert_mask_grid(output, layer, merged_count=1)
    # The mask grew, not the bar pitch: poly keeps the requested spacing.
    boxes, dbu = _drawn_boxes_dbu(output, (66, 20))
    bars = [bar.bbox() for bar in kdb.Region(boxes).merged().each()]
    assert len(bars) == params["num"] + 4  # two dummies at each end
    rows = {b.bottom for b in bars}
    assert len(rows) == params.get("rows", 1)
    for row in rows:
        spans = sorted((b.left, b.right) for b in bars if b.bottom == row)
        assert len(spans) > 1
        for (_, right), (left, _) in pairwise(spans):
            assert left - right == round(params["spacing_um"] / dbu)


def test_every_whole_unit_mask_resolves_a_manufacturing_grid():
    """Issue #10431: a mask that must merge across the column gap always has a
    grid to round outward to, declared by the curated deck or not."""
    from klayout_tools.gen_res_head import (
        _PDK_RES_FLAVOR_MASK_ENCLOSURE_UM,
        _res_mask_grid_um,
    )

    for family, masks in _PDK_RES_FLAVOR_MASK_ENCLOSURE_UM.items():
        for pair in masks:
            assert _res_mask_grid_um(family, pair) == 0.005, (family, pair)
    assert _res_mask_grid_um("sky130", None) == 0.0  # an unused mask slot


@pytest.mark.parametrize(
    ("params", "whole_unit_mask", "head_stripes"),
    [
        # `snap: false` draws the 0.343um body verbatim: a 2.163um unit pitch.
        ({"width_um": 4.0, "length_um": 0.343, "snap": False}, (31, 0), None),
        # An off-grid spacing: a 22.1675um unit pitch.
        (
            {
                "flavor": "1k",
                "spacing_um": 0.4475,
                "num": 6,
                "rows": 2,
                "dummy": 1,
                "width_um": 1,
                "length_um": 20,
            },
            (62, 0),
            5,
        ),
    ],
)
def test_gf180_outer_mask_edges_on_grid_at_off_grid_pitch(
    tmp_path, both_pdk_root, params, whole_unit_mask, head_stripes
):
    """The outward rounding is met where each unit is placed, so an off-grid
    unit pitch cannot carry a rounded mask edge back off the grid."""
    output = tmp_path / "res.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "gf180mcuD", "root": str(both_pdk_root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )
    _assert_mask_grid(output, whole_unit_mask, merged_count=1)
    # That mask sets the x extent of `bbox_um`, which `layout_plan` places by.
    for edge in ("x0", "x1"):
        value = report["bbox_um"][edge]
        assert round(value / 0.005) * 0.005 == pytest.approx(value, abs=1e-9)
    if head_stripes is None:
        return
    import klayout.db as kdb

    heads, _ = _drawn_boxes_dbu(output, (31, 0))
    pads, _ = _drawn_boxes_dbu(output, (34, 0))
    assert all(b.bottom % 5 == 0 and b.top % 5 == 0 for b in heads)
    # Only the edge that ends at the resistive body follows the off-grid poly.
    body_edges = {x for b in pads for x in (b.left, b.right)}
    assert {x for b in heads for x in (b.left, b.right) if x % 5} <= body_edges
    # Facing heads still merge: one implant stripe per column boundary.
    assert kdb.Region(heads).merged().count() == head_stripes
