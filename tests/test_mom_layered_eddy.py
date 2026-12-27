"""Substrate eddy-current correction on the full-wave sweep (issue #10060)."""

import json
import math
from pathlib import Path

import klayout.db as kdb
import pytest

import klayout_tools.mom as mom
from klayout_tools.mom import MomError

pytest.importorskip(
    "klt_mom_native",
    reason=(
        "klt_mom_native is not built -- run `maturin develop --release` in "
        "native/mom/ (see docs/cli/mom.md#building-the-native-extension)"
    ),
)

#: Four 100 um bars in a square, 2 x 2 um, 5 um above the wafer surface.
LOOP = [
    {"layer": f"{layer}/0", "conductor": name, "z0_um": 5.0, "z1_um": 7.0}
    for layer, name in enumerate(("south", "east", "north", "west"), start=1)
]
SIGNS = [1.0, 1.0, -1.0, -1.0]
WAFER = [
    {"z0_um": 0.0, "z1_um": 3.0, "permittivity": 3.9},
    {"z0_um": -750.0, "z1_um": 0.0, "permittivity": 11.9, "resistivity_ohm_cm": 0.01},
]
PEC = [{"z0_um": 0.0, "z1_um": 3.0, "permittivity": 3.9, "ground_plane": True}]
#: The cross-check fixture of `examples/em/substrate_eddy`: the 0.01 ohm cm
#: wafer with a ground plane at its back, on and off.
GROUNDED_WAFER = [
    {"z0_um": 0.0, "z1_um": 3.0, "permittivity": 3.9},
    {
        "z0_um": -750.0,
        "z1_um": 0.0,
        "permittivity": 11.9,
        "resistivity_ohm_cm": 0.01,
        "ground_plane": True,
    },
]
GROUNDED_DIELECTRIC = [
    {**GROUNDED_WAFER[0]},
    {k: v for k, v in GROUNDED_WAFER[1].items() if k != "resistivity_ohm_cm"},
]
_RESULTS = (
    Path(__file__).resolve().parents[1] / "examples/em/substrate_eddy/results.json"
)


def _um(v):
    return int(round(v / 0.001))


def _write_loop(path):
    """One 2 um wide bar per conductor on its own layer: a closed square."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("LOOP")
    boxes = {
        "south": (0, 0, 100, 2),
        "east": (98, 2, 100, 98),
        "north": (0, 98, 100, 100),
        "west": (0, 2, 2, 98),
    }
    for layer, entry in enumerate(LOOP, start=1):
        x0, y0, x1, y1 = boxes[entry["conductor"]]
        cell.shapes(layout.layer(layer, 0)).insert(
            kdb.Box.new(_um(x0), _um(y0), _um(x1), _um(y1))
        )
    layout.write(str(path))


@pytest.fixture
def loop(tmp_path):
    gds = tmp_path / "loop.gds"
    _write_loop(gds)
    return gds


def _spec(path, layers, frequencies_hz, segment_size_um=5.0):
    spec = {
        "background_permittivity": 3.9,
        "panel_size_um": 4.0,
        "segment_size_um": segment_size_um,
        "frequencies_hz": frequencies_hz,
    }
    if layers is not None:
        spec["stackup"] = [*layers, *LOOP]
    else:
        spec["stackup"] = LOOP
    path.write_text(json.dumps(spec))
    return str(path)


def _correction(point):
    return [
        [complex(re, im) for re, im in zip(row_re, row_im, strict=True)]
        for row_re, row_im in zip(
            point["substrate_impedance_real_ohm"],
            point["substrate_impedance_imag_ohm"],
            strict=True,
        )
    ]


def _loop_impedance(z):
    return sum(
        sp * sq * z[p][q] for p, sp in enumerate(SIGNS) for q, sq in enumerate(SIGNS)
    )


def test_the_correction_rides_on_the_sweep_only_with_a_stack(loop, tmp_path):
    homogeneous = mom.run_mom(str(loop), _spec(tmp_path / "plain.json", None, [1e9]))
    assert "substrate_impedance_real_ohm" not in homogeneous["full_wave_sweep"][0]

    report = mom.run_mom(str(loop), _spec(tmp_path / "pec.json", PEC, [1e6, 4e6]))
    assert any("eddy-current" in w for w in report["warnings"])
    assert not any(
        "PEEC and full-wave outputs exclude" in w for w in report["warnings"]
    )
    for point in report["full_wave_sweep"]:
        z = _correction(point)
        assert len(z) == 4
        assert z[0][1] == z[1][0] == pytest.approx(z[2][3])
        # A lossless plane is a pure image: no resistance, less flux.
        assert all(value.real == 0 for row in z for value in row)
        assert all(z[i][i].imag < 0 for i in range(4))
        assert z[0][2].imag < 0 and z[1][3].imag < 0
        assert z[0][1] == 0  # perpendicular bars: dl . dl' vanishes
        assert _loop_impedance(z).imag < 0


def test_ground_plane_image_matches_the_parallel_filament_formula(loop, tmp_path):
    """Im Z / omega over a PEC is the bar's mutual inductance with the
    mirrored bar across the plane: the parallel-filament closed form the
    PEEC module documents, M = mu0 l / (2 pi) [asinh(l/d) - sqrt(1 + (d/l)^2)
    + d/l], up to the axial Riemann sum."""
    spec = _spec(tmp_path / "pec.json", PEC, [1e9], segment_size_um=2.0)
    report = mom.run_mom(str(loop), spec)
    z = _correction(report["full_wave_sweep"][0])
    mu0 = 4e-7 * math.pi
    for (p, q), (length, gap) in {
        (0, 0): (100.0, 12.0),  # south and its own image, 2 x 6 um below
        (0, 2): (100.0, math.hypot(98.0, 12.0)),  # south / mirrored north
    }.items():
        expected_nh = (
            mu0
            * length
            * 1e-6
            / (2 * math.pi)
            * (
                math.asinh(length / gap)
                - math.sqrt(1 + (gap / length) ** 2)
                + gap / length
            )
            * 1e9
        )
        image_nh = -z[p][q].imag / (math.tau * 1e9) * 1e9
        assert image_nh == pytest.approx(expected_nh, rel=0.01)


def test_a_conductive_wafer_adds_f_squared_loss_to_a_closed_loop(loop, tmp_path):
    report = mom.run_mom(str(loop), _spec(tmp_path / "wafer.json", WAFER, [1e6, 2e6]))
    losses = [_loop_impedance(_correction(p)) for p in report["full_wave_sweep"]]
    for z in losses:
        assert z.real > 0 and z.imag < 0
    assert losses[1].real / losses[0].real == pytest.approx(4.0, rel=0.05)


@pytest.mark.parametrize(
    "layers, message",
    [
        (WAFER, "inside the conductive layer"),
        (PEC, "along z"),
    ],
)
def test_vertical_bars_and_buried_conductors_are_refused(tmp_path, layers, message):
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("BAR")
    extent = (50, 2) if layers is WAFER else (2, 2)
    cell.shapes(layout.layer(1, 0)).insert(
        kdb.Box.new(0, 0, _um(extent[0]), _um(extent[1]))
    )
    layout.write(str(tmp_path / "bar.gds"))
    z0, z1 = (-1.0, 1.0) if layers is WAFER else (1.0, 11.0)
    spec = {
        "background_permittivity": 3.9,
        "panel_size_um": 4.0,
        "frequencies_hz": [1e9],
        "stackup": [
            *layers,
            {
                "layer": "1/0",
                "conductor": "bar",
                "z0_um": z0,
                "z1_um": z1,
            },
        ],
    }
    path = tmp_path / "bar.json"
    path.write_text(json.dumps(spec))
    with pytest.raises(MomError, match=message):
        mom.run_mom(str(tmp_path / "bar.gds"), str(path))


def test_the_loop_correction_stays_within_the_recorded_fem_tolerance(loop, tmp_path):
    """The independent solver cross-check of `examples/em/substrate_eddy`:
    the loop's conductivity-on minus conductivity-off correction, with the
    wafer's ground plane, against the geode-fem values recorded in its
    `results.json`. The tolerance is the largest relative change of either
    component at either frequency on the last FEM refinement (box_350 to
    box_500). The 1 GHz inductive part comes closest to that limit because
    the side walls are only about three skin depths from the loop."""
    check = json.loads(_RESULTS.read_text())["cross_check"]
    frequencies = [point["frequency_hz"] for point in check["points"]]
    with_wafer = _spec(
        tmp_path / "on.json", GROUNDED_WAFER, frequencies, segment_size_um=1.0
    )
    without = _spec(
        tmp_path / "off.json", GROUNDED_DIELECTRIC, frequencies, segment_size_um=1.0
    )
    on = [
        _loop_impedance(_correction(p))
        for p in mom.run_mom(str(loop), with_wafer)["full_wave_sweep"]
    ]
    off = [
        _loop_impedance(_correction(p))
        for p in mom.run_mom(str(loop), without)["full_wave_sweep"]
    ]
    for point, z_on, z_off in zip(check["points"], on, off, strict=True):
        delta = z_on - z_off
        fem_re, fem_im = point["fem_delta_ohm"]
        assert delta.real == pytest.approx(fem_re, rel=check["tolerance_relative"])
        assert delta.imag == pytest.approx(fem_im, rel=check["tolerance_relative"])
        assert delta.real > 0 and delta.imag < 0
