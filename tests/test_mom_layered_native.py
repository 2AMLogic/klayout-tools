"""Native layered shunt checks on rectangular conductors."""

import json
import math

import pytest

native = pytest.importorskip("klt_mom_native")


def test_full_wave_and_layered_shunt_share_frequency_list():
    # Two 12 x 2 x 2 um parallel bars on a conductive layer: the shunt and
    # the full-wave sweep share the frequency list, and only the sweep
    # gains the substrate's series-impedance correction (issue #10060).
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
            {"z0_um": -2, "z1_um": 0, "permittivity": 6, "conductivity_s_per_m": 0.12}
        ]
    }
    layered = json.loads(native.solve_mom_json(json.dumps(request)))
    assert [p["frequency_hz"] for p in layered["shunt_sweep"]] == [1e9]
    for point, plain in zip(
        layered["full_wave_sweep"], homogeneous["full_wave_sweep"], strict=True
    ):
        assert point["frequency_hz"] == plain["frequency_hz"] == 1e9
        assert point["impedance_matrix_real_ohm"] == plain["impedance_matrix_real_ohm"]
        assert point["impedance_matrix_imag_ohm"] == plain["impedance_matrix_imag_ohm"]
        assert "substrate_impedance_real_ohm" not in plain
        assert len(point["substrate_impedance_real_ohm"]) == 2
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


def _conductor(name, x0, x1, y1, z0, z1):
    return {
        "name": name,
        "boxes": [
            {
                "x0_um": x0,
                "x1_um": x1,
                "y0_um": 0,
                "y1_um": y1,
                "z0_um": z0,
                "z1_um": z1,
            }
        ],
    }


@pytest.mark.parametrize("grounded", [True, False])
def test_ground_gap_warning_uses_each_panels_width(grounded):
    # The near pad sits below one panel width, the resolved pad at equality,
    # and the small pad has a sub-mesh width smaller than its gap.
    # An open stack has the same material at its lower face but no PEC image.
    request = {
        "background_permittivity": 1,
        "panel_size_um": 1,
        "dielectric_stack": {
            "layers": [
                {"z0_um": -1, "z1_um": 1, "permittivity": 6, "ground_plane": grounded}
            ]
        },
        "conductors": [
            _conductor("near", 0, 8, 8, -0.95, -0.95),
            _conductor("resolved", 10, 12, 2, 0, 0),
            _conductor("small", 14, 14.25, 0.25, -0.5, -0.5),
        ],
    }
    report = json.loads(native.solve_mom_json(json.dumps(request)))
    warnings = [w for w in report["warnings"] if "ground_plane" in w]
    assert len(warnings) == int(grounded)
    if grounded:
        assert '"near"' in warnings[0]
        assert "0.0500 um" in warnings[0] and "panel_size_um" in warnings[0]


def test_thick_conductors_straddling_a_dielectric_interface():
    request = {
        "background_permittivity": 2,
        "panel_size_um": 0.25,
        "dielectric_stack": {
            "layers": [
                {"z0_um": 0, "z1_um": 1, "permittivity": 6, "ground_plane": True}
            ]
        },
        "conductors": [
            _conductor("left", 0, 2, 2, 0.75, 1.25),
            _conductor("right", 3, 5, 2, 0.75, 1.25),
        ],
    }
    # Independent grounded-slab image series with analytic rectangle integrals
    # on the same mesh (PR #10641 review). Check both drives, including sidewalls.
    cap = json.loads(native.solve_mom_json(json.dumps(request)))[
        "capacitance_matrix_ff"
    ]
    for i in range(2):
        assert cap[i][i] == pytest.approx(0.7864, rel=0.006)
        assert cap[i][1 - i] == pytest.approx(-0.0589, rel=0.016)


@pytest.mark.parametrize(
    ("side", "eps_above", "expected"),
    [
        (1, 1, 1.079),
        (8, 1, 68.30),
        (8, 5.99, 69.84),
    ],
)
def test_pad_on_a_thin_layer_keeps_the_plane_in_its_self_term(
    side, eps_above, expected
):
    # #10662: a pad on top of a 0.05 um eps 6 layer over a PEC plane. The
    # plane's image reaches the panel through the layer, so it lives in the
    # numerically integrated part of the layered kernel, only as wide as the
    # layer; the self term's order-4 rule stepped over it (0.645 fF for one
    # panel, 41.02 and 54.93 fF for the pad). The values are closed-form
    # image-series references (native/mom/src/solver/tests/thin_layer.rs).
    request = {
        "background_permittivity": eps_above,
        "panel_size_um": 1,
        "dielectric_stack": {
            "layers": [
                {"z0_um": 0, "z1_um": 0.05, "permittivity": 6, "ground_plane": True}
            ]
        },
        "conductors": [_conductor("pad", 0, side, side, 0.05, 0.05)],
    }
    cap = json.loads(native.solve_mom_json(json.dumps(request)))[
        "capacitance_matrix_ff"
    ]
    assert cap[0][0] == pytest.approx(expected, rel=0.01)


def test_layered_near_pair_is_independent_of_conductor_order():
    # Unequal single-panel widths give different integrals in the two source
    # directions. Interchanging conductors must only permute the Maxwell matrix.
    request = {
        "background_permittivity": 2,
        "panel_size_um": 2,
        "dielectric_stack": {"layers": [{"z0_um": -1, "z1_um": 0, "permittivity": 6}]},
        "conductors": [
            _conductor("small", 0, 0.5, 0.5, 0, 0),
            _conductor("large", 0, 1.5, 1.5, 0.5, 0.5),
        ],
    }
    cap = json.loads(native.solve_mom_json(json.dumps(request)))[
        "capacitance_matrix_ff"
    ]
    request["conductors"].reverse()
    rev = json.loads(native.solve_mom_json(json.dumps(request)))[
        "capacitance_matrix_ff"
    ]
    for i in range(2):
        assert rev[1 - i][::-1] == pytest.approx(cap[i], rel=1e-12)


def test_layered_solve_rejects_coincident_panel_centres():
    request = {
        "background_permittivity": 2,
        "dielectric_stack": {"layers": [{"z0_um": -1, "z1_um": 0, "permittivity": 6}]},
        "conductors": [_conductor(name, 0, 0.5, 0.5, 0, 0) for name in ("a", "b")],
    }
    with pytest.raises(ValueError, match="coincident panel centres"):
        native.solve_mom_json(json.dumps(request))


def test_vertical_wall_self_capacitance_includes_ground_image():
    # A single 1 x 1 um vertical panel centred at z=0.75. In a uniform
    # dielectric above a PEC, its potential is the direct term minus the
    # potential of the mirrored panel: both rectangle integrals are analytic.
    request = {
        "background_permittivity": 6,
        "panel_size_um": 1,
        "dielectric_stack": {
            "layers": [
                {"z0_um": 0, "z1_um": 2, "permittivity": 6, "ground_plane": True}
            ]
        },
        "conductors": [_conductor("wall", 0, 0, 1, 0.25, 1.25)],
    }
    report = json.loads(native.solve_mom_json(json.dumps(request)))
    assert report["panel_count"] == 1

    def primitive(z):
        # Integrate 1/r across y=[-0.5,0.5] and up to z in the panel plane.
        return 2 * (0.5 * math.asinh(z / 0.5) + z * math.asinh(0.5 / z))

    image = primitive(2) - primitive(1)
    potential = 4 * math.asinh(1) - image
    expected_ff = 4 * math.pi * 8.8541878128e-12 * 6 * 1e9 / potential
    assert report["capacitance_matrix_ff"][0][0] == pytest.approx(expected_ff, rel=1e-5)
