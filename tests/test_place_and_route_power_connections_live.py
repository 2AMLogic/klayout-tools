"""Live check (issue #10923): a hard macro whose supply pins carry names no
library rule matches.

Through ``global_connect`` and ``pdngen`` the ``sky130hd`` pin table binds
only the platform's own names, so a macro with ``VDDMAC``/``VSSMAC`` supply
pins keeps both without a net -- OpenROAD logs ``[WARNING PDN-0189] Supply
pin u0/VDDMAC is not connected to any net.`` -- while the run reports the
preset as applied. The floorplan stage's probe counts exactly those pins;
``request.power.global_connections`` wires them, with regex metacharacters
reaching the engine unchanged inside Tcl braces; and
``require_connected_supplies`` fails the stage naming them. A rule that ties
a pin to the opposite rail leaves no pin open, so the probe compares each
pin's signal type with the net the engine gave it.

Gated by ``_LIVE_ONLY`` (``post-route-sta-live`` CI lane,
``-m live_openroad``) and measured on OpenROAD 26Q3-1510-g6cb3f2b704 with
sky130A. The stubbed-engine tiers are
``tests/test_place_and_route_power_connections.py`` and
``tests/test_place_and_route_power_supplies.py``.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_MACRO_LEF = """\
VERSION 5.7 ;
MACRO sram_block
  CLASS BLOCK ;
  ORIGIN 0.000 0.000 ;
  FOREIGN sram_block 0 0 ;
  SIZE 30.000 BY 30.000 ;
  SYMMETRY X Y R90 ;
  PIN VDDMAC
    DIRECTION INOUT ;
    USE POWER ;
    PORT
      LAYER met1 ;
        RECT 1.0 1.0 3.0 29.0 ;
    END
  END VDDMAC
  PIN VSSMAC
    DIRECTION INOUT ;
    USE GROUND ;
    PORT
      LAYER met1 ;
        RECT 27.0 1.0 29.0 29.0 ;
    END
  END VSSMAC
  PIN A
    DIRECTION INPUT ;
    USE SIGNAL ;
    PORT
      LAYER li1 ;
        RECT 14.5 0.0 15.5 0.5 ;
    END
  END A
  OBS
    LAYER met1 ;
      RECT 5.0 2.0 25.0 28.0 ;
  END
END sram_block
END LIBRARY
"""

_NETLIST = """\
module top (input wire a, output wire y);
  sram_block u0 (.A(a));
  sky130_fd_sc_hd__inv_1 i0 (.A(a), .Y(y));
endmodule
"""

_PINS = ["u0/VDDMAC", "u0/VSSMAC"]


def _request(directory, **power) -> str:
    """One macro and one inverter on the sky130hd preset, floorplan only."""
    (directory / "blk.lef").write_text(_MACRO_LEF, encoding="utf-8")
    (directory / "top.v").write_text(_NETLIST, encoding="utf-8")
    request = {
        "engine": "openroad",
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, 1200, 1410],
            "core_area_um": [10, 10, 1190, 1400],
            "site": "unithd",
        },
        "macros": [
            {
                "instance": "u0",
                "lef": "blk.lef",
                "x_um": 100,
                "y_um": 100,
                "orientation": "R0",
            }
        ],
        "power": {"preset": "sky130hd", **power},
        "seed": 1,
        "target_stage": "floorplan",
    }
    (directory / "request.json").write_text(json.dumps(request), encoding="utf-8")
    return str(directory / "request.json")


@_LIVE_ONLY
def test_live_unmatched_macro_supply_pins_are_counted_not_failed(tmp_path, monkeypatch):
    """Without a rule the two macro supply pins stay without a net: the
    response says so, the run still succeeds, and the opt-in gate -- which
    re-runs the same floorplan -- fails it naming both pins."""
    monkeypatch.setenv("PDK", "sky130A")
    (tmp_path / "open").mkdir()
    (tmp_path / "gated").mkdir()

    report = run_place_and_route(_request(tmp_path / "open"), pdk_variant="sky130A")

    assert report["status"] == "ok"
    assert report["stage_reached"] == "floorplan"
    block = report["power"]["unconnected_supplies"]
    assert block["count"] == 2
    assert sorted(block["sample"]) == _PINS
    assert block["reason"] is None
    assert report["stages"][0]["unconnected_supplies"] == block
    assert report["power"]["preset"] == "sky130hd"
    assert report["power"]["global_connections"] == []
    (warning,) = [w for w in report["warnings"] if "unconnected supply pins" in w]
    assert "2 instance supply pins" in warning
    assert all(pin in warning for pin in _PINS)

    with pytest.raises(PlaceAndRouteError) as exc:
        run_place_and_route(
            _request(tmp_path / "gated", require_connected_supplies=True),
            pdk_variant="sky130A",
        )

    message = str(exc.value)
    assert message.startswith("request.power.require_connected_supplies")
    assert all(pin in message for pin in _PINS)


@_LIVE_ONLY
def test_live_rule_with_regex_metacharacters_wires_the_macro_pins(
    tmp_path, monkeypatch
):
    """A rule limited to the macro, whose patterns carry a backslash and a
    bracket expression, reaches OpenROAD's regex engine unchanged: every
    supply pin then has a net and nothing warns. The inverter's own pins are
    the table's and count either way."""
    monkeypatch.setenv("PDK", "sky130A")
    rules = [
        {"net_role": "power", "pin_pattern": "^VDD\\w*MAC$", "inst_pattern": "^u0$"},
        {"net_role": "ground", "pin_pattern": "^VSS[M]AC$"},
    ]

    report = run_place_and_route(
        _request(tmp_path, global_connections=rules, require_connected_supplies=True),
        pdk_variant="sky130A",
    )

    assert report["status"] == "ok"
    assert report["power"]["global_connections"] == [
        rules[0],
        {"net_role": "ground", "pin_pattern": "^VSS[M]AC$", "inst_pattern": ".*"},
    ]
    assert report["power"]["unconnected_supplies"] == {
        "count": 0,
        "sample": [],
        "reason": None,
    }
    assert report["power"]["crossed_supplies"] == {
        "count": 0,
        "sample": [],
        "reason": None,
    }
    assert not any("supply pins (issue #10923)" in w for w in report["warnings"])


@_LIVE_ONLY
def test_live_rules_on_the_opposite_rail_are_reported_and_gated(tmp_path, monkeypatch):
    """Rules that swap the macro's two roles leave no pin without a net: only
    comparing each pin's signal type with its net finds them."""
    monkeypatch.setenv("PDK", "sky130A")
    (tmp_path / "open").mkdir()
    (tmp_path / "gated").mkdir()
    rules = [
        {"net_role": "ground", "pin_pattern": "^VDDMAC$"},
        {"net_role": "power", "pin_pattern": "^VSSMAC$"},
    ]

    report = run_place_and_route(
        _request(tmp_path / "open", global_connections=rules), pdk_variant="sky130A"
    )

    assert report["status"] == "ok"
    assert report["power"]["unconnected_supplies"]["count"] == 0
    block = report["power"]["crossed_supplies"]
    assert block["count"] == 2
    assert sorted(block["sample"]) == _PINS
    assert block["reason"] is None

    with pytest.raises(PlaceAndRouteError) as exc:
        run_place_and_route(
            _request(
                tmp_path / "gated",
                global_connections=rules,
                require_connected_supplies=True,
            ),
            pdk_variant="sky130A",
        )

    message = str(exc.value)
    assert "2 instance supply pins sit on the opposite rail" in message
    assert all(pin in message for pin in _PINS)
