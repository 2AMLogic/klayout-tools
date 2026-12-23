"""Native layered shunt checks on rectangular conductors."""

import json
import math

import pytest

native = pytest.importorskip("klt_mom_native")


def test_full_wave_and_layered_shunt_share_frequency_list():
    # Two 12 x 2 x 2 um parallel bars spanning the dielectric interface.
    request = {
        "background_permittivity": 1,
        "panel_size_um": 2,
        "frequencies_hz": [1e9],
        "conductors": [
            {
                "name": name,
                "boxes": [
                    {
                        "x0_um": 0,
                        "x1_um": 12,
                        "y0_um": y,
                        "y1_um": y + 2,
                        "z0_um": 0,
                        "z1_um": 2,
                    }
                ],
            }
            for name, y in [("go", 0), ("return", 4)]
        ],
    }
    homogeneous = json.loads(native.solve_mom_json(json.dumps(request)))
    request["dielectric_stack"] = {
        "layers": [
            {"z0_um": -2, "z1_um": 1, "permittivity": 6, "conductivity_s_per_m": 0.12}
        ]
    }
    layered = json.loads(native.solve_mom_json(json.dumps(request)))
    assert layered["full_wave_sweep"] == homogeneous["full_wave_sweep"]
    assert layered["capacitance_matrix_ff"] != homogeneous["capacitance_matrix_ff"]
    assert layered["shunt_sweep"][0]["admittance_matrix_real_s"][0][0] > 0


def test_wide_pad_over_ground_approaches_parallel_plate_admittance():
    # A 1 um gap under a wide equipotential pad in a conducting dielectric.
    # The upper dielectric boundary is far from the pad. Normal current in
    # the gap dominates, Y = (sigma + j omega epsilon) area / gap.
    request = {
        "background_permittivity": 3.9,
        "dielectric_stack": {
            "layers": [
                {
                    "z0_um": 0,
                    "z1_um": 10000,
                    "permittivity": 6,
                    "conductivity_s_per_m": 0.12,
                    "ground_plane": True,
                }
            ]
        },
        "conductors": [
            {
                "name": "pad",
                "boxes": [
                    {
                        "x0_um": 0,
                        "x1_um": 200,
                        "y0_um": 0,
                        "y1_um": 100,
                        "z0_um": 1,
                        "z1_um": 1,
                    }
                ],
            }
        ],
        "shunt_only": True,
        "frequencies_hz": [5e8, 2e9],
        "panel_size_um": 200,
    }
    data = json.loads(native.solve_mom_json(json.dumps(request)))
    for point in data["shunt_sweep"]:
        area_over_gap_m = 200 * 100 * 1e-6
        expected = (
            complex(0.12, math.tau * point["frequency_hz"] * 6 * 8.8541878128e-12)
            * area_over_gap_m
        )
        assert point["admittance_matrix_real_s"][0][0] == pytest.approx(
            expected.real, rel=0.03
        )
        assert point["admittance_matrix_imag_s"][0][0] == pytest.approx(
            expected.imag, rel=0.03
        )
