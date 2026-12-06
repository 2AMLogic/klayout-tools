"""GF180 rm4 landing geometry, column pitch, and body dimension validation.

The GDS regressions measure Metal4 and Metal5 edges after placement, including
folds and dummies. Fractional offsets can shrink a 0.75um pad below MT.4 or a
folded-row gap below MT.2a. The native tests run the same cases against the
installed PDK.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test module)
from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen, gen_layer_params
from klayout_tools.gen import GenError
from klayout_tools.gen_res_metal_floors import _landing_pad_um

# The shared fixtures (fabricated install, native runset) and helpers.
from test_gen_res_array_rm4 import (  # noqa: F401
    _HOST_PDK_ROOT,
    BODY,
    LANDING,
    LANDING_SIDE_UM,
    MARKER,
    MT2A_UM,
    VARIANTS_5LM,
    VIA,
    _boxes,
    _gen,
    _layers,
    _native_drc,
    _region,
    native_runset,
    pdk_root,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

GRID_UM = 0.005
MT4_AREA_DBU2 = 562_500  # 0.5625um^2 at dbu 0.001
# Widths an odd number of grid steps away from the 0.75um floor (0.505, 0.425,
# 0.435...) are the ones that centre the pad off the grid; 0.42/1.0 are even.
WIDTHS_UM = (0.42, 0.425, 0.435, 0.505, 0.745, 0.755, 1.0, 1.005)


def _off_grid(path, layers):
    layout = _layers(path)
    bad = []
    for layer in layers:
        for poly in _region(layout, layer).each():
            for pt in poly.each_point_hull():
                for v in (pt.x * layout.dbu, pt.y * layout.dbu):
                    if abs(v / GRID_UM - round(v / GRID_UM)) > 1e-6:
                        bad.append((layer, round(v, 6)))
    return bad


@pytest.mark.parametrize(
    ("width_um", "expected"),  # expected: (landing, pad_y0, pad_h, centre)
    (
        (0.505, (0.75, -0.125, 0.75, 0.25)),  # odd half step: low edge rounds down
        (0.425, (0.75, -0.165, 0.75, 0.21)),
        (0.42, (0.75, -0.165, 0.75, 0.21)),  # an even step count centres exactly
        (0.745, (0.75, -0.005, 0.75, 0.37)),
        (0.755, (0.75, 0.0, 0.755, 0.3775)),  # a wider body is the pad
        (1.0, (0.75, 0.0, 1.0, 0.5)),
    ),
)
def test_landing_pad_span_is_on_the_grid_and_encloses_the_body(width_um, expected):
    got = _landing_pad_um(width_um, 0.75, GRID_UM)
    assert got == pytest.approx(expected)
    _, y0, height, _ = got
    for edge in (y0, y0 + height):
        assert abs(edge / GRID_UM - round(edge / GRID_UM)) < 1e-6
    assert y0 <= 1e-12 and y0 + height >= width_um - 1e-9 and height >= 0.75 - 1e-9


def test_landing_pad_span_without_floor_or_grid_is_the_plain_centred_pad():
    assert _landing_pad_um(0.505, 0.0, GRID_UM) == pytest.approx(
        (0.0, 0.0, 0.505, 0.2525)
    )
    assert _landing_pad_um(0.505, 0.75, 0.0) == pytest.approx(
        (0.75, -0.1225, 0.75, 0.2525)
    )


@pytest.mark.parametrize("variant", VARIANTS_5LM)
@pytest.mark.parametrize("width_um", WIDTHS_UM)
@pytest.mark.parametrize(
    ("num", "rows", "series"), ((1, 1, False), (3, 2, False), (3, 2, True))
)
def test_rm4_pads_stay_on_grid_and_meet_the_native_rules(
    tmp_path, pdk_root, variant, width_um, num, rows, series
):
    output = tmp_path / "rm4.gds"
    report = _gen(
        pdk_root,
        variant,
        output,
        width_um=width_um,
        num=num,
        rows=rows,
        series=series,
        spacing_um=0.46,
    )
    assert _off_grid(output, (BODY, LANDING)) == []  # *_OFFGRID, Metal4 and Metal5
    landing = _region(_layers(output), LANDING)
    assert landing.width_check(440).count() == 0  # MT.1 (0.44um)
    assert landing.space_check(460).count() == 0  # MT.2a, incl. the fold row gap
    assert all(p.area() >= MT4_AREA_DBU2 for p in landing.each())  # MT.4 (0.5625um^2)
    assert all(
        y1 - y0 >= LANDING_SIDE_UM - 1e-9 for _, y0, _, y1 in _boxes(output, LANDING)
    )
    markers = _boxes(output, MARKER)  # the requested body width is preserved
    assert all(m[3] - m[1] == pytest.approx(width_um) for m in markers)
    pads = _boxes(output, LANDING)
    for port in report["ports"]:  # ports sit at the *realised* pad centre/height
        pad = [
            b
            for b in pads
            if (b[0] + b[2]) / 2 == pytest.approx(port["x_um"])
            and (b[1] + b[3]) / 2 == pytest.approx(port["y_um"])
        ]
        assert len(pad) == 1 and pad[0][3] - pad[0][1] == pytest.approx(
            port["width_um"]
        )


@pytest.mark.parametrize("variant", VARIANTS_5LM)
@pytest.mark.parametrize(
    ("length", "width", "spacing", "gap", "dummy"),
    ((1, 0.42, 0.5035, 0.505, 0), (4, 1, 0.461, 0.465, 1), (1, 0.42, 0.505, 0.505, 0)),
)
def test_rm4_column_pitch_preserves_landing_edges_and_port_centres(
    tmp_path, pdk_root, variant, length, width, spacing, gap, dummy
):
    output = tmp_path / "pitch.gds"
    report = _gen(
        pdk_root,
        variant,
        output,
        length_um=length,
        width_um=width,
        spacing_um=spacing,
        num=2,
        dummy=dummy,
    )
    assert _off_grid(output, (BODY, MARKER, VIA, LANDING)) == []
    pads = _boxes(output, LANDING)
    assert len(pads) == 2 * (2 + 2 * dummy)
    for x0, y0, x1, y1 in pads:
        assert x1 - x0 == pytest.approx(LANDING_SIDE_UM)
        assert y1 - y0 == pytest.approx(max(width, LANDING_SIDE_UM))
    assert [
        right[0] - left[2] for left, right in zip(pads[1:-1:2], pads[2::2], strict=True)
    ] == pytest.approx([gap] * (1 + 2 * dummy))
    active_pads = pads[2 * dummy : 2 * dummy + 4]
    for port, (x0, y0, x1, y1) in zip(report["ports"], active_pads, strict=True):
        assert (port["x_um"], port["y_um"]) == pytest.approx(
            ((x0 + x1) / 2, (y0 + y1) / 2)
        )
    hints = report["drc_hints"]
    assert hints["min_spacing_um"] == pytest.approx(gap)
    assert hints["snapped_to_grid"] == (gap != spacing)
    if gap != spacing:
        assert any(
            f"widened from {spacing}um to {gap}um" in note and "grid" in note
            for note in hints["notes"]
        )


@pytest.mark.parametrize("variant", VARIANTS_5LM)
@pytest.mark.parametrize(
    ("dimension", "value"), (("length_um", 0.5525), ("width_um", 0.421))
)
def test_rm4_refuses_unrepresentable_body_dimensions_before_writing(
    tmp_path, pdk_root, variant, dimension, value
):
    output = tmp_path / "offgrid_body.gds"
    params = {
        "length_um": 1,
        "width_um": 0.42,
        "spacing_um": 0.46,
        "num": 1,
        dimension: value,
    }
    with pytest.raises(GenError, match=rf"{dimension}.*{value}.*0\.005um.*grid"):
        _gen(pdk_root, variant, output, **params)
    assert not output.exists()


@pytest.mark.parametrize("variant", VARIANTS_5LM)
@pytest.mark.parametrize("length_um", (0.46, 0.5, 1.0))
def test_rm4_landings_of_one_resistor_are_length_um_apart_and_clear_mt2a(
    tmp_path, pdk_root, variant, length_um
):
    output = tmp_path / "rm4_short.gds"
    _gen(pdk_root, variant, output, width_um=1.0, num=1, length_um=length_um)
    left, right = _boxes(output, LANDING)
    assert right[0] - left[2] == pytest.approx(length_um)
    assert right[0] - left[2] >= MT2A_UM - 1e-9
    assert _region(_layers(output), LANDING).space_check(460).count() == 0


@pytest.mark.parametrize("variant", VARIANTS_5LM)
@pytest.mark.parametrize("length_um", (0.4599, 0.45, 0.3, 0.1))
def test_rm4_shorter_than_mt2a_is_refused_before_any_output(
    tmp_path, pdk_root, variant, length_um
):
    output = tmp_path / "rm4_refused.gds"
    with pytest.raises(GenError, match=r"length_um .* below 0\.46um .*MT\.2a"):
        _gen(pdk_root, variant, output, width_um=1.0, num=1, length_um=length_um)
    assert not output.exists()


@pytest.mark.parametrize("length", (0.3, 0.5525))
def test_levels_1_to_3_accept_short_and_off_grid_bodies(tmp_path, pdk_root, length):
    for level in (1, 2, 3):
        output = tmp_path / f"rm{level}.gds"
        _gen(
            pdk_root, "gf180mcuD", output, level=level, width_um=0.421, length_um=length
        )
        assert output.exists()


# --- the real native runset -------------------------------------------------- #

NATIVE_CASES = (
    {"width_um": 0.505, "num": 1},  # pad edges off the grid, MT.4 at 0.749um
    {"width_um": 0.425, "num": 3, "rows": 2, "spacing_um": 0.46},  # fold row gap
    {"width_um": 1.0, "num": 1, "length_um": 0.46},  # the shortest legal body
    {"length_um": 1, "width_um": 0.42, "spacing_um": 0.5035, "num": 2},
)


@pytest.mark.slow
@pytest.mark.parametrize("variant", VARIANTS_5LM)
@pytest.mark.parametrize(
    "params", NATIVE_CASES, ids=("w0.505", "fold0.425", "l0.46", "gap0.5035")
)
def test_native_runset_is_clean_on_the_reviewed_cases(
    tmp_path, native_runset, variant, params
):
    gds = tmp_path / "rm4_native.gds"
    _gen(_HOST_PDK_ROOT, variant, gds, **params)
    report = _native_drc(tmp_path, variant, gds)
    assert report["violation_count"] == 0, report["violations"]


@pytest.mark.slow
def test_native_runset_flags_centred_off_grid_pads(
    tmp_path, native_runset, monkeypatch
):
    """Negative control: the old centred pad is what the native deck rejects."""
    monkeypatch.setattr(
        gen,
        "_landing_pad_um",
        lambda w, m, g: (m, (w - max(w, m)) / 2.0, max(w, m), w / 2.0),
    )
    gds = tmp_path / "rm4_centred.gds"
    _gen(_HOST_PDK_ROOT, "gf180mcuD", gds, width_um=0.505, num=1)
    rules = {v["rule"] for v in _native_drc(tmp_path, "gf180mcuD", gds)["violations"]}
    assert {"MT.4", "metal4_OFFGRID", "metal5_OFFGRID"} <= rules


@pytest.mark.slow
def test_native_runset_flags_a_body_shorter_than_mt2a(
    tmp_path, native_runset, monkeypatch
):
    """Negative control: without the refusal, 0.45um draws one MT.2a finding."""
    monkeypatch.setattr(gen_layer_params, "_check_metal_res_body", lambda *a: None)
    gds = tmp_path / "rm4_short.gds"
    _gen(_HOST_PDK_ROOT, "gf180mcuD", gds, width_um=1.0, num=1, length_um=0.45)
    report = _native_drc(tmp_path, "gf180mcuD", gds)
    assert [v["rule"] for v in report["violations"]] == ["MT.2a"]
