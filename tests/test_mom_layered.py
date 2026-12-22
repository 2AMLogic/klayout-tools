"""Layered dielectric stacks in the ``klt mom`` spec (issue #10058, phase 1).

The native layered Green's function is validated in ``native/mom``; these
tests cover the Python side of phase 1 at the native boundary and in the
report: the layers reach the native request as ``dielectric_stack`` (sorted,
validated, resistivity converted), the legacy conductor-only request is
byte-for-byte what it was, the native solver validates the stack itself, and
the report says plainly that the capacitance still comes from the
homogeneous solve. The spec validation is ``tests/test_mom_layered_spec.py``.
"""

import json

import klayout.db as kdb
import pytest

import klayout_tools.mom as mom
from klayout_tools.cli import main
from klayout_tools.mom import MomError, run_mom

pytest.importorskip(
    "klt_mom_native",
    reason=(
        "klt_mom_native is not built -- run `maturin develop --release` in "
        "native/mom/ (see docs/cli/mom.md#building-the-native-extension)"
    ),
)

#: An IHP-like wafer under a 2 um oxide: 750 um, 50 ohm cm bulk; 3.75 um,
#: 20 ohm cm epi; lossless oxide. Given out of order on purpose.
WAFER = [
    {"z0_um": 0.0, "z1_um": 2.0, "permittivity": 3.9},
    {
        "z0_um": -3.75,
        "z1_um": 0.0,
        "permittivity": 11.9,
        "resistivity_ohm_cm": 20.0,
    },
    {
        "z0_um": -753.75,
        "z1_um": -3.75,
        "permittivity": 11.9,
        "resistivity_ohm_cm": 50.0,
        "ground_plane": True,
    },
]

#: What the native request must carry, bottom to top (``100 / rho``).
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

CONDUCTORS = [
    {"layer": "1/0", "conductor": "top", "z0_um": 2.0, "z1_um": 2.0},
    {"layer": "2/0", "conductor": "bottom", "z0_um": 0.0, "z1_um": 0.0},
]

LEGACY_KEYS = {
    "schema_version",
    "file",
    "spec",
    "background_permittivity",
    "panel_size_um",
    "conductors",
    "capacitance_matrix_ff",
    "panel_count",
    "warnings",
}


def _um(v: float) -> int:
    return int(round(v / 0.001))


def _write_plates(path) -> None:
    """Two coincident 2x2 um plates, layer 1/0 = "top", layer 2/0 = "bottom"."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box.new(_um(0), _um(0), _um(2), _um(2)))
    top.shapes(layout.layer(2, 0)).insert(kdb.Box.new(_um(0), _um(0), _um(2), _um(2)))
    layout.write(str(path))


def _write_spec(path, layers, conductors=None) -> None:
    path.write_text(
        json.dumps(
            {
                "background_permittivity": 3.9,
                "panel_size_um": 0.5,
                "stackup": [
                    *layers,
                    *(CONDUCTORS if conductors is None else conductors),
                ],
            }
        )
    )


class _RecordingNative:
    """The real extension, remembering every request it was handed."""

    def __init__(self, inner):
        self._inner = inner
        self.requests = []

    def solve_mom_json(self, request_json):
        self.requests.append(json.loads(request_json))
        return self._inner.solve_mom_json(request_json)


@pytest.fixture
def recorded(monkeypatch):
    recorder = _RecordingNative(mom._load_native())
    monkeypatch.setattr(mom, "_load_native", lambda: recorder)
    return recorder


@pytest.fixture
def plates(tmp_path):
    gds = tmp_path / "plates.gds"
    _write_plates(gds)
    return gds


def test_layered_stack_reaches_the_native_request_and_is_echoed(
    plates, tmp_path, recorded
):
    spec = tmp_path / "wafer.mom.json"
    _write_spec(spec, WAFER)

    report = run_mom(str(plates), str(spec))

    (request,) = recorded.requests
    # Sorted bottom to top, resistivity converted, lossless default, the
    # ground plane on the bottom layer -- and nothing else in the request
    # changed: the conductor mapping and the homogeneous permittivity are
    # exactly what a conductor-only spec sends.
    assert request["dielectric_stack"] == {"layers": WAFER_LAYERS}
    assert request["background_permittivity"] == 3.9
    assert [c["name"] for c in request["conductors"]] == ["top", "bottom"]
    assert request["conductors"][0]["conductivity_s_per_m"] is None
    assert report["dielectric_stack"] == request["dielectric_stack"]
    # The homogeneous fields are all still there ...
    assert LEGACY_KEYS <= set(report)
    # ... and the report says the stack did not drive them.
    stack_warnings = [w for w in report["warnings"] if "dielectric_stack" in w]
    assert len(stack_warnings) == 1
    assert "homogeneous" in stack_warnings[0] and "#10059" in stack_warnings[0]


def test_a_layered_spec_gives_the_same_capacitance_as_the_legacy_spec(
    plates, tmp_path, recorded
):
    # Phase 1 solves the homogeneous model either way, so the layered spec's
    # numbers are exactly the legacy spec's numbers.
    layered = tmp_path / "layered.json"
    _write_spec(layered, WAFER)
    legacy = tmp_path / "legacy.json"
    _write_spec(legacy, [])

    layered_report = run_mom(str(plates), str(layered))
    legacy_report = run_mom(str(plates), str(legacy))

    assert (
        layered_report["capacitance_matrix_ff"]
        == legacy_report["capacitance_matrix_ff"]
    )
    assert layered_report["panel_count"] == legacy_report["panel_count"]
    assert legacy_report["warnings"] == []
    assert "dielectric_stack" not in legacy_report
    assert set(legacy_report) == LEGACY_KEYS
    legacy_request = recorded.requests[-1]
    assert "dielectric_stack" not in legacy_request
    # The conductor-only request is byte-for-byte what it was.
    assert set(legacy_request) == {
        "background_permittivity",
        "panel_size_um",
        "compute_inductance",
        "filament_size_um",
        "frequencies_hz",
        "segment_size_um",
        "ports",
        "conductors",
    }


def test_dielectric_entries_accept_comments_and_optional_ground_plane(
    plates, tmp_path, recorded
):
    spec = tmp_path / "ox.mom.json"
    _write_spec(
        spec,
        [
            {"z0_um": 0, "z1_um": 1.5, "permittivity": 3.9, "_comment": "field oxide"},
            {
                "z0_um": 1.5,
                "z1_um": 2.0,
                "permittivity": 7.5,
                "conductivity_S_per_m": 1e-6,
            },
        ],
    )

    report = run_mom(str(plates), str(spec))

    assert recorded.requests[-1]["dielectric_stack"] == {
        "layers": [
            {
                "z0_um": 0.0,
                "z1_um": 1.5,
                "permittivity": 3.9,
                "conductivity_s_per_m": 0.0,
                "ground_plane": False,
            },
            {
                "z0_um": 1.5,
                "z1_um": 2.0,
                "permittivity": 7.5,
                "conductivity_s_per_m": 1e-6,
                "ground_plane": False,
            },
        ]
    }
    assert report["dielectric_stack"]["layers"][0]["permittivity"] == 3.9


def test_run_mom_surfaces_layer_errors_before_reading_the_layout(plates, tmp_path):
    # The validation lives in resolve_mom_spec (tests/test_mom_layered_spec.py
    # covers every case); through run_mom it is the usual clean MomError,
    # raised before the layout is opened.
    spec = tmp_path / "overlap.json"
    _write_spec(
        spec,
        [
            {"z0_um": -1.0, "z1_um": 0.5, "permittivity": 11.9},
            {"z0_um": 0.0, "z1_um": 2.0, "permittivity": 3.9},
        ],
    )

    with pytest.raises(MomError, match="overlap"):
        run_mom(str(plates), str(spec))


def test_the_native_boundary_validates_the_stack_itself():
    # The Python layer is not the only gate: a native caller handing
    # ``solve_mom_json`` an impossible stack gets a ValueError (surfaced as
    # MomError), not a silently-reinterpreted one.
    native = mom._load_native()
    conductor = {
        "name": "top",
        "boxes": [
            {"x0_um": 0, "y0_um": 0, "x1_um": 1, "y1_um": 1, "z0_um": 1, "z1_um": 1}
        ],
    }
    base = {"background_permittivity": 1.0, "conductors": [conductor]}

    def solve(layers, **overrides):
        return native.solve_mom_json(
            json.dumps({**base, **overrides, "dielectric_stack": {"layers": layers}})
        )

    with pytest.raises(ValueError, match="ground_plane belongs on the bottom layer"):
        solve(
            [
                {"z0_um": 0, "z1_um": 1, "permittivity": 3.9},
                {"z0_um": 1, "z1_um": 2, "permittivity": 1.0, "ground_plane": True},
            ]
        )
    with pytest.raises(ValueError, match="must sit directly on"):
        solve(
            [
                {"z0_um": 0, "z1_um": 1, "permittivity": 3.9},
                {"z0_um": 1.5, "z1_um": 2, "permittivity": 1.0},
            ]
        )
    with pytest.raises(ValueError, match="at least one layer"):
        solve([])
    for z0, z1 in [(1, 1), (2, 1)]:
        with pytest.raises(ValueError, match=r"layers\[0\] must have z1_um > z0_um"):
            solve([{"z0_um": z0, "z1_um": z1, "permittivity": 3.9}])
    with pytest.raises(ValueError, match="finite and positive"):
        solve([{"z0_um": 0, "z1_um": 1, "permittivity": -3.9}])
    with pytest.raises(ValueError, match="unknown field.*conductivity_S_per_m"):
        solve(
            [{"z0_um": 0, "z1_um": 1, "permittivity": 3.9, "conductivity_S_per_m": 1}]
        )
    with pytest.raises(
        ValueError, match="background_permittivity must be finite and positive"
    ):
        solve(
            [{"z0_um": 0, "z1_um": 1, "permittivity": 3.9}], background_permittivity=0
        )
    # A valid stack passes the boundary (and warns that it is not solved).
    response = json.loads(solve([{"z0_um": 0, "z1_um": 1, "permittivity": 3.9}]))
    assert any("dielectric_stack" in w for w in response["warnings"])
    assert "dielectric_stack" not in response
    # Without a stack the request solves exactly as before, without the warning.
    legacy = json.loads(native.solve_mom_json(json.dumps(base)))
    assert legacy["warnings"] == []


@pytest.mark.parametrize(
    ("shape", "z0", "z1"),
    [("box", -1, -1), ("box", 2, -1), ("box", 0, 2), ("polygon", 2, -1)],
)
def test_native_rejects_conductor_geometry_at_or_below_ground(shape, z0, z1):
    box = {"x0_um": 0, "y0_um": 0, "x1_um": 1, "y1_um": 1, "z0_um": 1, "z1_um": 2}
    conductor = {"name": "pad", "boxes": [box]}
    if shape == "box":
        box.update(z0_um=z0, z1_um=z1)
    else:
        conductor["polygons"] = [
            {"points_um": [[0, 0], [1, 0], [0, 1]], "z0_um": z0, "z1_um": z1}
        ]
    request = {
        "background_permittivity": 1,
        "conductors": [conductor],
        "dielectric_stack": {
            "layers": [
                {"z0_um": 0, "z1_um": 1, "permittivity": 3.9, "ground_plane": True}
            ]
        },
    }
    with pytest.raises(ValueError, match="pad.*at or below the ground plane"):
        mom._load_native().solve_mom_json(json.dumps(request))


def test_cli_json_and_text_output_carry_the_stack_and_the_warning(
    plates, tmp_path, capsys
):
    spec = tmp_path / "ox.mom.json"
    _write_spec(spec, WAFER)

    assert main(["mom", str(plates), str(spec), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["dielectric_stack"] == {"layers": WAFER_LAYERS}
    assert any("#10059" in w for w in data["warnings"])

    assert main(["mom", str(plates), str(spec)]) == 0
    text = capsys.readouterr().out
    assert "dielectric_stack is not used by this solve" in text
