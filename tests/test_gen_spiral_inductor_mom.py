"""``klt mom`` on generated spiral windings (issue #10068).

The response's ``inductor.mom`` block says at generation time whether the
native PEEC path can solve the winding's L/R; these tests hold it to the
solver itself at both edges of the supported range -- the bar-shaped-leg
limit and the 45-degree width tolerance -- so a winding reported compatible
solves and one reported outside the range is refused, with a warning that
says what to change. The end-to-end tests need ``klt_mom_native``
(``uv sync --extra dev --group mom``); CI's native-engine leg runs them.
"""

from __future__ import annotations

import json
import math
from dataclasses import replace

import klayout.db as kdb
import pytest

from helpers.drc_verdicts import assert_transcribed_rules_pass
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.drc import run_drc
from klayout_tools.gen import GENERATOR_SPECS, GenError
from klayout_tools.gen_spiral_inductor import SHAPES
from klayout_tools.gen_spiral_inductor_mom import (
    MIN_BAR_ASPECT_RATIO,
    WIDTH_TOL,
    diagonal_width_um,
    min_octagonal_width_um,
)
from test_gen_spiral_inductor import _gen, _write_tech_lef
from test_gen_spiral_inductor import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

#: Octagonal 4-turn windings either side of the bar limit: the documented
#: default (100 um, whose 45-degree corner legs are 10.35 um for a 5.006 um
#: width) and one grid step on each side of where they reach 3x the width.
_BAR_EDGE = [(111.275, False), (111.28, True)]

#: Octagonal met1 windings either side of the 45-degree width tolerance.
#: Both are narrower than the 0.66 um a met1 landing needs under m1.5, so the
#: tests that draw them use ``plain_landing_floor``.
_WIDTH_EDGE = [(0.63, False), (0.64, True)]

#: The winding layer and a representative film thickness (um) per level.
_FILMS = {
    ("sky130A", 6): ("72/20", 1.26),
    ("sky130A", 2): ("68/20", 0.36),
    ("sky130A", 4): ("70/20", 0.845),
    ("gf180mcuD", 3): ("42/0", 0.55),
    ("gf180mcuD", 5): ("81/0", 1.0025),
}


@pytest.fixture()
def plain_landing_floor(monkeypatch):
    """Size the via landing to the plain ``enclosing`` rules alone. The
    adjacent-edge rules keep every sky130 winding at 0.65 um or wider, where
    each width on the grid is inside the 45-degree tolerance, so its edge is
    drawable only with them set aside (issue #10366)."""
    monkeypatch.setattr(
        "klayout_tools.gen_spiral_inductor_rules.ENCLOSURE_CHECKS", ("enclosing",)
    )


def _solve(tmp_path, gds, level, variant="sky130A"):
    pytest.importorskip(
        "klt_mom_native",
        reason="klt_mom_native is not built -- run `uv sync --extra dev --group mom`",
    )
    from klayout_tools.mom import MomError, run_mom

    layer, thickness = _FILMS[variant, level]
    spec = tmp_path / "winding.mom.json"
    spec.write_text(
        json.dumps(
            {
                "background_permittivity": 4.0,
                "panel_size_um": 10.0,
                "compute_inductance": True,
                "stackup": [
                    {
                        "layer": layer,
                        "conductor": "winding",
                        "z0_um": 11.0,
                        "z1_um": 11.0 + thickness,
                        "conductivity_S_per_m": 1.0 / (0.0285 * thickness * 1e-6),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    try:
        return run_mom(gds, str(spec))
    except MomError as error:
        return error


def _assert_agrees(report, result):
    mom = report["inductor"]["mom"]
    if mom["compatible"]:
        assert report["warnings"] == [] and mom["issues"] == []
        assert not isinstance(result, Exception), result
        assert result["inductance_matrix_nh"][0][0] > 0.0
    else:
        assert isinstance(result, Exception)
        assert "not a supported series winding" in str(result)
        assert len(report["warnings"]) == len(mom["issues"]) >= 1
        assert all("klt mom cannot solve" in w for w in report["warnings"])


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("shield", [False, True])
def test_mom_solves_the_generated_winding_as_one_trace(
    tmp_path, pdk_root, shape, shield
):
    report, gds = _gen(tmp_path, pdk_root, shape=shape, shield=shield)
    inductor = report["inductor"]
    assert inductor["mom"]["compatible"] is True
    result = _solve(tmp_path, gds, 6)
    _assert_agrees(report, result)
    assert result["conductors"] == ["winding"]
    assert math.isfinite(result["inductance_matrix_nh"][0][0])
    assert result["resistance_ohm"][0] == pytest.approx(
        0.0285 * inductor["centreline_length_um"] / 5.0, rel=1e-3
    )


@pytest.mark.parametrize(("diameter", "compatible"), _BAR_EDGE)
def test_bar_limit_boundary_matches_the_solver(
    tmp_path, pdk_root, diameter, compatible
):
    report, gds = _gen(
        tmp_path, pdk_root, shape="octagonal", turns=4.0, outer_diameter_um=diameter
    )
    mom = report["inductor"]["mom"]
    assert mom["compatible"] is compatible
    limit = MIN_BAR_ASPECT_RATIO * diagonal_width_um(5.0, 0.005)
    assert (mom["shortest_leg_um"] > limit + 1e-6) is compatible
    _assert_agrees(report, _solve(tmp_path, gds, 6))


@pytest.mark.parametrize(("width", "compatible"), _WIDTH_EDGE)
def test_width_tolerance_boundary_matches_the_solver(
    tmp_path, pdk_root, plain_landing_floor, width, compatible
):
    report, gds = _gen(
        tmp_path, pdk_root, shape="octagonal", winding_metal=2, width_um=width
    )
    mom = report["inductor"]["mom"]
    assert mom["compatible"] is compatible
    assert (mom["width_deviation"] < WIDTH_TOL) is compatible
    _assert_agrees(report, _solve(tmp_path, gds, 2))


@pytest.mark.parametrize(
    ("params", "advice"),
    [
        ({"shape": "octagonal", "turns": 4.0}, "not bar-shaped; use a larger"),
        (
            {"shape": "octagonal", "winding_metal": 2, "width_um": 0.63},
            "1% constant-width tolerance; use width_um >= 0.64 um",
        ),
    ],
)
def test_outside_the_range_warns_with_what_to_change(
    tmp_path, pdk_root, plain_landing_floor, params, advice
):
    report, _ = _gen(tmp_path, pdk_root, **params)
    assert report["inductor"]["mom"]["compatible"] is False
    assert len(report["warnings"]) == 1 and advice in report["warnings"][0]


@pytest.mark.parametrize("level", [2, 3])
def test_narrowest_sky130_windings_are_inside_the_width_tolerance(
    tmp_path, pdk_root, level
):
    """The landing floor the deck sets (0.66 um on met1 under m1.5, 0.65 um
    on met2) is already inside the tolerance, and so is every wider width."""
    floor = {2: 0.66, 3: 0.65}[level]
    with pytest.raises(GenError, match="cannot enclose a 2x2 underpass via"):
        _gen(
            tmp_path,
            pdk_root,
            shape="octagonal",
            winding_metal=level,
            width_um=floor - 0.01,
        )
    report, _ = _gen(
        tmp_path, pdk_root, shape="octagonal", winding_metal=level, width_um=floor
    )
    assert report["inductor"]["mom"]["width_deviation"] < WIDTH_TOL
    for step in range(round(floor * 100), 72):
        assert min_octagonal_width_um(step / 100, 0.005) == pytest.approx(step / 100)


def test_recognition_marker_is_outside_the_range(tmp_path, pdk_root):
    report, _ = _gen(tmp_path, pdk_root, "ihp-sg13g2", recognition_marker=True)
    assert report["inductor"]["mom"]["compatible"] is False
    assert "recognition_marker false" in report["warnings"][0]


@pytest.mark.parametrize(
    ("variant", "deck", "level", "spacing", "diameter"),
    [
        ("sky130A", "sky130", 4, 0.3, 40.755),
        ("gf180mcuD", "gf180mcu", 3, 0.4, 41.755),
    ],
)
def test_collapsed_octagonal_miters_report_incompatible(
    tmp_path, pdk_root, capsys, variant, deck, level, spacing, diameter
):
    gds = str(tmp_path / "tight.gds")
    params = {
        "shape": "octagonal",
        "winding_metal": level,
        "width_um": 3.0,
        "spacing_um": spacing,
        "turns": 5.5,
        "outer_diameter_um": diameter,
    }
    assert (
        main(
            [
                "gen",
                "spiral_inductor",
                "--pdk",
                variant,
                "--pdk-root",
                str(pdk_root),
                "--params",
                json.dumps(params),
                "-o",
                gds,
                "--format",
                "json",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["schema_version"] == 1
    mom = report["inductor"]["mom"]
    assert mom["compatible"] is False
    assert mom["shortest_leg_um"] is None
    assert mom["max_thickness_um"] is None
    assert mom["width_deviation"] is None
    assert "corner collapses" in report["warnings"][0]
    assert_transcribed_rules_pass(run_drc(gds, deck))
    _assert_agrees(report, _solve(tmp_path, gds, level, variant))


@pytest.mark.parametrize(
    ("exception_type", "expected_message"),
    [
        (GenError, "injected description failure"),
        (
            ZeroDivisionError,
            "generator 'spiral_inductor': could not describe layout: "
            "injected description failure",
        ),
    ],
)
def test_describe_failure_preserves_existing_output(
    tmp_path, pdk_root, capsys, monkeypatch, exception_type, expected_message
):
    gds = tmp_path / "spiral.gds"
    previous = b"sentinel-not-a-gds"
    gds.write_bytes(previous)

    def broken_describe(*args):
        raise exception_type("injected description failure")

    spec = GENERATOR_SPECS["spiral_inductor"]
    monkeypatch.setitem(
        GENERATOR_SPECS, spec.name, replace(spec, describe=broken_describe)
    )
    assert (
        main(
            [
                "gen",
                spec.name,
                "--pdk",
                "sky130A",
                "--pdk-root",
                str(pdk_root),
                "-o",
                str(gds),
                "--format",
                "json",
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["schema_version"] == 1
    assert error["error"]["command"] == "gen"
    assert error["error"]["message"] == expected_message
    assert gds.read_bytes() == previous


def test_bar_test_uses_curated_film_when_lef_is_absent(tmp_path, pdk_root):
    report, gds = _gen(
        tmp_path,
        pdk_root,
        "gf180mcuD",
        width_um=0.86,
        spacing_um=0.46,
        turns=1.0,
        outer_diameter_um=4.615,
    )
    mom = report["inductor"]["mom"]
    assert mom["thickness_um"] == pytest.approx(1.0025)
    assert mom["max_thickness_um"] < mom["thickness_um"]
    assert mom["compatible"] is False
    _assert_agrees(report, _solve(tmp_path, gds, 5, "gf180mcuD"))


def test_bar_test_reads_the_winding_film_thickness(tmp_path, pdk_root):
    report, _ = _gen(tmp_path, pdk_root, shape="octagonal", turns=2.75)
    mom = report["inductor"]["mom"]
    assert mom["thickness_um"] == pytest.approx(1.26)
    assert mom["max_thickness_um"] == pytest.approx(
        mom["shortest_leg_um"] / MIN_BAR_ASPECT_RATIO
    )
    film = math.floor(mom["max_thickness_um"]) + 1.0
    _write_tech_lef(
        pdk_root,
        "sky130A/libs.ref/sky130_fd_sc_hd/techlef/a__nom.tlef",
        [("met5", 0.0285)],
    )
    lef = pdk_root / "sky130A/libs.ref/sky130_fd_sc_hd/techlef/a__nom.tlef"
    lef.write_text(
        lef.read_text().replace("THICKNESS 1.0", f"THICKNESS {film}"), "utf-8"
    )
    thick, _ = _gen(tmp_path, pdk_root, shape="octagonal", turns=2.75)
    assert thick["inductor"]["mom"]["thickness_um"] == film
    assert thick["inductor"]["mom"]["compatible"] is False
    assert f"film thickness {film:g} um" in thick["warnings"][0]


def test_min_octagonal_width_is_the_first_width_within_tolerance():
    assert min_octagonal_width_um(0.63, 0.005) == pytest.approx(0.64)
    for steps in range(14, 200):
        width = steps * 0.01
        found = min_octagonal_width_um(width, 0.005)
        assert found >= width - 1e-9
        assert diagonal_width_um(found, 0.005) - found < WIDTH_TOL * found
    # Every width from sqrt(2) * grid / WIDTH_TOL up is within tolerance.
    for width in (0.72, 1.0, 5.0):
        assert min_octagonal_width_um(width, 0.005) == pytest.approx(width)


def _isolated(tmp_path, gds, layer, at_um, name):
    """A stream holding only the polygon on ``layer`` covering ``at_um``."""
    from test_gen_spiral_inductor import _layout, _region

    x, y = (round(value * 1000) for value in at_um)
    near = kdb.Region(kdb.Box(x - 1, y - 1, x + 1, y + 1))
    (polygon,) = _region(_layout(gds), layer).interacting(near).each()
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("segment").shapes(layout.layer(*layer)).insert(polygon)
    path = str(tmp_path / f"{name}.gds")
    layout.write(path)
    return path


def _symmetric(tmp_path, pdk_root, **params):
    """A symmetric winding wide enough that both shapes' corner legs are bars."""
    return _gen(
        tmp_path,
        pdk_root,
        **{
            "topology": "symmetric_ct",
            "turns": 1.5,
            "outer_diameter_um": 150.0,
            "shape": "square",
            **params,
        },
    )


@pytest.mark.parametrize("shape", SHAPES)
def test_mom_solves_each_symmetric_segment_in_isolation(tmp_path, pdk_root, shape):
    """The symmetric winding is three winding-metal polygons, which the solver
    refuses as one conductor; each segment alone is one series trace, and the
    response names it and says whether it is inside the solver's range."""
    report, gds = _symmetric(tmp_path, pdk_root, shape=shape)
    mom = report["inductor"]["mom"]
    assert mom["compatible"] is False
    assert len(mom["issues"]) == 1 and "three polygons" in mom["issues"][0]
    assert [s["name"] for s in mom["segments"]] == [
        "plus_half",
        "minus_half",
        "ct_lead",
    ]
    assert all(s["compatible"] for s in mom["segments"])
    assert len(report["warnings"]) == 1 and "three polygons" in report["warnings"][0]
    assert mom["shortest_leg_um"] == min(s["shortest_leg_um"] for s in mom["segments"])
    assert mom["max_thickness_um"] == pytest.approx(mom["shortest_leg_um"] / 3.0)
    solved = {}
    for segment, landing in zip(mom["segments"], ("plus", "minus", "ct"), strict=True):
        path = _isolated(
            tmp_path,
            gds,
            (72, 20),
            report["inductor"]["landings"][landing],
            segment["name"],
        )
        result = _solve(tmp_path, path, 6)
        assert not isinstance(result, Exception), (segment["name"], result)
        assert result["conductors"] == ["winding"]
        inductance = result["inductance_matrix_nh"][0][0]
        assert math.isfinite(inductance) and inductance > 0.0
        assert result["resistance_ohm"][0] == pytest.approx(
            0.0285 * segment["length_um"] / 5.0, rel=1e-3
        )
        solved[segment["name"]] = inductance
    assert solved["plus_half"] == pytest.approx(solved["minus_half"], rel=1e-9)


def test_symmetric_segment_outside_the_range_is_named_with_what_to_change(
    tmp_path, pdk_root
):
    report, gds = _symmetric(tmp_path, pdk_root, shape="octagonal", turns=3.0)
    mom = report["inductor"]["mom"]
    assert [s["compatible"] for s in mom["segments"]] == [False, False, True]
    assert "not bar-shaped" in mom["segments"][0]["issues"][0]
    assert "use a larger outer_diameter_um" in mom["segments"][0]["issues"][0]
    assert len(report["warnings"]) == 3
    assert sum("plus_half segment" in w for w in report["warnings"]) == 1
    assert sum("minus_half segment" in w for w in report["warnings"]) == 1
    path = _isolated(
        tmp_path, gds, (72, 20), report["inductor"]["landings"]["plus"], "plus"
    )
    refused = _solve(tmp_path, path, 6)
    assert isinstance(refused, Exception) and "not a supported series winding" in str(
        refused
    )
