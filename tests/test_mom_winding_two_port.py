"""Two-port result of `klt mom` on a lone series winding (issue #10061).

The native model (`native/mom/src/two_port.rs`) combines a winding's series
impedance (DC resistance, retarded self impedance and the substrate eddy
correction) with its layered shunt admittance into a pi network, whose
S-parameters, driving-point impedance (port 2 grounded), port Q, Q peak and
self-resonant frequency ride on the frequency sweep. These tests go through
`klt mom`'s spec and JSON contract and the Touchstone export; the limit
checks (low-frequency R and L, reciprocity and passivity, a lossless
substrate adds no loss) live in the Rust module's own tests.

The fixture is the benchmark square spiral of `helpers/mom_winding_fixtures`
(two turns, 2 um legs, 660 um of path), drawn as boxes in a 5 um oxide over
the `examples/em/substrate_eddy` wafer: 750 um of `1e4 S/m` silicon with a
ground plane at its back. The mesh is coarse on purpose (60 um cells, 20 um
panels): the lossy stack's kernels are integrated per cell or panel pair and
per frequency, so this module solves a handful of frequencies in a test's
time and checks passivity, reciprocity and the Q peak and SRF brackets at
that mesh. See `examples/em/spiral_two_port/` for the sensitivity record.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from helpers.mom_winding_fixtures import (
    CONDUCTIVITY_S_PER_M,
    THICKNESS_UM,
    _mitered_outline,
    _spiral_vertices,
    _tiled_spiral_boxes,
    _write_boxes,
    _write_polygons,
)
from klayout_tools.mom import MomError, run_mom, write_touchstone_s2p
from klayout_tools.mom_winding import winding_touchstone_comments

pytest.importorskip(
    "klt_mom_native",
    reason=(
        "klt_mom_native is not built -- run `maturin develop --release` in "
        "native/mom/ (see docs/cli/mom.md#building-the-native-extension)"
    ),
)

#: The spiral's boxes sit at z = 3..5 um, inside the oxide, 3 um of it below.
OXIDE_TOP_UM = 5.0
SPIRAL_BOTTOM_UM = OXIDE_TOP_UM - THICKNESS_UM
WAFER = {
    "z0_um": -750.0,
    "z1_um": 0.0,
    "permittivity": 11.9,
    "conductivity_S_per_m": 1.0e4,
    "ground_plane": True,
}
OXIDE = {"z0_um": 0.0, "z1_um": OXIDE_TOP_UM, "permittivity": 3.9}
#: A lossless slab on a ground plane 5 um below the spiral's bottom face:
#: the closed-form image, no quadrature.
PEC = [
    {"z0_um": -5.0, "z1_um": 0.0, "permittivity": 3.9, "ground_plane": True},
    {"z0_um": 0.0, "z1_um": OXIDE_TOP_UM, "permittivity": 3.9},
]
#: The winding's leg-by-leg DC resistance: rho * length / (width * thickness).
R_DC_OHM = 660.0e-6 / (CONDUCTIVITY_S_PER_M * 4.0e-12)

SEGMENT_UM = 60.0
PANEL_UM = 20.0


def _log_sweep(count: int, lo_hz: float, hi_hz: float) -> list[float]:
    return [lo_hz * (hi_hz / lo_hz) ** (i / (count - 1)) for i in range(count)]


def _solve(
    tmp_path: Path,
    name: str,
    *,
    layers=None,
    ports=None,
    sigma=CONDUCTIVITY_S_PER_M,
    frequencies_hz,
    segment_size_um=SEGMENT_UM,
) -> dict:
    gds = tmp_path / f"{name}.gds"
    _write_boxes(gds, _tiled_spiral_boxes())
    conductor = {
        "layer": "1/0",
        "conductor": "winding",
        "z0_um": SPIRAL_BOTTOM_UM,
        "z1_um": OXIDE_TOP_UM,
    }
    if sigma is not None:
        conductor["conductivity_S_per_m"] = sigma
    spec = {
        "background_permittivity": 3.9,
        "panel_size_um": PANEL_UM,
        "segment_size_um": segment_size_um,
        "frequencies_hz": frequencies_hz,
        "stackup": [conductor, *(layers if layers is not None else [WAFER, OXIDE])],
    }
    if ports is not None:
        spec["ports"] = ports
    spec_path = tmp_path / f"{name}.mom.json"
    spec_path.write_text(json.dumps(spec))
    return run_mom(str(gds), str(spec_path))


def _two_port(point: dict) -> dict:
    return point["winding_two_port"]


def _s(point: dict) -> list[complex]:
    s = point["s_parameters"]
    return [
        complex(s[f"s{jk}_real"], s[f"s{jk}_imag"]) for jk in ("11", "21", "12", "22")
    ]


def _passivity_eigenvalues(s: list[complex]) -> list[float]:
    """Both eigenvalues of `I - S^H S`, a 2x2 Hermitian matrix: each is
    non-negative for a passive network."""
    s11, s21, s12, s22 = s
    m00 = 1.0 - abs(s11) ** 2 - abs(s21) ** 2
    m11 = 1.0 - abs(s12) ** 2 - abs(s22) ** 2
    m01 = -(s11.conjugate() * s12 + s21.conjugate() * s22)
    half = 0.5 * (m00 + m11)
    radius = math.hypot(0.5 * (m00 - m11), abs(m01))
    return [half - radius, half + radius]


# --- acceptance: a spiral over a conductive substrate ------------------------


@pytest.fixture(scope="module")
def wafer_report(tmp_path_factory):
    return _solve(
        tmp_path_factory.mktemp("wafer"),
        "spiral",
        ports=[{}, {}],
        frequencies_hz=_log_sweep(6, 1.0e9, 1.0e11),
    )


def test_spiral_over_a_conductive_wafer_has_a_bracketed_q_peak_and_srf(wafer_report):
    """A winding with two terminal ports over a conductive stack returns
    finite two-port S-parameters at every frequency, and the sweep brackets
    an interior port-Q maximum and the first inductive-to-capacitive
    crossing of the driving-point impedance."""
    frequencies_hz = _log_sweep(6, 1.0e9, 1.0e11)
    report = wafer_report
    points = report["full_wave_sweep"]
    assert [p["frequency_hz"] for p in points] == frequencies_hz
    # The terminal ports take no position; the default impedance is applied.
    assert report["ports"] == [{"reference_impedance_ohm": 50.0}] * 2

    for point in points:
        s = _s(point)
        assert all(math.isfinite(v.real) and math.isfinite(v.imag) for v in s)
        # Reciprocal, and passive to the stated numerical tolerance.
        assert s[1] == pytest.approx(s[2], rel=1e-12, abs=1e-15)
        assert min(_passivity_eigenvalues(s)) >= -1e-12
        w = _two_port(point)
        # The series branch is R_dc plus the sweep's two matrices.
        substrate = point["substrate_impedance_real_ohm"][0][0]
        assert substrate > 0.0, "the wafer's eddy loss"
        assert w["series_impedance_real_ohm"] == pytest.approx(
            R_DC_OHM + substrate + point["impedance_matrix_real_ohm"][0][0],
            rel=1e-9,
        )
        assert w["series_impedance_imag_ohm"] == pytest.approx(
            point["impedance_matrix_imag_ohm"][0][0]
            + point["substrate_impedance_imag_ohm"][0][0],
        )
        # Z is the series branch shunted by half the admittance: B / D.
        zs = complex(w["series_impedance_real_ohm"], w["series_impedance_imag_ohm"])
        y = complex(w["shunt_admittance_real_s"], w["shunt_admittance_imag_s"])
        z = zs / (1.0 + zs * y / 2.0)
        assert z == pytest.approx(
            complex(
                w["driving_point_impedance_real_ohm"],
                w["driving_point_impedance_imag_ohm"],
            )
        )
        assert w["port_q"] == pytest.approx(z.imag / z.real)

    summary = report["winding_two_port_summary"]
    assert (summary["sweep_min_hz"], summary["sweep_max_hz"]) == (1.0e9, 1.0e11)

    # An interior maximum: the peak is a sample above both its neighbours.
    peak_index = points.index(
        next(
            p
            for p in points
            if p["frequency_hz"] == summary["port_q_peak_frequency_hz"]
        )
    )
    assert 0 < peak_index < len(points) - 1
    assert summary["port_q_peak"] == _two_port(points[peak_index])["port_q"]
    assert summary["port_q_peak"] > 1.0, "a useful inductor"
    assert summary["port_q_peak_bracket_hz"] == [
        points[peak_index - 1]["frequency_hz"],
        points[peak_index + 1]["frequency_hz"],
    ]
    assert all(
        _two_port(p)["port_q"] < summary["port_q_peak"]
        for p in points
        if p is not points[peak_index]
    )

    # The first crossing of Im Z from above, between consecutive samples,
    # every earlier sample inductive, and the peak below it.
    reactance = [_two_port(p)["driving_point_impedance_imag_ohm"] for p in points]
    lo, hi = summary["self_resonant_bracket_hz"]
    lo_index = next(i for i, p in enumerate(points) if p["frequency_hz"] == lo)
    assert points[lo_index + 1]["frequency_hz"] == hi
    assert lo < summary["self_resonant_frequency_hz"] <= hi
    assert reactance[lo_index] > 0.0 >= reactance[lo_index + 1]
    assert all(x > 0.0 for x in reactance[: lo_index + 1])
    assert summary["port_q_peak_frequency_hz"] < summary["self_resonant_frequency_hz"]


def test_recorded_spiral_example_matches_wafer_series_impedance_at_1_ghz(wafer_report):
    # The coarse example and the test share a mesh and a 1 GHz sample.
    results_path = (
        Path(__file__).resolve().parents[1] / "examples/em/spiral_two_port/results.json"
    )
    recorded = json.loads(results_path.read_text())["coarse"]["points"][0]
    point = wafer_report["full_wave_sweep"][0]
    assert point["frequency_hz"] == recorded["frequency_hz"] == 1.0e9
    winding = _two_port(point)
    assert recorded["series_impedance_ohm"] == pytest.approx(
        [winding["series_impedance_real_ohm"], winding["series_impedance_imag_ohm"]],
        rel=1.0e-7,
    )


def test_winding_without_ports_keeps_the_series_only_result(tmp_path):
    report = _solve(tmp_path, "bare", frequencies_hz=[1.0e9])
    point = report["full_wave_sweep"][0]
    assert "s_parameters" not in point
    assert "winding_two_port" not in point
    assert "winding_two_port_summary" not in report
    assert "ports" not in report


def test_zero_conductivity_substrate_adds_no_loss(tmp_path):
    """The ground-plane image alone: no substrate resistance, no shunt
    conductance, and a positive port Q."""
    report = _solve(
        tmp_path, "pec", layers=PEC, ports=[{}, {}], frequencies_hz=[1.0e9, 1.0e10]
    )
    for point in report["full_wave_sweep"]:
        assert point["substrate_impedance_real_ohm"][0][0] == 0.0
        assert point["substrate_impedance_imag_ohm"][0][0] < 0.0
        w = _two_port(point)
        assert w["shunt_admittance_real_s"] == 0.0
        assert w["series_impedance_real_ohm"] == pytest.approx(
            R_DC_OHM + point["impedance_matrix_real_ohm"][0][0], rel=1e-9
        )
        assert w["port_q"] > 0.0


# --- an unbracketed sweep is reported as such, never extrapolated -----------


def test_an_unbracketed_sweep_reports_null_and_says_so(tmp_path):
    frequencies_hz = [1.0e8, 3.0e8, 9.0e8]
    report = _solve(
        tmp_path, "low", layers=[OXIDE], ports=[{}, {}], frequencies_hz=frequencies_hz
    )
    points = report["full_wave_sweep"]
    q = [_two_port(p)["port_q"] for p in points]
    assert q == sorted(q), "below both features Q only rises"
    assert all(_two_port(p)["driving_point_impedance_imag_ohm"] > 0.0 for p in points)
    summary = report["winding_two_port_summary"]
    for key in (
        "port_q_peak",
        "port_q_peak_frequency_hz",
        "port_q_peak_bracket_hz",
        "self_resonant_frequency_hz",
        "self_resonant_bracket_hz",
    ):
        assert summary[key] is None, key
    assert (summary["sweep_min_hz"], summary["sweep_max_hz"]) == (1.0e8, 9.0e8)
    comments = winding_touchstone_comments(report)
    assert any(
        "port Q peak: not bracketed by the sweep (1e+08 to 9e+08 Hz, 3 points)" in c
        for c in comments
    )
    assert any("self-resonant frequency: not bracketed" in c for c in comments)
    assert not any("extrapolat" in c and "not extrapolated" not in c for c in comments)


# --- requests the model cannot represent name the condition -----------------


# A uniform oxide exercises port validation without integrating a ground-plane image.
@pytest.mark.parametrize(
    ("layers", "ports", "sigma", "condition"),
    [
        (
            [],
            [{"reference_impedance_ohm": 50.0}] * 2,
            CONDUCTIVITY_S_PER_M,
            "dielectric_stack",
        ),
        (
            [OXIDE],
            [{"reference_impedance_ohm": 50.0}],
            CONDUCTIVITY_S_PER_M,
            "exactly two ports",
        ),
        (
            [OXIDE],
            [{"position_um": 0.0}, {"position_um": 50.0}],
            CONDUCTIVITY_S_PER_M,
            "take no position",
        ),
        ([OXIDE], [{}, {}], None, "conductivity_s_per_m"),
        (
            [OXIDE],
            [{"reference_impedance_ohm": -50.0}, {}],
            CONDUCTIVITY_S_PER_M,
            "positive",
        ),
    ],
)
def test_unrepresentable_requests_name_the_condition(
    tmp_path, layers, ports, sigma, condition
):
    with pytest.raises(MomError, match=condition):
        _solve(
            tmp_path,
            "bad",
            layers=layers,
            ports=ports,
            sigma=sigma,
            frequencies_hz=[1.0e9],
        )


def test_a_polygon_winding_is_refused_not_approximated(tmp_path):
    """Drawn as one polygon outline, the winding's shunt would be charged on
    the outline's bounding box while its series path reads the outline."""
    gds = tmp_path / "outline.gds"
    _write_polygons(gds, [_mitered_outline(_spiral_vertices(), 2.0)])
    spec = {
        "background_permittivity": 3.9,
        "panel_size_um": PANEL_UM,
        "segment_size_um": 10.0,
        "frequencies_hz": [1.0e9],
        "ports": [{}, {}],
        "stackup": [
            {
                "layer": "1/0",
                "conductor": "winding",
                "z0_um": SPIRAL_BOTTOM_UM,
                "z1_um": OXIDE_TOP_UM,
                "conductivity_S_per_m": CONDUCTIVITY_S_PER_M,
            },
            OXIDE,
        ],
    }
    spec_path = tmp_path / "outline.mom.json"
    spec_path.write_text(json.dumps(spec))
    with pytest.raises(MomError, match="polygon outlines"):
        run_mom(str(gds), str(spec_path))


# --- the Touchstone export ----------------------------------------------------


def test_touchstone_comments_report_the_winding_quantities_with_units(wafer_report):
    report = wafer_report
    summary = report["winding_two_port_summary"]
    text = write_touchstone_s2p(report)
    lines = text.splitlines()
    comments = [line for line in lines if line.startswith("!")]
    # The data layout is untouched: one option line, one line per frequency.
    assert lines.count("# HZ S RI R 50.0") == 1
    data = [line for line in lines if line and not line.startswith(("!", "#"))]
    assert len(data) == len(report["full_wave_sweep"])
    assert all(line.startswith("! ") for line in comments)
    joined = "\n".join(comments)
    assert "port 1 is the winding's start terminal" in joined
    assert "port 2 grounded" in joined
    for point in report["full_wave_sweep"]:
        assert (
            f"port Q at {point['frequency_hz']:.6g} Hz: "
            f"{_two_port(point)['port_q']:.6g}" in joined
        )
    assert (
        f"port Q peak: {summary['port_q_peak']:.6g} dimensionless, bracketed by"
        in joined
    )
    assert (
        f"port Q peak frequency: {summary['port_q_peak_frequency_hz']:.6g} Hz" in joined
    )
    crossing = "(first Im Z crossing, inductive to capacitive)"
    assert (
        f"self-resonant frequency {crossing}: "
        f"{summary['self_resonant_frequency_hz']:.6g} Hz, bracketed by" in joined
    )
    lo, hi = summary["self_resonant_bracket_hz"]
    assert f"{lo:.6g} and {hi:.6g} Hz" in joined
    assert "sweep coverage 1e+09 to 1e+11 Hz, 6 points" in joined


def test_touchstone_comments_are_unchanged_for_a_line_report():
    """A transmission-line report has no winding summary and gains no comment."""
    report = {
        "file": "line.gds",
        "spec": "line.mom.json",
        "ports": [
            {"position_um": 0.0, "reference_impedance_ohm": 50.0},
            {"position_um": 500.0, "reference_impedance_ohm": 50.0},
        ],
        "full_wave_sweep": [
            {
                "frequency_hz": 1.0e9,
                "s_parameters": {
                    "s11_real": 0.0,
                    "s11_imag": 0.0,
                    "s12_real": 1.0,
                    "s12_imag": 0.0,
                    "s21_real": 1.0,
                    "s21_imag": 0.0,
                    "s22_real": 0.0,
                    "s22_imag": 0.0,
                },
            }
        ],
    }
    assert winding_touchstone_comments(report) == []
    comments = [
        line
        for line in write_touchstone_s2p(report).splitlines()
        if line.startswith("!")
    ]
    assert len(comments) == 4
    assert all("winding" not in line for line in comments)
