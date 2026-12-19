"""`request.macros[].orientation` type handling (issue #8430).

A non-string orientation -- notably an unhashable JSON array/object -- must be
rejected with the same structured `PlaceAndRouteError` as an unsupported
string, never a `TypeError` traceback from the frozenset membership test.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.place_and_route_request import PlaceAndRouteError

_EXPECTED = (
    "request.macros[0].orientation must be one of: "
    "MX, MXR90, MY, MYR90, R0, R180, R270, R90"
)

# Every invalid shape: unhashable (the #8430 crash), other non-strings, and
# the pre-existing unsupported-string case.
_INVALID = [["R0"], [], {"a": 1}, {}, None, 0, True, 1.5, "R45", "r0", ""]
_VALID = ["R0", "R90", "R180", "R270", "MX", "MY", "MXR90", "MYR90"]


def _lef(path: Path) -> None:
    path.write_text(
        "VERSION 5.7 ;\nMACRO blk\n  CLASS BLOCK ;\n  SIZE 5.0 BY 3.0 ;\n"
        "  PIN VOUT\n    DIRECTION OUTPUT ;\n    USE ANALOG ;\n  END VOUT\n"
        "END blk\nEND LIBRARY\n",
        encoding="utf-8",
    )


def _validate(tmp_path: Path, **extra) -> list[dict]:
    _lef(tmp_path / "m.lef")
    entry = {"instance": "u1", "lef": "m.lef", "x_um": 1, "y_um": 1, **extra}
    return place_and_route._validate_macros([entry], str(tmp_path))


@pytest.mark.parametrize("orientation", _INVALID, ids=repr)
def test_invalid_orientation_is_structured_error(tmp_path, orientation):
    with pytest.raises(PlaceAndRouteError) as exc:
        _validate(tmp_path, orientation=orientation)
    assert str(exc.value) == _EXPECTED


@pytest.mark.parametrize("orientation", _VALID)
def test_valid_orientation_is_kept(tmp_path, orientation):
    assert _validate(tmp_path, orientation=orientation)[0]["orientation"] == (
        orientation
    )


def test_absent_orientation_defaults_to_r0(tmp_path):
    assert _validate(tmp_path)[0]["orientation"] == "R0"


@pytest.mark.parametrize("orientation", _INVALID, ids=repr)
def test_cli_invalid_orientation_emits_json_error_envelope(
    tmp_path, capsys, orientation
):
    """The real `klt place-and-route --format json` path: exit 1 with the
    shared error envelope, no traceback (macro validation runs before any
    PDK resolution or OpenROAD invocation)."""
    _lef(tmp_path / "m.lef")
    (tmp_path / "gcd_synth.v").write_text("// netlist\n", encoding="utf-8")
    request = {
        "engine": "openroad",
        "netlist": "gcd_synth.v",
        "hdl_toplevel": "gcd",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "utilization",
            "utilization_pct": 38,
            "aspect_ratio": 1.0,
            "core_margin_um": 2.0,
            "site": "unithd",
        },
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "constraints": {"clock_port": "clk", "clock_period_ns": 1.1},
        "seed": 1,
        "target_stage": "route",
        "macros": [
            {
                "instance": "u1",
                "lef": "m.lef",
                "x_um": 1,
                "y_um": 1,
                "orientation": orientation,
            }
        ],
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
