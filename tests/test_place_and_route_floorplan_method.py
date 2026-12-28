"""`request.floorplan.method` type handling (issue #8433).

A non-string method -- notably an unhashable JSON array/object -- must be
rejected with the same structured `PlaceAndRouteError` as an unsupported
string, never a `TypeError` traceback from the dict membership test.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.place_and_route_request import (
    PlaceAndRouteError,
    _validate_floorplan,
)

_EXPECTED = "request.floorplan.method must be one of: def, explicit, utilization"

# Every invalid shape: unhashable (the #8433 crash), other non-strings, and
# the pre-existing unsupported-string cases (matching is case-sensitive).
_INVALID = [
    ["utilization"],
    [],
    {"a": 1},
    {},
    None,
    0,
    1.5,
    True,
    "Utilization",
    "floorplan",
    "",
]

_VALID = {
    "utilization": {
        "method": "utilization",
        "utilization_pct": 38,
        "core_margin_um": 2.0,
        "site": "unithd",
    },
    "explicit": {
        "method": "explicit",
        "die_area_um": [0, 0, 100, 100],
        "core_area_um": [5, 5, 95, 95],
        "site": "unithd",
    },
    "def": {"method": "def", "def_path": "existing.def"},
}


@pytest.mark.parametrize("method", _INVALID, ids=repr)
def test_invalid_method_is_structured_error(method):
    with pytest.raises(PlaceAndRouteError) as exc:
        _validate_floorplan({"method": method, "utilization_pct": 38})
    assert str(exc.value) == _EXPECTED


def test_absent_method_is_structured_error():
    with pytest.raises(PlaceAndRouteError) as exc:
        _validate_floorplan({"utilization_pct": 38})
    assert str(exc.value) == _EXPECTED


@pytest.mark.parametrize("method", sorted(_VALID))
def test_valid_method_is_kept(method):
    floorplan = _VALID[method]
    assert _validate_floorplan(floorplan) == floorplan


@pytest.mark.parametrize("method", _INVALID, ids=repr)
def test_cli_invalid_method_emits_json_error_envelope(tmp_path, capsys, method):
    """The real `klt place-and-route --format json` path: exit 1 with the
    shared error envelope, no traceback (floorplan validation runs before any
    PDK resolution or OpenROAD invocation)."""
    (tmp_path / "gcd_synth.v").write_text("// netlist\n", encoding="utf-8")
    request = {
        "engine": "openroad",
        "netlist": "gcd_synth.v",
        "hdl_toplevel": "gcd",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": method,
            "utilization_pct": 38,
            "aspect_ratio": 1.0,
            "core_margin_um": 2.0,
            "site": "unithd",
        },
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "constraints": {"clock_port": "clk", "clock_period_ns": 1.1},
        "seed": 1,
        "target_stage": "route",
    }
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")

    assert main(["place-and-route", str(request_path), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "schema_version": 1,
        "error": {"command": "place-and-route", "message": _EXPECTED},
    }
