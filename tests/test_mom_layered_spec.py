"""``klt mom`` spec validation for dielectric layers, without a native solve.

The dielectric entries of a ``stackup`` (issue #10058, phase 1) are parsed
and validated by :func:`klayout_tools.mom_spec.resolve_mom_spec` before any
solver runs, so their contract is testable with no layout and no
``klt_mom_native`` -- the same split ``tests/test_mom_python_contract.py``
makes for the conductor stackup. The native request and report side is
``tests/test_mom_layered.py``.
"""

import json

import pytest

from klayout_tools.mom import MomError
from klayout_tools.mom_spec import resolve_mom_spec

#: An IHP-like wafer under a 2 um oxide: 750 um, 50 ohm cm bulk; 3.75 um,
#: 20 ohm cm epi; lossless oxide. Listed top first on purpose.
WAFER = [
    {"z0_um": 0.0, "z1_um": 2.0, "permittivity": 3.9},
    {"z0_um": -3.75, "z1_um": 0.0, "permittivity": 11.9, "resistivity_ohm_cm": 20.0},
    {
        "z0_um": -753.75,
        "z1_um": -3.75,
        "permittivity": 11.9,
        "resistivity_ohm_cm": 50.0,
        "ground_plane": True,
    },
]

#: The same stack as native-request layers, bottom to top (``100 / rho``).
WAFER_LAYERS = [
    {
        "z0_um": -753.75,
        "z1_um": -3.75,
        "permittivity": 11.9,
        "conductivity_s_per_m": 2.0,
        "ground_plane": True,
    },
    {
        "z0_um": -3.75,
        "z1_um": 0.0,
        "permittivity": 11.9,
        "conductivity_s_per_m": 5.0,
        "ground_plane": False,
    },
    {
        "z0_um": 0.0,
        "z1_um": 2.0,
        "permittivity": 3.9,
        "conductivity_s_per_m": 0.0,
        "ground_plane": False,
    },
]

CONDUCTOR = {"layer": "1/0", "conductor": "top", "z0_um": 2.0, "z1_um": 2.0}


def _resolve(tmp_path, layers, conductors=(CONDUCTOR,), **extra):
    """``resolve_mom_spec`` on a spec with these layers, conductors and keys."""
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "background_permittivity": 1.0,
                "stackup": [*layers, *conductors],
                **extra,
            }
        )
    )
    return resolve_mom_spec(str(spec_path))


def test_layers_are_sorted_converted_and_lossless_by_default(tmp_path):
    _spec, _ports, _echo, layers = _resolve(tmp_path, WAFER)

    assert layers == WAFER_LAYERS
    assert _echo is None


def test_a_conductor_only_stackup_has_no_layers(tmp_path):
    assert _resolve(tmp_path, [])[3] == []
    assert (
        _resolve(tmp_path, [], conductors=(CONDUCTOR, {**CONDUCTOR, "conductor": "b"}))[
            3
        ]
        == []
    )


def test_comments_integers_and_an_explicit_conductivity_are_accepted(tmp_path):
    layers = [
        {"z0_um": 0, "z1_um": 1, "permittivity": 3.9, "_comment": ["field oxide"]},
        {"z0_um": 1, "z1_um": 2.5, "permittivity": 7.0, "conductivity_S_per_m": 1e-6},
    ]

    assert _resolve(tmp_path, layers)[3] == [
        {
            "z0_um": 0.0,
            "z1_um": 1.0,
            "permittivity": 3.9,
            "conductivity_s_per_m": 0.0,
            "ground_plane": False,
        },
        {
            "z0_um": 1.0,
            "z1_um": 2.5,
            "permittivity": 7.0,
            "conductivity_s_per_m": 1e-6,
            "ground_plane": False,
        },
    ]


def test_layers_may_differ_by_floating_point_noise_at_their_shared_face(tmp_path):
    layers = _resolve(
        tmp_path,
        [
            {"z0_um": -3.75, "z1_um": 0.0, "permittivity": 11.9},
            {"z0_um": 1e-12, "z1_um": 2.0, "permittivity": 3.9},
        ],
    )[3]

    assert [layer["permittivity"] for layer in layers] == [11.9, 3.9]


@pytest.mark.parametrize(
    "layers, message",
    [
        ([{"z0_um": 0, "z1_um": 1}], "missing 'permittivity'"),
        ([{"z1_um": 1, "permittivity": 3.9}], "missing 'z0_um'"),
        ([{"z0_um": 0, "permittivity": 3.9}], "missing 'z1_um'"),
        ([{"z0_um": 0, "z1_um": 1, "permittivity": 0}], "must be positive"),
        ([{"z0_um": 0, "z1_um": 1, "permittivity": -3.9}], "must be positive"),
        ([{"z0_um": 0, "z1_um": 1, "permittivity": "3.9"}], "must be a finite number"),
        ([{"z0_um": 0, "z1_um": 1, "permittivity": True}], "must be a finite number"),
        (
            [{"z0_um": 0, "z1_um": 1, "permittivity": 10**400}],
            "must be a finite number",
        ),
        (
            [{"z0_um": 0, "z1_um": 1, "permittivity": float("nan")}],
            "must be a finite number",
        ),
        ([{"z0_um": 0, "z1_um": float("inf"), "permittivity": 3.9}], "finite number"),
        ([{"z0_um": 1, "z1_um": 1, "permittivity": 3.9}], "z1_um > z0_um"),
        ([{"z0_um": 1, "z1_um": 0, "permittivity": 3.9}], "z1_um > z0_um"),
        (
            [
                {
                    "z0_um": 0,
                    "z1_um": 1,
                    "permittivity": 3.9,
                    "conductivity_S_per_m": 2.0,
                    "resistivity_ohm_cm": 50.0,
                }
            ],
            "state one, not both",
        ),
        (
            [{"z0_um": 0, "z1_um": 1, "permittivity": 3.9, "conductivity_S_per_m": -1}],
            "must not be negative",
        ),
        (
            [
                {
                    "z0_um": 0,
                    "z1_um": 1,
                    "permittivity": 3.9,
                    "conductivity_S_per_m": "2",
                }
            ],
            "must be a finite number",
        ),
        (
            [{"z0_um": 0, "z1_um": 1, "permittivity": 3.9, "resistivity_ohm_cm": 0}],
            "must be positive",
        ),
        (
            [{"z0_um": 0, "z1_um": 1, "permittivity": 3.9, "resistivity_ohm_cm": -5}],
            "must be positive",
        ),
        (
            [{"z0_um": 0, "z1_um": 1, "permittivity": 3.9, "ground_plane": 1}],
            "true or false",
        ),
        (
            [
                {"z0_um": -1, "z1_um": 0, "permittivity": 11.9},
                {"z0_um": 0, "z1_um": 1, "permittivity": 3.9, "ground_plane": True},
            ],
            "bottom-most dielectric layer",
        ),
        (
            [
                {"z0_um": -1, "z1_um": 0, "permittivity": 11.9},
                {"z0_um": 0.5, "z1_um": 1, "permittivity": 3.9},
            ],
            "leave a gap",
        ),
        (
            [
                {"z0_um": -1, "z1_um": 0.5, "permittivity": 11.9},
                {"z0_um": 0, "z1_um": 1, "permittivity": 3.9},
            ],
            "overlap",
        ),
        (
            [{"z0_um": 0, "z1_um": 1, "permittivity": 3.9, "layer": "3/0"}],
            "unknown field 'stackup\\[0\\]\\.layer'",
        ),
        (
            [{"z0_um": 0, "z1_um": 1, "permittivity": 3.9, "conductor": "x"}],
            "unknown field 'stackup\\[0\\]\\.permittivity'",
        ),
        (
            [
                {
                    "z0_um": 0,
                    "z1_um": 1,
                    "permittivity": 3.9,
                    "conductivity_s_per_m": 2.0,
                }
            ],
            "unknown field 'stackup\\[0\\]\\.conductivity_s_per_m'",
        ),
        (
            [
                {
                    "conductor": "top",
                    "layer": "1/0",
                    "z0_um": 0,
                    "z1_um": 0,
                    "resistivity_ohm_cm": 5,
                }
            ],
            "unknown field 'stackup\\[0\\]\\.resistivity_ohm_cm'",
        ),
    ],
)
def test_invalid_or_ambiguous_layer_definitions_are_rejected(tmp_path, layers, message):
    with pytest.raises(MomError, match=message):
        _resolve(tmp_path, layers)


@pytest.mark.parametrize(
    ("name", "z0", "z1"),
    [("top", 0, 0), ("top", -1, 2), ("top", 2, -1), ("top", "2", "-1"), (7, -1, 2)],
)
def test_a_conductor_at_or_below_the_ground_plane_is_rejected(tmp_path, name, z0, z1):
    with pytest.raises(MomError, match=rf"conductor\(s\) \['{name}'\] lie at or below"):
        _resolve(
            tmp_path,
            [{"z0_um": 0, "z1_um": 3, "permittivity": 11.9, "ground_plane": True}],
            conductors=[{**CONDUCTOR, "conductor": name, "z0_um": z0, "z1_um": z1}],
        )


def test_a_ground_plane_below_every_conductor_is_accepted(tmp_path):
    layers = _resolve(
        tmp_path,
        [{"z0_um": -1.0, "z1_um": 0.0, "permittivity": 11.9, "ground_plane": True}],
        conductors=[{**CONDUCTOR, "conductor": 7, "z0_um": "2", "z1_um": "1"}],
    )[3]

    assert layers[0]["ground_plane"] is True
    assert layers[0]["z0_um"] == -1.0


@pytest.mark.parametrize("height", ["bad", "nan", None, 10**400])
def test_ground_plane_check_reports_an_invalid_conductor_height(tmp_path, height):
    with pytest.raises(MomError, match="conductor 'top' needs a finite z1_um"):
        _resolve(tmp_path, WAFER, conductors=[{**CONDUCTOR, "z1_um": height}])
