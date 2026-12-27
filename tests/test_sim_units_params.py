"""Tests for per-unit parameters in `klt sim` (`corners.units[].params`, issue #10667).

The crossed `corners.params` axis is covered by `tests/test_sim_params.py`; a
unit's own map reuses its name and value rules, `corner_id` suffix, report
echo, engine refusal and runner checks.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_batch, sim_xyce_refusals

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _expand(corners: dict) -> list[sim.CornerPoint]:
    return sim.expand_corners(corners, [])


def _engine_request(tmp_path: Path, units: list[dict], backend: str = "local") -> str:
    (tmp_path / "body.spice").write_text(
        ".param rload=500\nV1 in 0 1\nR1 in 0 {rload}\n"
    )
    request = {
        "netlist": "body.spice",
        "backend": backend,
        "analysis": {"kind": "op", "args": ""},
        "measurements": [{"name": "i1", "expr": "i(v1)", "unit": "A"}],
        "corners": {"units": units},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


_UNITS = [
    {"process": "tt", "temperature_c": 27, "params": {"x0": 0.0123}},
    {"process": "ss", "temperature_c": 125, "params": {"x0": 0.0087}},
]


def test_unit_params_expand_to_exactly_the_listed_points():
    points = _expand({"units": _UNITS})
    assert [(p.corner_id, p.params) for p in points] == [
        ("tt/novdd/27C/params:x0=0.0123", {"x0": 0.0123}),
        ("ss/novdd/125C/params:x0=0.0087", {"x0": 0.0087}),
    ]


def test_unit_params_match_the_crossed_form_and_round_trip_the_wire():
    (unit,) = _expand({"units": [{"params": {"RLoad": 2000.0, "code": 1}}]})
    (crossed,) = _expand({"params": {"rload": [2000], "code": [1]}})
    assert (unit.corner_id, unit.params) == (crossed.corner_id, crossed.params)
    wire = json.loads(json.dumps(sim._corner_points_to_wire([unit])))
    assert sim._corner_points_from_wire(wire)[0].corner_id == unit.corner_id


@pytest.mark.parametrize("extra", [{}, {"params": {}}])
def test_a_unit_without_params_keeps_its_legacy_id_and_wire_shape(extra):
    (point,) = _expand({"units": [{"process": "tt", **extra}]})
    assert point.corner_id == "tt/novdd/27C"
    assert point.params == {}
    assert "params" not in sim._corner_points_to_wire([point])[0]


@pytest.mark.parametrize(
    ("unit", "message"),
    [
        ({"params": None}, "must be an object"),
        ({"params": []}, "must be an object"),
        ({"params": {"1bad": 1}}, "must match"),
        ({"params": {"mc_x": 1}}, "reserved"),
        ({"params": {"R": 1, "r": 2}}, "more than once"),
        ({"params": {"r": [1, 2]}}, "finite number"),
        ({"params": {"r": True}}, "finite number"),
        ({"params": {"r": float("nan")}}, "finite number"),
        ({"params": {"Vdd": 1}, "supply_v": {"vdd": 1.8}}, "also a supply_v key"),
    ],
)
def test_a_malformed_unit_map_names_the_offending_unit(unit, message):
    with pytest.raises(sim.SimError, match=rf"corners\.units\[1\]\.params.*{message}"):
        _expand({"units": [{"temperature_c": 85}, unit]})


def test_a_supply_name_of_another_unit_is_not_a_collision():
    units = [{"supply_v": {"v1": 1.0}}, {"params": {"v1": 2}}]
    assert [p.params for p in _expand({"units": units})] == [{}, {"v1": 2}]


def test_units_at_one_pvt_point_are_told_apart_by_their_params():
    close = [{"params": {"r": 1.0}}, {"params": {"r": 1.0000000000000002}}]
    assert len({p.corner_id for p in _expand({"units": close})}) == 2
    same = [{"params": {"R": 1.0}}, {"params": {"r": 1}}]
    with pytest.raises(sim.SimError, match=r"units\[1\] duplicates corners\.units\[0"):
        _expand({"units": same})


@pytest.mark.parametrize(
    "extra", [{"params": {"r": [1]}}, {"temperature_param": "temp_c"}]
)
def test_top_level_parameter_fields_beside_units_are_refused(extra):
    (name,) = extra
    with pytest.raises(sim.SimError, match=rf"corners\.{name}.*each.*unit's `params`"):
        _expand({"units": [{}], **extra})


def test_an_empty_top_level_params_map_beside_units_is_still_accepted():
    assert len(_expand({"units": [{}], "params": {}, "temperature_param": None})) == 1


def test_xyce_refuses_unit_params():
    with pytest.raises(sim.SimError, match=r"corners\.units\[\]\.params"):
        sim_xyce_refusals._refuse_params_axis({"units": _UNITS})
    sim_xyce_refusals._refuse_params_axis({"units": [{"params": {}}, {}]})


def test_unit_params_require_the_corners_params_runner_feature():
    def features(units):
        return sim_batch._request_features({"corners": {"units": units}})

    assert sorted(features(_UNITS)) == ["corners.params", "corners.units"]
    assert features([{"params": {}}, {}]) == ["corners.units"]


@pytest.mark.parametrize("backend", ["remote", "batch"])
@pytest.mark.parametrize("echo", [None, {"rload": 1000}])
def test_run_sim_refuses_a_worker_that_misreports_unit_params(
    tmp_path, monkeypatch, backend, echo
):
    def stale_worker(**kwargs):
        corners = [
            {"corner_id": p.corner_id, "params": dict(p.params), "status": "pass"}
            for p in kwargs["corner_points"]
        ]
        corners[1]["params"] = echo
        return corners, "ngspice-46", None

    monkeypatch.setitem(sim._BACKENDS, backend, stale_worker)
    monkeypatch.setattr(sim, "_preflight_staged_model_inputs", lambda *a, **k: None)
    units = [{"params": {"rload": 1000}}, {"params": {"rload": 2000}}]
    with pytest.raises(sim.SimError) as raised:
        sim.run_sim(_engine_request(tmp_path, units, backend))
    assert raised.value.code == sim.PARAMS_UNSUPPORTED_WORKER_CODE


@_SKIP_NO_NGSPICE
def test_real_ngspice_runs_each_unit_with_its_own_value(tmp_path):
    """The third unit sets nothing, so it runs the body's own default."""
    units = [
        {"temperature_c": 27, "params": {"rload": 1000}},
        {"temperature_c": 125, "params": {"rload": 2000}},
        {"temperature_c": 27},
    ]
    report = sim.run_sim(_engine_request(tmp_path, units))
    currents = [c["measurements"][0]["value"] for c in report["corners"]]
    assert currents == pytest.approx([-1e-3, -0.5e-3, -2e-3])
    assert [c.get("params") for c in report["corners"]] == [
        {"rload": 1000},
        {"rload": 2000},
        None,
    ]
    assert "params" not in report["corners"][2]
