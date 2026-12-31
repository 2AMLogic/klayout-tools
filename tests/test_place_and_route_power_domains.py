"""Secondary supply domains of ``klt place-and-route`` (issue #12386).

A ``request.power.global_connections[]`` rule may name its own ``net``, so a
macro or I/O cell's second supply pair (``IOVDD``/``IOVSS``) lands on its own
nets instead of the core pair. This module pins the request validation, the
emitted rule order, the probe's idea of the opposite rail and the response
against the stubbed engine; the real-engine counterpart, which reads the
terminal-to-net mapping out of OpenDB, is
``tests/test_place_and_route_power_domains_live.py``.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from klayout_tools import place_and_route
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    _power_delivery_lines,
    _validate_power,
    run_place_and_route,
)
from klayout_tools.place_and_route_power_echo import power_response_block
from klayout_tools.place_and_route_power_supplies import (
    parse_supply_report,
    supply_probe_lines,
)
from test_place_and_route import _BASE_STRAPS, _setup_success_env
from test_place_and_route_power_connections import (
    _LIBRARY_RULES,
    _floorplan,
    _probe_stdout,
    _validated,
)
from test_place_and_route_power_supplies import _FAKE_ODB

_IO_RULES = [
    {
        "net_role": "power",
        "net": "IOVDD",
        "pin_pattern": "^IOVDD$",
        "inst_pattern": "^u_io$",
    },
    {"net_role": "ground", "net": "IOVSS", "pin_pattern": "^IOVSS$"},
]
_PLAIN_RULE = {"net_role": "power", "pin_pattern": "^VDDMAC$"}


def test_a_rule_keeps_its_net_and_a_role_only_rule_gains_no_key():
    rules = _validated(global_connections=[*_IO_RULES, _PLAIN_RULE])

    assert rules["global_connections"] == [
        _IO_RULES[0],
        {**_IO_RULES[1], "inst_pattern": ".*"},
        {**_PLAIN_RULE, "inst_pattern": ".*"},
    ]


def test_named_net_rules_precede_the_library_table_and_type_their_nets():
    """The first matching rule binds a pin, so a rule naming a net goes ahead
    of the table; ``-power``/``-ground`` keeps the router off the net. The
    role-only rule stays behind the table, unflagged."""
    lines = _power_delivery_lines(
        _validated(global_connections=[_PLAIN_RULE, *_IO_RULES]),
        "sky130_fd_sc_hd",
        None,
    )
    connections = [line for line in lines if line.startswith("add_global_connection")]

    assert connections == [
        "add_global_connection -net {IOVDD} -inst_pattern {^u_io$} "
        "-pin_pattern {^IOVDD$} -power",
        "add_global_connection -net {IOVSS} -inst_pattern {.*} "
        "-pin_pattern {^IOVSS$} -ground",
        *_LIBRARY_RULES,
        "add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDDMAC$}",
    ]
    assert lines[lines.index("global_connect") - 1] == connections[-1]
    assert "set_voltage_domain -name {CORE} -power {VDD} -ground {VSS}" in lines


@pytest.mark.parametrize(
    "net, message",
    [
        ("", "must be a non-empty string when given"),
        (None, "must be a non-empty string when given"),
        (7, "must be a non-empty string when given"),
        (["IOVDD"], "must be a non-empty string when given"),
        ("IO VDD", "cannot be passed to Tcl safely"),
        ("IOVDD}", "cannot be passed to Tcl safely"),
        ("IOVDD; exit", "cannot be passed to Tcl safely"),
        ("[exit]", "cannot be passed to Tcl safely"),
        ("$IOVDD", "cannot be passed to Tcl safely"),
        ("IOVDD\\", "cannot be passed to Tcl safely"),
        ("IOVDD\n", "cannot be passed to Tcl safely"),
        ("1V8", "cannot be passed to Tcl safely"),
    ],
)
def test_an_unusable_net_name_is_a_field_specific_request_error(net, message):
    rule = {"net_role": "power", "pin_pattern": "^A$", "net": net}

    with pytest.raises(PlaceAndRouteError) as exc:
        _validated(global_connections=[_PLAIN_RULE, rule])

    assert f"request.power.global_connections[1].net {message}" in str(exc.value)


@pytest.mark.parametrize(
    "power, rules, index, declared",
    [
        ({}, [("ground", "VDD")], 0, "power"),
        ({}, [("power", "VSS")], 0, "ground"),
        ({}, [("power", "IOVDD"), ("ground", "IOVDD")], 1, "power"),
        ({"power_net": "VCORE"}, [("ground", "VCORE")], 0, "power"),
        ({"ground_net": "VSUB"}, [("power", "VSUB")], 0, "ground"),
    ],
)
def test_one_net_cannot_take_both_supply_roles(power, rules, index, declared):
    connections = [
        {"net_role": role, "net": net, "pin_pattern": f"^P{i}$"}
        for i, (role, net) in enumerate(rules)
    ]

    with pytest.raises(PlaceAndRouteError) as exc:
        _validated(global_connections=connections, **power)

    message = str(exc.value)
    assert f"request.power.global_connections[{index}].net" in message
    assert f"already the {declared} net" in message


def test_rules_may_repeat_a_net_in_its_own_role():
    connections = [
        {"net_role": "power", "net": "IOVDD", "pin_pattern": "^IOVDD$"},
        {"net_role": "power", "net": "IOVDD", "pin_pattern": "^VDDIO$"},
        {"net_role": "ground", "net": "VSS", "pin_pattern": "^IOVSS$"},
    ]

    assert len(_validated(global_connections=connections)["global_connections"]) == 3


def test_a_role_conflict_stops_the_run_before_the_engine(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={
            "preset": "sky130hd",
            "global_connections": [
                {"net_role": "ground", "net": "VDD", "pin_pattern": "^IOVSS$"}
            ],
        },
    )
    monkeypatch.setattr(
        place_and_route,
        "run_stage",
        lambda *args, **kwargs: pytest.fail("OpenROAD ran"),
    )

    with pytest.raises(PlaceAndRouteError, match=r"global_connections\[0\]\.net"):
        run_place_and_route(request_path)


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="requires a Tcl interpreter")
@pytest.mark.parametrize(
    "pins, unconnected, crossed",
    [
        (
            {"VDDIO": ("POWER", "IOVDD"), "VSSIO": ("GROUND", "IOVSS")},
            [],
            [],
        ),
        (
            {"VDDIO": ("POWER", "IOVSS"), "VSSIO": ("GROUND", "IOVDD")},
            [],
            ["u0/VDDIO", "u0/VSSIO"],
        ),
        (
            {"VDDIO": ("POWER", "VSS_A"), "VSSIO": ("GROUND", "VDD_A")},
            [],
            ["u0/VDDIO", "u0/VSSIO"],
        ),
        (
            {"VDDIO": ("POWER", "NULL"), "VSSIO": ("GROUND", "IOVSS")},
            ["u0/VDDIO"],
            [],
        ),
    ],
)
def test_probe_counts_secondary_nets_of_the_opposite_role(pins, unconnected, crossed):
    """The emitted probe, run in ``tclsh`` over a stand-in database."""
    power = _validate_power(
        {
            "power_net": "VDD_A",
            "ground_net": "VSS_A",
            "straps": _BASE_STRAPS,
            "global_connections": _IO_RULES,
        }
    )
    table = " ".join(f"{pin} {{{sig} {net}}}" for pin, (sig, net) in pins.items())
    nets = "foreach net {IOVDD IOVSS} { proc $net {method} [list return $net] }"
    script = [f"set pins {{{table}}}", _FAKE_ODB, nets, *supply_probe_lines(power)]

    result = subprocess.run(
        ["tclsh"],
        input="\n".join(script) + "\n",
        text=True,
        capture_output=True,
        check=True,
        timeout=5,
    )

    for field, expected in (
        ("unconnected_supplies", unconnected),
        ("crossed_supplies", crossed),
    ):
        assert parse_supply_report(result.stdout, field) == {
            "count": len(expected),
            "sample": expected,
            "reason": None,
        }


def test_a_fully_wired_run_shows_the_targets_and_passes_the_gate(tmp_path, monkeypatch):
    _request, report = _floorplan(
        tmp_path,
        monkeypatch,
        _probe_stdout(0),
        global_connections=_IO_RULES,
        require_connected_supplies=True,
    )

    assert report["status"] == "ok"
    assert [rule["net"] for rule in report["power"]["global_connections"]] == [
        "IOVDD",
        "IOVSS",
    ]
    assert report["power"]["unconnected_supplies"]["count"] == 0
    assert report["power"]["crossed_supplies"]["count"] == 0


@pytest.mark.parametrize(
    "rule, labels",
    [
        # A same-role secondary target takes the rail off the primary net.
        ({"net_role": "power", "net": "IOVDD", "pin_pattern": "^VPWR$"}, None),
        ({"net_role": "ground", "net": "IOVSS", "pin_pattern": "^V.*$"}, None),
        # Naming the label's own primary net changes nothing.
        (
            {"net_role": "power", "net": "VDD", "pin_pattern": "^VPWR$"},
            {"VPWR": "VDD", "VGND": "VSS"},
        ),
        # A secondary rule that cannot match a rail label leaves it alone.
        (
            {"net_role": "power", "net": "IOVDD", "pin_pattern": "^IOVDD$"},
            {"VPWR": "VDD", "VGND": "VSS"},
        ),
    ],
)
def test_a_rule_that_may_move_a_rail_label_withdraws_its_mapping(rule, labels):
    power_info, _ = power_response_block(
        _validated(global_connections=[rule]),
        "sky130_fd_sc_hd",
        None,
        "floorplan",
        [],
    )

    assert power_info["library_rail_labels"] == labels
