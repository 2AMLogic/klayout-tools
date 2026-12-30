"""Issue #11833: ``request.timing_driven_placement`` and
``request.resizer_repair`` switch off the passes a clock turns on --
``global_placement -timing_driven``, and the ``repair_design``/
``repair_timing`` calls of ``place`` and ``cts`` -- while the constraints,
clock-tree synthesis and timing reports stay."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock_request import validate_clock_constraints
from klayout_tools.place_and_route_power_request import _validate_power
from klayout_tools.place_and_route_tap_gap import tap_gap_details, tap_gap_risk
from klayout_tools.place_and_route_timing_repair import (
    SWITCH_FIELDS,
    TimingRepairMargins,
    validate_margins,
)
from klayout_tools.place_and_route_unconstrained import cts_stage_lines
from klayout_tools.place_and_route_warnings import clock_warnings
from test_place_and_route import (
    _make_pdk_install,
    _script_lines,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write_request,
)
from test_place_and_route_corners import _setup as _setup_rebuild
from test_place_and_route_hold_buffers import _FIXTURE, _NAMES, _library
from test_place_and_route_hold_buffers import _lines as _asap7_lines

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CONSTRAINTS = {
    "clock_port": "clk",
    "clock_period_ns": 2,
    "input_delay_ns": 0.2,
    "output_delay_ns": 0.3,
    "max_transition_ns": 0.5,
    "max_capacitance_pf": 0.2,
    "max_fanout": 8,
}
OFF = {"timing_driven_placement": False, "resizer_repair": False}
ON = {"timing_driven_placement": True, "resizer_repair": True}
#: Every combination of the two switches.
COMBINATIONS = [
    {"timing_driven_placement": placement, "resizer_repair": repair}
    for placement in (True, False)
    for repair in (True, False)
]
#: What ``resizer_repair`` owns, per stage script, in emission order.
REPAIR_LINES = {
    "place": ["repair_design", "repair_timing"],
    "cts": ["repair_timing", "repair_timing -hold"],
}


def _run(tmp_path, monkeypatch, **overrides) -> tuple[dict, dict[str, list[str]]]:
    """One stubbed run in its own directory: the report and, per stage, the
    script lines with that directory's path factored out."""
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / ".git").mkdir(exist_ok=True)
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request_path)
    scripts = {
        path.stem.rsplit("_", 1)[1]: [
            line.replace(str(tmp_path), "<dir>") for line in _script_lines(str(path))
        ]
        for path in (tmp_path / ".klt" / "place-and-route").glob("*.tcl")
    }
    return report, scripts


def _expected(
    default: dict[str, list[str]], switches: dict[str, bool]
) -> dict[str, list[str]]:
    """The default scripts minus exactly what each off switch owns."""
    scripts = {stage: list(lines) for stage, lines in default.items()}
    if not switches["timing_driven_placement"]:
        scripts["place"] = [
            line.replace(" -timing_driven", "") for line in scripts["place"]
        ]
    if not switches["resizer_repair"]:
        for stage, lines in REPAIR_LINES.items():
            for line in lines:
                scripts[stage].remove(line)
    return scripts


@pytest.mark.parametrize("switches", COMBINATIONS)
def test_each_combination_drops_only_what_it_names(tmp_path, monkeypatch, switches):
    _, default = _run(tmp_path / "default", monkeypatch, constraints=CONSTRAINTS)
    report, scripts = _run(
        tmp_path / "switched", monkeypatch, constraints=CONSTRAINTS, **switches
    )

    assert scripts == _expected(default, switches)

    place, cts = "\n".join(scripts["place"]), "\n".join(scripts["cts"])
    assert "-routability_driven" in place
    assert ("-timing_driven" in place) is switches["timing_driven_placement"]
    assert ("repair_design" in place) is switches["resizer_repair"]
    assert ("repair_timing" in place) is switches["resizer_repair"]
    assert ("repair_timing" in cts) is switches["resizer_repair"]
    assert "clock_tree_synthesis -root_buf" in cts
    for stage, lines in scripts.items():
        text = "\n".join(lines)
        for command in (
            "create_clock",
            "set_input_delay",
            "set_output_delay",
            "set_max_transition",
            "set_max_capacitance",
            "set_max_fanout",
        ):
            assert command in text, (stage, command)

    assert report["timing_status"] == "constrained"
    assert {key: report["applied"][key] for key in SWITCH_FIELDS} == switches
    assert report["timing_repair"]["parasitic_basis"] == (
        "placement" if switches["resizer_repair"] else None
    )


@pytest.mark.parametrize("value", [True, None])
def test_omitted_true_and_null_are_the_same_run(tmp_path, monkeypatch, value):
    omitted_report, omitted = _run(tmp_path / "omitted", monkeypatch)
    report, scripts = _run(
        tmp_path / "given", monkeypatch, **dict.fromkeys(SWITCH_FIELDS, value)
    )

    assert scripts == omitted
    assert "-timing_driven" in "\n".join(omitted["place"])
    for name, lines in REPAIR_LINES.items():
        assert set(lines) <= set(omitted[name])
    for response in (omitted_report, report):
        assert {key: response["applied"][key] for key in SWITCH_FIELDS} == ON


@pytest.mark.parametrize("switches", [ON, OFF])
def test_unconstrained_run_is_unchanged_and_reports_both_off(
    tmp_path, monkeypatch, switches
):
    _, default = _run(tmp_path / "default", monkeypatch, constraints={})
    report, scripts = _run(tmp_path / "given", monkeypatch, constraints={}, **switches)

    assert scripts == default
    assert {key: report["applied"][key] for key in SWITCH_FIELDS} == OFF
    assert report["timing_repair"]["parasitic_basis"] is None


@pytest.mark.parametrize("field", SWITCH_FIELDS)
@pytest.mark.parametrize("value", [0, 1, "false", "", [], {}, 0.0])
def test_wrongly_typed_switch_is_a_request_error(tmp_path, monkeypatch, field, value):
    with pytest.raises(PlaceAndRouteError, match=rf"request\.{field} must be a bool"):
        _run(tmp_path, monkeypatch, **{field: value})
    assert not list((tmp_path / ".klt").rglob("*.tcl"))


@pytest.mark.parametrize(
    "margins",
    [
        {"setup_margin_ns": 0.1},
        {"hold_margin_ns": 0},
        {"setup_margin_ns": 0.1, "hold_margin_ns": 0.2},
    ],
)
def test_margin_with_repair_off_names_the_field(margins):
    with pytest.raises(PlaceAndRouteError, match="resizer_repair: false") as exc:
        validate_margins(margins, 2.0, {"resizer_repair": False})
    for field in margins:
        assert field in str(exc.value)


def test_margin_with_only_timing_driven_placement_off_is_kept():
    margins = validate_margins(
        {"setup_margin_ns": 0.1}, 2.0, {"timing_driven_placement": False}
    )
    assert margins.repair_timing_line() == "repair_timing -setup_margin 0.1"
    assert margins.resizer_repair and not margins.timing_driven_placement


def test_margin_with_repair_off_fails_the_run_before_any_stage(tmp_path, monkeypatch):
    with pytest.raises(PlaceAndRouteError, match="setup_margin_ns"):
        _run(
            tmp_path,
            monkeypatch,
            constraints={**CONSTRAINTS, "setup_margin_ns": 0.1},
            resizer_repair=False,
        )
    assert not list((tmp_path / ".klt").rglob("*.tcl"))


def test_every_rebuilt_corner_takes_the_switches(tmp_path, monkeypatch):
    request_path = _setup_rebuild(tmp_path, monkeypatch)
    path = Path(request_path)
    doc = json.loads(path.read_text())
    doc |= {
        "target_stage": "cts",
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "constraints": CONSTRAINTS,
        **OFF,
    }
    path.write_text(json.dumps(doc))
    _stub_openroad_success(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    for run in report["corner_runs"]:
        assert {key: run["applied"][key] for key in SWITCH_FIELDS} == OFF
        assert run["timing_repair"]["parasitic_basis"] is None
    for stage in ("place", "cts"):
        scripts = sorted(tmp_path.rglob(f"pnr_gcd_{stage}.tcl"))
        assert len(scripts) == len(report["corner_runs"])
        for script in scripts:
            text = "\n".join(_script_lines(str(script)))
            assert "create_clock" in text
            for command in ("-timing_driven", "repair_design", "repair_timing"):
                assert command not in text


def test_generated_clock_keeps_its_measurements_without_repair():
    clocks = validate_clock_constraints(
        {
            "clock_port": "clk",
            "clock_period_ns": 10,
            "generated_clocks": [{"source": "clk", "pin": "ff/Q", "divide_by": 2}],
        }
    )
    off = validate_margins({}, 10, {"resizer_repair": False})

    default = cts_stage_lines(False, "buf", clocks, [], "out", "top")
    switched = cts_stage_lines(False, "buf", clocks, [], "out", "top", off)

    assert switched == [line for line in default if line not in REPAIR_LINES["cts"]]
    assert "set_propagated_clock [all_clocks]" in switched


@pytest.mark.parametrize(
    ("repaired", "phrase"),
    [
        (True, "-0.4650 ns after post-CTS repair;"),
        (False, "-0.4650 ns at the end of the stage (no post-CTS repair:"),
    ],
)
def test_feedback_warning_does_not_claim_a_repair_that_did_not_run(repaired, phrase):
    clocks = validate_clock_constraints({"clock_port": "clk", "clock_period_ns": 10})
    stage = {
        "name": "cts",
        "feedback_paths": [
            {
                "clock": "gen",
                "from_pin": "ff/Q",
                "to_pin": "ff/D",
                "off_tree_pins": [],
                "setup_slack_before_cts_ns": 1.0,
                "setup_slack_after_cts_ns": -0.465,
                "setup_slack_after_repair_ns": -0.465,
                "cts_changed_slack": True,
            }
        ],
    }

    warnings = clock_warnings("cts", clocks, [stage], {"resizer_repair": repaired})

    assert len(warnings) == 1
    assert phrase in warnings[0]


@pytest.mark.parametrize("stage", ["place", "cts"])
@pytest.mark.parametrize(
    "name", ["asap7sc7p5t_28", "asap7sc7p5t_rvt", "asap7sc7p5t_28_R"]
)
def test_repair_off_never_lifts_the_asap7_hold_buffer_default(name, stage):
    """With no repair call there is nothing to lift ``HB*`` for (issues
    #11833 and #11927): the opening exclusion is the only ``dont_use`` line."""
    margins = TimingRepairMargins(resizer_repair=False)
    lines = _asap7_lines(name, stage, margins=margins)

    assert [line for line in lines if "dont_use" in line] == [
        "set_dont_use {HB*xp*_ASAP7*}"
    ]
    assert not [line for line in lines if line.startswith("repair_")]


_HB4 = "HB4xp67_ASAP7_75t_R"


def _write_hb_lefs(cell_lef, tech_lef):
    """A 0.22 um tap distance leaves a 0.324 um gap, narrower than HB4."""
    tech_lef.write_text(
        "VERSION 5.7 ;\nUNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\nEND LIBRARY\n"
    )
    cell_lef.write_text(
        "VERSION 5.7 ;\n"
        "MACRO TAPCELL_ASAP7_75t_R\n  SIZE 0.108 BY 0.27 ;\n"
        "END TAPCELL_ASAP7_75t_R\n"
        f"MACRO {_HB4}\n  SIZE 0.378 BY 0.27 ;\n"
        "  PIN A\n    DIRECTION INPUT ;\n  END A\n"
        f"END {_HB4}\nEND LIBRARY\n"
    )


@pytest.mark.parametrize("name", _NAMES)
def test_tap_gap_still_counts_an_over_wide_hold_buffer(tmp_path, name):
    """Existing HB instances count even when the request never lifts the default."""
    cell_lef, tech_lef = tmp_path / "c.lef", tmp_path / "t.lef"
    _write_hb_lefs(cell_lef, tech_lef)

    def risk(library, **options):
        power = _validate_power(
            {"preset": "asap7sc7p5t", "tapcell": {"distance_um": 0.22}}, name, library
        )
        return tap_gap_risk(
            name, library, power, str(cell_lef), str(tech_lef), **options
        )

    netlist = tmp_path / "top.v"
    netlist.write_text(
        "module top (a);\n  input a;\n  HB4xp67_ASAP7_75t_R u0 (.A(a));\nendmodule\n"
    )
    existing = {"netlist_path": str(netlist), "hdl_toplevel": "top"}
    off = TimingRepairMargins(resizer_repair=False)
    for library, options, expected in (
        (_library(name), {}, ((_HB4, 0.378),)),
        (_library(name, dont_use=["HB*"]), {}, ()),
        (_library(name), {"timing_margins": off}, ()),
    ):
        standalone = risk(library, **options)
        assert (standalone.masters if standalone else ()) == expected
        result = risk(library, **options, **existing)
        assert result.masters == expected
        assert result.instantiated_masters == ((_HB4, 0.378, 1),)

    cts = risk(_library(name, cts_buffer=_HB4), timing_margins=off)
    advisory = tap_gap_details(cts)["tap_gap_risk"]
    assert advisory["masters"] == [{"name": _HB4, "width_um": 0.378}]
    assert advisory["dont_use"] == []


def _run_asap7_tap_gap(tmp_path, monkeypatch, request, netlist):
    name = "asap7sc7p5t_rvt"
    request["pdk"]["cell_library"] = name
    request["power"]["tapcell"] = {"distance_um": 0.22}
    root = tmp_path / "install"
    variant = _make_pdk_install(root, "asap7A", cell_library=name, corner="TT")
    lib = variant / "libs.ref" / name
    _write_hb_lefs(lib / "lef" / f"{name}.lef", lib / "techlef" / f"{name}__nom.tlef")
    (tmp_path / "top.v").write_text(netlist)
    path = _write_request(tmp_path / "request.json", request)
    _stub_openroad_success(monkeypatch)
    return run_place_and_route(path, pdk_root=str(root), pdk_variant="asap7A")


@pytest.mark.parametrize(
    ("stage", "clock", "repair", "cts_override", "warns"),
    [
        ("floorplan", True, True, False, False),
        ("place", True, True, False, True),
        ("place", True, False, False, False),
        ("place", False, True, False, False),
        ("place", True, False, True, False),
        ("cts", False, True, True, False),
        ("cts", True, False, False, False),
        ("cts", True, False, True, True),
    ],
)
def test_tap_gap_follows_the_requested_passes(
    tmp_path, monkeypatch, stage, clock, repair, cts_override, warns
):
    """Exercise request validation, tap pre-flight and the generated stages together."""
    request = json.loads(_FIXTURE.read_text())
    request["target_stage"] = stage
    request["resizer_repair"] = repair
    if not clock:
        del request["constraints"]
    if cts_override:
        request["library"]["cts_buffer"] = _HB4
    report = _run_asap7_tap_gap(
        tmp_path, monkeypatch, request, "module top(clk); input clk; endmodule\n"
    )
    warnings = [w for w in report["warnings"] if "tapcell gap warning" in w]
    if not warns:
        assert warnings == []
        return
    (warning,) = warnings
    assert "0.324 um gap" in warning and _HB4 in warning
    if cts_override:
        assert "library.cts_buffer" in warning
        assert "dont_use" not in warning
    else:
        assert "library.dont_use" in warning


def test_parameter_override_does_not_hide_an_existing_hold_buffer(
    tmp_path, monkeypatch
):
    request = json.loads(_FIXTURE.read_text())
    request.update(target_stage="place", resizer_repair=False)
    netlist = (
        "module top(clk); input clk;\n"
        "  ram #(32) mem (.CLK(clk));\n"
        f"  {_HB4} buf0 (.A(clk));\n"
        "endmodule\n"
    )

    report = _run_asap7_tap_gap(tmp_path, monkeypatch, request, netlist)

    (warning,) = [w for w in report["warnings"] if "tapcell gap warning" in w]
    assert f"already instantiates {_HB4} (1 instance)" in warning
    assert "may still select" not in warning
