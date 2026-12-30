"""Issue #8464: ``constraints.setup_margin_ns`` / ``constraints.hold_margin_ns``
reach OpenROAD's ``repair_timing`` (``place``) and the ``cts`` stage's two
repairs -- ``repair_timing`` then ``repair_timing -hold`` (issue #10098) --
never the post-route corner sweep or the SPEF STA pass, and the additive
``timing_repair`` response block echoes what was applied."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from klayout_tools import place_and_route
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_request_checks import _validate_request_level
from klayout_tools.place_and_route_timing_repair import (
    MARGIN_FIELDS,
    TimingRepairMargins,
    validate_margins,
)
from test_place_and_route import (
    _base_request,
    _make_pdk_install,
    _script_lines,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)
from test_place_and_route_corners import _setup as _setup_rebuild
from test_place_and_route_resume import STAGES, _record_stage_runs
from test_post_route_sta import _LIVE_ONLY
from test_sta_multicycle_run import _feedback_netlist

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CLOCK = {"clock_port": "clk", "clock_period_ns": 2}
_ATTR = {"setup_margin_ns": "setup_ns", "hold_margin_ns": "hold_ns"}


def _repair_timing_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("repair_timing")]


def _scripts(tmp_path) -> dict[str, str]:
    directory = tmp_path / ".klt" / "place-and-route"
    return {
        path.name: "\n".join(_script_lines(str(path)))
        for path in sorted(directory.glob("*.tcl"))
    }


def _run(tmp_path, monkeypatch, **overrides):
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return run_place_and_route(request_path)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("field", MARGIN_FIELDS)
@pytest.mark.parametrize("value", [0, 0.0, 0.25, 1, 2])
def test_validate_margins_accepts_non_negative_numbers(field, value):
    margins = validate_margins({field: value}, 2.0)
    assert getattr(margins, _ATTR[field]) == float(value)
    other = _ATTR[MARGIN_FIELDS[1 - MARGIN_FIELDS.index(field)]]
    assert getattr(margins, other) is None
    assert margins.constrained


@pytest.mark.parametrize("field", MARGIN_FIELDS)
@pytest.mark.parametrize(
    "value",
    [
        -0.1,
        -1,
        True,
        False,
        math.nan,
        math.inf,
        -math.inf,
        10**400,
        "0.5",
        [0.5],
        {"ns": 0.5},
    ],
)
def test_validate_margins_rejects_bad_values_naming_the_field(field, value):
    with pytest.raises(
        PlaceAndRouteError,
        match=f"request\\.constraints\\.{field} must be a finite number >= 0",
    ):
        validate_margins({field: value}, 2.0)


def test_validate_margins_fields_are_independent_and_lines_are_exact():
    assert validate_margins({}, 2.0) == TimingRepairMargins()
    assert validate_margins({"setup_margin_ns": 0.3}, 2.0) == TimingRepairMargins(
        setup_ns=0.3
    )
    assert validate_margins({"hold_margin_ns": 0.1}, 2.0) == TimingRepairMargins(
        hold_ns=0.1
    )
    both = validate_margins({"hold_margin_ns": 0.1, "setup_margin_ns": 0.3}, 2.0)
    assert both == TimingRepairMargins(setup_ns=0.3, hold_ns=0.1)
    assert both.flags == " -setup_margin 0.3 -hold_margin 0.1"
    assert (
        both.repair_timing_line() == "repair_timing -setup_margin 0.3 -hold_margin 0.1"
    )
    assert (
        both.repair_timing_line("-hold")
        == "repair_timing -hold -setup_margin 0.3 -hold_margin 0.1"
    )
    bare = TimingRepairMargins()
    assert bare.flags == ""
    assert bare.repair_timing_line() == "repair_timing"
    assert bare.repair_timing_line("-hold") == "repair_timing -hold"


def test_validate_margins_require_a_clock():
    with pytest.raises(
        PlaceAndRouteError, match=r"constraints\.setup_margin_ns requires"
    ):
        validate_margins({"setup_margin_ns": 0.3}, None)
    with pytest.raises(
        PlaceAndRouteError, match=r"constraints\.hold_margin_ns requires"
    ):
        validate_margins({"hold_margin_ns": 0.3}, None)
    with pytest.raises(
        PlaceAndRouteError, match=r"setup_margin_ns/hold_margin_ns require"
    ):
        validate_margins({"setup_margin_ns": 0.3, "hold_margin_ns": 0.3}, None)
    assert validate_margins({}, None) == TimingRepairMargins(constrained=False)


def test_request_level_checks_carry_the_margins(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints={**CLOCK, "setup_margin_ns": 0.4}
    )
    checks = _validate_request_level(
        json.loads(Path(request_path).read_text()), str(tmp_path)
    )
    assert checks.timing_margins == TimingRepairMargins(setup_ns=0.4)


@pytest.mark.parametrize("field", MARGIN_FIELDS)
@pytest.mark.parametrize("constraints", [None, {}])
def test_margin_on_unconstrained_run_fails_before_any_stage(
    tmp_path, monkeypatch, field, constraints
):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints={**(constraints or {}), field: 0.3}
    )
    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(PlaceAndRouteError, match=rf"constraints\.{field} requires"):
        run_place_and_route(request_path)
    assert ran == []


@pytest.mark.parametrize("field", MARGIN_FIELDS)
def test_margin_on_unconstrained_rebuild_corners_fails_once(
    tmp_path, monkeypatch, field
):
    request_path = _setup_rebuild(tmp_path, monkeypatch)
    path = Path(request_path)
    doc = json.loads(path.read_text())
    doc["constraints"] = {field: 0.3}
    path.write_text(json.dumps(doc))
    _stub_openroad_success(monkeypatch)
    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(PlaceAndRouteError, match=rf"constraints\.{field} requires"):
        run_place_and_route(request_path)
    assert ran == []


def test_cli_reports_margin_validation_error(tmp_path, monkeypatch, capsys):
    from klayout_tools.cli import main

    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=None)
    path = Path(request_path)
    doc = json.loads(path.read_text())
    doc["constraints"] = {"hold_margin_ns": 0.1}
    path.write_text(json.dumps(doc))
    assert main(["place-and-route", request_path, "--format", "json"]) == 1
    captured = capsys.readouterr()
    message = json.loads(captured.err or captured.out)["error"]["message"]
    assert "constraints.hold_margin_ns requires" in message
    assert not list(tmp_path.rglob("*_place.tcl"))


# --------------------------------------------------------------------------- #
# Tcl emission
# --------------------------------------------------------------------------- #


def test_omitted_and_null_margins_emit_bare_repair_timing(tmp_path, monkeypatch):
    omitted = _run(tmp_path, monkeypatch, constraints=CLOCK)
    scripts = _scripts(tmp_path)
    assert _repair_timing_lines(scripts["pnr_gcd_place.tcl"]) == ["repair_timing"]
    # Issue #10098: the `cts` stage repairs setup after the tree, then hold.
    assert _repair_timing_lines(scripts["pnr_gcd_cts.tcl"]) == [
        "repair_timing",
        "repair_timing -hold",
    ]
    assert not any(
        "-setup_margin" in t or "-hold_margin" in t for t in scripts.values()
    )
    assert omitted["timing_repair"] == {
        "setup_margin_ns": None,
        "hold_margin_ns": None,
        "parasitic_basis": "placement",
    }

    explicit = tmp_path / "explicit"
    explicit.mkdir()
    request_path = _setup_success_env(
        explicit,
        monkeypatch,
        constraints={**CLOCK, "setup_margin_ns": None, "hold_margin_ns": None},
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    nulls = run_place_and_route(request_path)
    # Same scripts modulo the two runs' own request/install directories.
    rebased = {
        name: text.replace(str(explicit), str(tmp_path))
        for name, text in _scripts(explicit).items()
    }
    assert rebased == scripts
    assert nulls["timing_repair"] == omitted["timing_repair"]


@pytest.mark.parametrize(
    ("margins", "setup", "hold", "place_line", "cts_line"),
    [
        (
            {"setup_margin_ns": 0.5},
            0.5,
            None,
            "repair_timing -setup_margin 0.5",
            "repair_timing -hold -setup_margin 0.5",
        ),
        (
            {"hold_margin_ns": 0.1},
            None,
            0.1,
            "repair_timing -hold_margin 0.1",
            "repair_timing -hold -hold_margin 0.1",
        ),
        (
            {"setup_margin_ns": 0.5, "hold_margin_ns": 0.1},
            0.5,
            0.1,
            "repair_timing -setup_margin 0.5 -hold_margin 0.1",
            "repair_timing -hold -setup_margin 0.5 -hold_margin 0.1",
        ),
        (
            {"setup_margin_ns": 0, "hold_margin_ns": 0},
            0.0,
            0.0,
            "repair_timing -setup_margin 0.0 -hold_margin 0.0",
            "repair_timing -hold -setup_margin 0.0 -hold_margin 0.0",
        ),
    ],
)
def test_margins_reach_only_place_and_cts_repair_timing(
    tmp_path, monkeypatch, margins, setup, hold, place_line, cts_line
):
    _make_pdk_install(tmp_path / "install", "sky130A", corner="ss_100C_1v60")
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints={**CLOCK, **margins}, post_route_spef=True
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)
    report = run_place_and_route(request_path)
    scripts = _scripts(tmp_path)
    assert (
        "pnr_gcd_route_corners.tcl" in scripts and "pnr_gcd_route_spef.tcl" in scripts
    )
    assert _repair_timing_lines(scripts["pnr_gcd_place.tcl"]) == [place_line]
    # Issue #10098: post-CTS setup repair carries the place stage's own
    # flags and precedes the hold repair; both follow the tree's parasitics.
    assert _repair_timing_lines(scripts["pnr_gcd_cts.tcl"]) == [place_line, cts_line]
    cts = scripts["pnr_gcd_cts.tcl"].splitlines()
    tree = next(
        i for i, line in enumerate(cts) if line.startswith("clock_tree_synthesis")
    )
    parasitics = cts.index("estimate_parasitics -placement", tree)
    assert tree < parasitics < cts.index(place_line) < cts.index(cts_line)
    assert cts.index(cts_line) < cts.index("detailed_placement")
    for name, text in scripts.items():
        if name not in ("pnr_gcd_place.tcl", "pnr_gcd_cts.tcl"):
            assert "repair_timing" not in text, name
            assert "-setup_margin" not in text and "-hold_margin" not in text, name
    assert report["timing_repair"] == {
        "setup_margin_ns": setup,
        "hold_margin_ns": hold,
        "parasitic_basis": "placement",
    }


@pytest.mark.parametrize("margins", [{"setup_margin_ns": 0.5}, {"hold_margin_ns": 0.1}])
def test_unconstrained_run_with_margins_emits_no_repair_timing(
    tmp_path, monkeypatch, margins
):
    """Guarded by validation at the request level; the script assembly
    itself still skips every repair pass when no clock exists."""
    lines = place_and_route._stage_script_lines(
        stage="place",
        checkpoint_in="/tmp/in.odb",
        checkpoint_out="/tmp/out.odb",
        tech_lef="t.lef",
        cell_lef="c.lef",
        liberty_path="c.lib",
        netlist_path="n.v",
        hdl_toplevel="top",
        floorplan={"method": "def", "def_path": "/tmp/f.def"},
        io_spec={"layer_h": "met4", "layer_v": "met3"},
        macros=[],
        power=None,
        max_transition_ns=None,
        max_capacitance_pf=None,
        max_fanout=None,
        input_delay_ns=None,
        output_delay_ns=None,
        cell_library="sky130_fd_sc_hd",
        seed=1,
        output_dir="/tmp",
        route_critical_nets_percentage=0,
        max_antenna_repair_iterations=1,
        timing_margins=TimingRepairMargins(**{_ATTR[k]: v for k, v in margins.items()}),
    )
    assert _repair_timing_lines("\n".join(lines)) == []


# --------------------------------------------------------------------------- #
# Response block and resume
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("target_stage", "constrained", "basis"),
    [
        ("floorplan", True, None),
        ("place", True, "placement"),
        ("cts", True, "placement"),
        ("route", True, "placement"),
        ("place", False, None),
        ("cts", False, None),
        ("route", False, None),
    ],
)
def test_timing_repair_parasitic_basis(
    tmp_path, monkeypatch, target_stage, constrained, basis
):
    report = _run(
        tmp_path,
        monkeypatch,
        target_stage=target_stage,
        constraints=CLOCK if constrained else None,
    )
    assert report["timing_repair"] == {
        "setup_margin_ns": None,
        "hold_margin_ns": None,
        "parasitic_basis": basis,
    }
    # The block is top-level and additive: `applied` keeps its exact key set.
    assert set(report["applied"]) == {
        "placement_density",
        "timing_driven_placement",
        "resizer_repair",
        "route_congestion_iterations",
        "route_allow_congestion",
        "route_detailed_iterations",
        "route_disable_via_gen",
        "antenna_repair_ratio_margin",
        "signal_layers",
    }


def test_each_rebuilt_corner_carries_its_own_timing_repair(tmp_path, monkeypatch):
    request_path = _setup_rebuild(tmp_path, monkeypatch)
    path = Path(request_path)
    doc = json.loads(path.read_text())
    doc["target_stage"] = "cts"
    doc["io"] = {"layer_h": "met3", "layer_v": "met2"}
    doc["constraints"] = {**CLOCK, "setup_margin_ns": 0.5}
    path.write_text(json.dumps(doc))
    _stub_openroad_success(monkeypatch)
    report = run_place_and_route(request_path)
    assert report["status"] == "ok"
    assert "timing_repair" not in report
    assert all(
        run["timing_repair"]
        == {
            "setup_margin_ns": 0.5,
            "hold_margin_ns": None,
            "parasitic_basis": "placement",
        }
        for run in report["corner_runs"]
    )


@pytest.mark.parametrize("field", MARGIN_FIELDS)
def test_changed_margin_invalidates_resume_records(tmp_path, monkeypatch, field):
    (tmp_path / ".git").mkdir(exist_ok=True)
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        outputs={"dir": "artifacts"},
        constraints={**CLOCK, field: 0.2},
        target_stage="cts",
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    first = run_place_and_route(request_path)
    assert first["timing_repair"][field] == 0.2

    ran = _record_stage_runs(monkeypatch)
    reused = run_place_and_route(request_path, resume=True)
    assert reused["resume"]["resumed_stages"] == STAGES[:3]
    assert [s for s in ran if s in STAGES] == []

    ran.clear()
    path = Path(request_path)
    doc = json.loads(path.read_text())
    doc["constraints"][field] = 0.3
    path.write_text(json.dumps(doc))
    changed = run_place_and_route(request_path, resume=True)
    assert changed["resume"]["resumed_stages"] == []
    assert [s for s in ran if s in STAGES] == STAGES[:3]
    assert changed["timing_repair"][field] == 0.3


# --------------------------------------------------------------------------- #
# OpenROAD integration (skipped without openroad + a sky130A PDK_ROOT)
# --------------------------------------------------------------------------- #


@_LIVE_ONLY
def test_live_cts_run_accepts_repair_timing_margins(tmp_path, monkeypatch):
    monkeypatch.setenv("PDK", "sky130A")
    (tmp_path / "top.v").write_text(_feedback_netlist())
    request = _base_request(
        netlist="top.v",
        hdl_toplevel="top",
        target_stage="cts",
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 20,
            "setup_margin_ns": 0.2,
            "hold_margin_ns": 0.05,
        },
    )
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    report = run_place_and_route(str(path))
    assert report["status"] == "ok"
    assert report["timing_repair"] == {
        "setup_margin_ns": 0.2,
        "hold_margin_ns": 0.05,
        "parasitic_basis": "placement",
    }
    scripts = _scripts(tmp_path)
    assert _repair_timing_lines(scripts["pnr_top_place.tcl"]) == [
        "repair_timing -setup_margin 0.2 -hold_margin 0.05"
    ]
    assert _repair_timing_lines(scripts["pnr_top_cts.tcl"]) == [
        "repair_timing -setup_margin 0.2 -hold_margin 0.05",
        "repair_timing -hold -setup_margin 0.2 -hold_margin 0.05",
    ]
    assert all(entry["returncode"] == 0 for entry in report["engine_logs"])
