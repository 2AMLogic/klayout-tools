"""Caller supply-pin connection rules of ``klt place-and-route``
(issue #10923).

The per-library ``add_global_connection`` rules name the platform's own pin
names, so a hard macro whose supplies carry other names kept them through
``global_connect``/``pdngen`` and nothing in the response said so.
``request.power.global_connections[]`` adds rules on top of the library's
table. This module pins the request validation, the emitted Tcl order and
the response echo against the stubbed engine. The count of supply pins left
without a net is ``tests/test_place_and_route_power_supplies.py``; the
real-engine counterpart of both is
``tests/test_place_and_route_power_connections_live.py``.
"""

from __future__ import annotations

import dataclasses

import pytest

from klayout_tools import place_and_route
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    _power_delivery_lines,
    _validate_power,
    run_place_and_route,
)
from klayout_tools.place_and_route_power_echo import power_response_block
from klayout_tools.place_and_route_power_supplies import supply_probe_lines
from test_place_and_route import (
    _BASE_STRAPS,
    _script_lines,
    _setup_success_env,
    _stage_script,
    _stub_openroad_success,
)

_BEGIN = "===KLT_UNCONNECTED_SUPPLIES_BEGIN==="
_END = "===KLT_UNCONNECTED_SUPPLIES_END==="

_RULES = [
    {"net_role": "power", "pin_pattern": "^VDDMAC$"},
    {"net_role": "ground", "pin_pattern": "^VSSMAC$", "inst_pattern": "^u_sram_.*$"},
]

_ECHOED_RULES = [
    {"net_role": "power", "pin_pattern": "^VDDMAC$", "inst_pattern": ".*"},
    {
        "net_role": "ground",
        "pin_pattern": "^VSSMAC$",
        "inst_pattern": "^u_sram_.*$",
    },
]

_LIBRARY_RULES = [
    "add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDD$} -power",
    "add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDDPE$}",
    "add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDDCE$}",
    "add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {VPWR}",
    "add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {VPB}",
    "add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^VSS$} -ground",
    "add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^VSSE$}",
    "add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {VGND}",
    "add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {VNB}",
]


def _validated(**extra):
    return _validate_power({"preset": "sky130hd", **extra}, "sky130_fd_sc_hd", None)


def _probe_stdout(count=None, sample=(), failed=None, crossed=()) -> str:
    """The probe's stdout block as the engine prints it: a run that counts
    the open pins also counts the ``crossed`` ones."""
    lines = [_BEGIN]
    if count is not None:
        lines.append(f"KLT_UNCONNECTED_SUPPLY_COUNT {count}")
    lines += [f"KLT_UNCONNECTED_SUPPLY {pin}" for pin in sample]
    if count is not None:
        lines.append(f"KLT_CROSSED_SUPPLY_COUNT {len(crossed)}")
    lines += [f"KLT_CROSSED_SUPPLY {pin}" for pin in crossed]
    if failed is not None:
        lines.append(f"KLT_UNCONNECTED_SUPPLIES_FAILED {failed}")
    lines.append(_END)
    return "\n".join(lines) + "\n"


def _stub_floorplan(monkeypatch, stdout: str) -> None:
    """A floorplan-only stub that prints ``stdout`` for a script carrying
    the probe, the way the engine executes the lines it is given."""
    _stub_openroad_success(monkeypatch, stages=("floorplan",))
    run = place_and_route.run_stage

    def run_with_probe(script_path, metrics_path, **kwargs):
        completed, path, lines = run(script_path, metrics_path, **kwargs)
        if "klt_unconnected_supplies" not in "\n".join(lines):
            return completed, path, lines
        probed = dataclasses.replace(completed, stdout=f"{completed.stdout}\n{stdout}")
        return probed, path, lines

    monkeypatch.setattr(place_and_route, "run_stage", run_with_probe)


def _floorplan(tmp_path, monkeypatch, stdout="", **power_overrides):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"preset": "sky130hd", **power_overrides},
    )
    _stub_floorplan(monkeypatch, stdout)
    return request_path, run_place_and_route(request_path)


def test_preset_with_a_stock_library_adds_rules_without_restating_the_table():
    validated = _validated(global_connections=_RULES, require_connected_supplies=True)

    assert validated["preset"] == "sky130hd"
    assert validated["global_connections"] == _ECHOED_RULES
    assert validated["require_connected_supplies"] is True


def test_omitted_fields_validate_to_no_rules_and_no_gate():
    validated = _validated()

    assert validated["global_connections"] == []
    assert validated["require_connected_supplies"] is False


def test_empty_rule_list_is_accepted():
    assert _validated(global_connections=[])["global_connections"] == []


def test_global_connections_must_be_a_list():
    with pytest.raises(
        PlaceAndRouteError, match=r"request\.power\.global_connections must be a list"
    ):
        _validated(global_connections=_RULES[0])


@pytest.mark.parametrize(
    "entry, message",
    [
        ("^VDDMAC$", "request.power.global_connections[0] must be a JSON object"),
        (
            {"net_role": "power", "pin_pattern": "^A$", "primary": True},
            "request.power.global_connections[0] has unknown key(s): primary",
        ),
        (
            {"net_role": "vdd", "pin_pattern": "^A$"},
            "request.power.global_connections[0].net_role must be 'power' or 'ground'",
        ),
        (
            {"pin_pattern": "^A$"},
            "request.power.global_connections[0].net_role must be 'power' or 'ground'",
        ),
        (
            {"net_role": "power"},
            "request.power.global_connections[0].pin_pattern is required and must "
            "be a non-empty string",
        ),
        (
            {"net_role": "power", "pin_pattern": ""},
            "request.power.global_connections[0].pin_pattern is required and must "
            "be a non-empty string",
        ),
        (
            {"net_role": "power", "pin_pattern": 7},
            "request.power.global_connections[0].pin_pattern is required and must "
            "be a non-empty string",
        ),
        (
            {"net_role": "power", "pin_pattern": "^A$", "inst_pattern": ""},
            "request.power.global_connections[0].inst_pattern must be a non-empty "
            "string",
        ),
        (
            {"net_role": "power", "pin_pattern": "^A$", "inst_pattern": ["u0"]},
            "request.power.global_connections[0].inst_pattern must be a non-empty "
            "string",
        ),
    ],
)
def test_malformed_rule_is_a_named_request_error(entry, message):
    with pytest.raises(PlaceAndRouteError) as exc:
        _validated(global_connections=[entry])

    assert message in str(exc.value)


@pytest.mark.parametrize(
    "pattern, reason",
    [
        ("^A} -power; junk {", "unmatched '}'"),
        ("^VDD{2", "unmatched '{'"),
        ("^VDD\\", "ends with a backslash"),
        ("^VDD\t$", "control character"),
        ("^VDD\n$", "control character"),
    ],
)
@pytest.mark.parametrize("field", ["pin_pattern", "inst_pattern"])
def test_pattern_that_braces_cannot_pass_verbatim_is_rejected(pattern, reason, field):
    """Each pattern would otherwise end the braced word early or change under
    Tcl's own backslash rules, so it never reaches the script."""
    rule = {"net_role": "power", "pin_pattern": "^A$", field: pattern}

    with pytest.raises(PlaceAndRouteError) as exc:
        _validated(global_connections=[rule])

    assert f"request.power.global_connections[0].{field}" in str(exc.value)
    assert reason in str(exc.value)


@pytest.mark.parametrize(
    "pattern", ["^VDD\\[0\\]$", "^(VDD|VCCA){1,2}$", "u\\[0\\].*", "^VDD$"]
)
def test_patterns_braces_pass_verbatim_are_accepted(pattern):
    rule = {"net_role": "power", "pin_pattern": "^A$", "inst_pattern": pattern}

    validated = _validated(global_connections=[rule])["global_connections"][0]

    assert validated["inst_pattern"] == pattern


@pytest.mark.parametrize("flag", ["true", 1, None])
def test_require_connected_supplies_must_be_a_boolean(flag):
    with pytest.raises(
        PlaceAndRouteError,
        match=r"request\.power\.require_connected_supplies must be a boolean",
    ):
        _validated(require_connected_supplies=flag)


def test_caller_rules_follow_the_library_table_and_precede_global_connect():
    lines = _power_delivery_lines(
        _validated(global_connections=_RULES), "sky130_fd_sc_hd", None
    )
    connections = [line for line in lines if line.startswith("add_global_connection")]

    assert connections == [
        *_LIBRARY_RULES,
        "add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDDMAC$}",
        "add_global_connection -net {VSS} -inst_pattern {^u_sram_.*$} "
        "-pin_pattern {^VSSMAC$}",
    ]
    assert not any(line.endswith(("-power", "-ground")) for line in connections[9:])
    assert lines[lines.index("global_connect") - 1] == connections[-1]


def test_caller_rules_follow_a_library_power_pins_override():
    library = {"power_pins": [("power", "^VCORE$", True), ("ground", "^VSUB$", True)]}
    lines = _power_delivery_lines(
        _validated(global_connections=_RULES[:1]), "sky130_fd_sc_hd", library
    )
    connections = [line for line in lines if line.startswith("add_global_connection")]

    assert connections == [
        "add_global_connection -net {VDD} -inst_pattern {.*} "
        "-pin_pattern {^VCORE$} -power",
        "add_global_connection -net {VSS} -inst_pattern {.*} "
        "-pin_pattern {^VSUB$} -ground",
        "add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDDMAC$}",
    ]


def test_hand_written_straps_take_the_rules_too():
    lines = _power_delivery_lines(
        _validate_power({"straps": _BASE_STRAPS, "global_connections": _RULES[:1]}),
        "sky130_fd_sc_hd",
        None,
    )

    assert _LIBRARY_RULES[0] in lines
    assert (
        "add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDDMAC$}"
        in lines
    )


def test_caller_rule_uses_the_named_supply_nets():
    lines = _power_delivery_lines(
        _validate_power(
            {
                "power_net": "VDD_3V3",
                "ground_net": "VSS_3V3",
                "straps": _BASE_STRAPS,
                "global_connections": _RULES,
            }
        ),
        "sky130_fd_sc_hd",
        None,
    )

    assert (
        "add_global_connection -net {VDD_3V3} -inst_pattern {.*} "
        "-pin_pattern {^VDDMAC$}"
    ) in lines
    assert (
        "add_global_connection -net {VSS_3V3} -inst_pattern {^u_sram_.*$} "
        "-pin_pattern {^VSSMAC$}"
    ) in lines


def test_omitted_fields_keep_todays_rules_and_straps_apart_from_the_probe():
    """No new field: the connection rules are the table's, byte for byte,
    and the only addition after ``pdngen`` is the probe."""
    lines = _power_delivery_lines(_validated(), "sky130_fd_sc_hd", None)
    probe = supply_probe_lines(_validated())

    assert [line for line in lines if line.startswith("add_global_connection")] == (
        _LIBRARY_RULES
    )
    assert lines[-len(probe) :] == probe
    assert lines[: -len(probe)][-1] == "pdngen"


def test_floorplan_script_carries_rules_then_probe(tmp_path, monkeypatch):
    request_path, _report = _floorplan(
        tmp_path, monkeypatch, _probe_stdout(0), global_connections=_RULES
    )
    lines = _script_lines(_stage_script(request_path, "floorplan"))
    connect = lines.index("global_connect")

    assert lines[connect - 2].endswith("-pin_pattern {^VDDMAC$}")
    assert lines[connect - 1].endswith("-pin_pattern {^VSSMAC$}")
    assert lines.index("pdngen") < lines.index(f'puts "{_BEGIN}"')


def test_response_lists_the_applied_caller_rules():
    power_info, _ = power_response_block(
        _validated(global_connections=_RULES), "sky130_fd_sc_hd", None, "floorplan", []
    )

    assert power_info["global_connections"] == _ECHOED_RULES


def test_response_echoes_no_rules_when_none_were_given():
    power_info, _ = power_response_block(
        _validated(), "sky130_fd_sc_hd", None, "floorplan", []
    )

    assert power_info["global_connections"] == []
    assert power_info["unconnected_supplies"] is None
    assert power_info["crossed_supplies"] is None


def test_response_without_power_echoes_no_rules():
    power_info, _ = power_response_block(None, "sky130_fd_sc_hd", None, "floorplan", [])

    assert power_info["global_connections"] == []
    assert power_info["unconnected_supplies"] is None


def test_echoed_rules_do_not_alias_the_validated_request():
    validated = _validated(global_connections=_RULES)
    power_info, _ = power_response_block(
        validated, "sky130_fd_sc_hd", None, "floorplan", []
    )
    power_info["global_connections"][0]["pin_pattern"] = "^EDITED$"

    assert validated["global_connections"][0]["pin_pattern"] == "^VDDMAC$"
