"""``klt lvs`` power checks over abstract power-only cells (issue #10077).

The layout and its strips live in ``test_abstract_power_only_wiring.py``,
which pins each placement's supply binding; these cases check that the LVS
power report reads those bindings -- a second supply island, a supply wired
to the wrong rail, or no rail at all -- as findings.
"""

from __future__ import annotations

import json
from pathlib import Path

from klayout_tools.lvs import run_lvs
from lvs_power_domains_support import fake_pdk, write
from test_abstract_power_only_wiring import (
    _HALF_OPEN,
    _ISLAND,
    _MAIN,
    _OPEN,
    _PATTERNS,
    _RAIL,
    _STRIPS,
    _WRONG,
    _fill,
    _layout,
)

_LIBRARY = ".subckt mylib__fill_1 VGND VPWR\n.ends\n"
_LIBRARY += ".subckt mylib__tap_1 VGND VPWR\n.ends\n"
_LIBRARY += ".subckt mylib__inv_1 A VGND VPB VNB VPWR Y\n.ends\n"


def _lvs(tmp_path, strips=_STRIPS, **options):
    tmp_path = Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    gds = str(tmp_path / "block.gds")
    _layout(strips).write(gds)
    fake_pdk(tmp_path, _LIBRARY)
    # No reference instance connects a supply: the pins every master
    # declares and the reference never names are the power-pin universe.
    lines = []
    for x0, _vpwr, _vgnd, fills, invs in strips:
        master = "mylib__tap_1" if x0 == _ISLAND[0] else "mylib__fill_1"
        lines += [f"{master} c{x0}_{i} ();" for i in range(fills)]
        lines += [
            f"mylib__inv_1 u{x0}_{i} (.A(a{x0}_{i}), .Y(), .VPB(), .VNB());"
            for i in range(invs)
        ]
    request = {
        "layout": {
            "file": gds,
            "deck": "sky130",
            "top": "top",
            "abstract_cells": list(_PATTERNS),
        },
        "reference": {
            "netlist": write(
                tmp_path / "ref.v",
                "module top();\n  " + "\n  ".join(lines) + "\nendmodule\n",
            ),
            "top": "top",
            "form": "gate-level-verilog",
            "library": "mylib",
            "pdk": "myvariant",
            "pdk_root": str(tmp_path),
        },
    }
    if options:
        request["options"] = options
    return run_lvs(json.dumps(request))["power_connectivity"]


def test_lvs_reads_each_island_as_its_own_domain(tmp_path):
    """Two named islands without a declaration disagree; declared, both are
    clean -- the fillers the signal compare prunes were read first."""
    island = _ISLAND[:4] + (0,)  # taps alone: one entry claims them all
    power = _lvs(tmp_path, (_MAIN, island))
    assert power["status"] == "mismatch"
    assert {f["pin"] for f in power["findings"]} == {"VGND", "VPWR"}
    for finding in power["findings"]:
        assert finding["rule"] == "power.inconsistent_pin_net"
        assert finding["instance_count"] == 2 * _RAIL + 1
        pin = finding["pin"]
        assert {g["net"]: g["instance_count"] for g in finding["nets"]} == {
            pin: _RAIL + 1,
            f"{pin}_B": _RAIL,
        }

    declared = [
        {"pin": pin, "instances": "mylib__tap_1_*", "net": net}
        for pin, net in (("VPWR", "VPWR_B"), ("VGND", "VGND_B"))
    ]
    power = _lvs(
        tmp_path / "declared", (_MAIN, island), power_connectivity={"domains": declared}
    )
    assert power["status"] == "match", power["findings"]
    assert power["findings"] == []
    assert power["unmatched_domains"] == []


def test_lvs_reports_a_wrong_or_open_supply_on_a_power_only_cell(tmp_path):
    """A filler whose supply pin reaches the ground rail, or no rail, is a
    power finding exactly as a signal cell's would be."""
    power = _lvs(
        tmp_path,
        (_MAIN, _WRONG, _OPEN, _HALF_OPEN),
        power_connectivity={"expected_nets": {"VPWR": "VPWR", "VGND": "VGND"}},
    )
    assert power["status"] == "mismatch"
    by_pin = {f["pin"]: f for f in power["findings"]}
    assert by_pin["VPWR"]["rule"] == "power.unexpected_pin_net"
    wrong = {g["net"]: g for g in by_pin["VPWR"]["nets"]}
    assert wrong["VGND_C"]["instance_count"] == 2
    assert sorted(i["instance"] for i in wrong["VGND_C"]["instances"]) == [
        _fill(_RAIL),
        _fill(_RAIL + 1),
    ]
    assert wrong["VPWR_D"]["instance_count"] == 1
    (open_net,) = [net for net in wrong if net.startswith("$")]
    assert wrong[open_net]["instance_count"] == 1
    assert wrong[open_net]["instances"][0]["instance"] == _fill(_RAIL + 2)

    grounded = {g["net"]: g["instance_count"] for g in by_pin["VGND"]["nets"]}
    assert grounded.pop("VGND_C") == 2
    # The nets ``nets[]`` lists are the offending ones only.
    assert sorted(grounded.values()) == [1, 1]
    assert all(net.startswith("$") for net in grounded)
