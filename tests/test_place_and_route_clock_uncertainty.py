"""Issue #12204: ``constraints.clock_uncertainty_ns`` for ``klt
place-and-route``, in ``klt sta``'s shape. It reaches every session that
declares the clocks, is echoed as ``klt sta``'s ``clock_uncertainty`` block,
and is kept out of written timing models."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from helpers.place_and_route_macro_view_fakes import (
    CORNERS,
    SWEEP,
    _setup,
    _stage_dir,
)
from klayout_tools._sta_clock_uncertainty import validate_clock_uncertainty
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_clock_request import validate_clock_constraints
from klayout_tools.place_and_route_eco_script import (
    after_script_lines,
    repair_script_lines,
)
from klayout_tools.post_route_sta_errors import PostRouteStaError
from test_place_and_route import (
    _make_pdk_install,
    _script_lines,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)
from test_place_and_route_eco import _session
from test_post_route_sta import _LIVE_ONLY
from test_sta_multicycle_run import _feedback_netlist

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CLOCK = {"clock_port": "clk", "clock_period_ns": 2}
FIELD = "clock_uncertainty_ns"


def _set_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("set_clock_uncertainty")]


def _expected(setup, hold, *clocks) -> list[str]:
    return [
        f"set_clock_uncertainty -{side} {value} [get_clocks {clock}]"
        for clock in clocks
        for side, value in (("setup", setup), ("hold", hold))
        if value is not None
    ]


def _scripts(tmp_path) -> dict[str, list[str]]:
    directory = tmp_path / ".klt" / "place-and-route"
    return {
        path.name: _script_lines(str(path)) for path in sorted(directory.glob("*.tcl"))
    }


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("value", "setup", "hold"),
    [
        (0, 0.0, 0.0),
        (0.25, 0.25, 0.25),
        ({"setup_ns": 0.2}, 0.2, None),
        ({"hold_ns": 0.1}, None, 0.1),
        ({"setup_ns": 0.2, "hold_ns": 0.1}, 0.2, 0.1),
        ({"setup_ns": None, "hold_ns": 0.1}, None, 0.1),
    ],
)
def test_accepts_the_shapes_klt_sta_accepts(value, setup, hold):
    clocks = validate_clock_constraints({**CLOCK, FIELD: value})
    assert clocks.uncertainty == {"setup_ns": setup, "hold_ns": hold}
    assert clocks.uncertainty == validate_clock_uncertainty({FIELD: value})
    assert _set_lines(clocks.declaration_lines()) == _expected(setup, hold, "clk")


@pytest.mark.parametrize(
    "value",
    [
        -0.1,
        True,
        math.nan,
        math.inf,
        10**400,
        "0.5",
        [0.5],
        {},
        {"setup": 0.1},
        {"setup_ns": -1},
        {"hold_ns": "0.1"},
    ],
)
def test_rejects_what_klt_sta_rejects_naming_the_request_field(value):
    with pytest.raises(PostRouteStaError) as sta:
        validate_clock_uncertainty({FIELD: value})
    with pytest.raises(PlaceAndRouteError) as pnr:
        validate_clock_constraints({**CLOCK, FIELD: value})
    assert str(pnr.value) == f"request.{sta.value}"
    assert str(pnr.value).startswith(f"request.constraints.{FIELD}")


def test_requires_a_clock():
    with pytest.raises(PlaceAndRouteError, match=f"{FIELD} requires"):
        validate_clock_constraints({FIELD: 0.1})


def test_omitted_and_null_add_no_line():
    plain = validate_clock_constraints(CLOCK)
    assert validate_clock_constraints({**CLOCK, FIELD: None}) == plain
    assert plain.uncertainty is None
    assert _set_lines(plain.declaration_lines()) == []
    assert plain.uncertainty_response() == {}
    assert not plain.taints_timing_models


# --------------------------------------------------------------------------- #
# Which clocks
# --------------------------------------------------------------------------- #


def test_covers_root_and_generated_clocks_like_klt_sta():
    clocks = validate_clock_constraints(
        {
            "clocks": [
                {"port": "clk", "period_ns": 2},
                {"port": "clk_b", "period_ns": 3},
            ],
            "generated_clocks": [
                {"name": "div", "source": "clk", "pin": "u_div/Q", "divide_by": 2}
            ],
            FIELD: {"setup_ns": 0.2, "hold_ns": 0.1},
        }
    )
    lines = clocks.declaration_lines()
    assert _set_lines(lines) == _expected(0.2, 0.1, "clk", "clk_b", "div")
    # After every clock exists.
    last_clock = max(
        i for i, line in enumerate(lines) if "create_generated_clock" in line
    )
    assert lines.index(_set_lines(lines)[0]) > last_clock
    assert clocks.uncertainty_response() == {
        "clock_uncertainty": {
            "applied": True,
            "setup_ns": 0.2,
            "hold_ns": 0.1,
            "clocks": ["clk", "clk_b", "div"],
        }
    }


def test_covers_the_virtual_clock():
    clocks = validate_clock_constraints({"clock_period_ns": 2, FIELD: 0.2})
    lines = clocks.declaration_lines()
    assert lines[-3].startswith("create_clock ")
    assert lines[-2:] == _expected(0.2, 0.2, "klt_virtual_clk")
    assert clocks.uncertainty_response()["clock_uncertainty"]["clocks"] == [
        "klt_virtual_clk"
    ]


def test_survives_the_propagated_clock_mode():
    clocks = validate_clock_constraints({**CLOCK, FIELD: 0.2})
    timed = clocks.timed_after([{"clock_mode": "propagated"}])
    assert timed.uncertainty == clocks.uncertainty
    assert "set_propagated_clock [all_clocks]" in timed.declaration_lines()


def test_timing_model_clocks_drop_only_the_uncertainty():
    clocks = validate_clock_constraints({**CLOCK, FIELD: 0.2})
    assert clocks.for_timing_model() == ClockConstraints("clk", 2.0)


# --------------------------------------------------------------------------- #
# Every session, and the response
# --------------------------------------------------------------------------- #


def _full_run(tmp_path, monkeypatch, constraints):
    _make_pdk_install(tmp_path / "install", "sky130A", corner="ss_100C_1v60")
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=constraints, post_route_spef=True
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)
    return run_place_and_route(request_path)


def test_every_session_declares_it_and_nothing_else_changes(tmp_path, monkeypatch):
    plain = _full_run(tmp_path, monkeypatch, CLOCK)
    before = _scripts(tmp_path)
    assert "clock_uncertainty" not in plain
    assert not any(_set_lines(lines) for lines in before.values())

    constraints = {**CLOCK, FIELD: {"setup_ns": 0.2, "hold_ns": 0.1}}
    report = _full_run(tmp_path, monkeypatch, constraints)
    after = _scripts(tmp_path)

    # The four stages, the combined sweep, one per swept corner, `spef_sta`.
    assert len(after) == 8
    assert after.keys() == before.keys()
    added = _expected(0.2, 0.1, "clk")
    for name, lines in after.items():
        assert _set_lines(lines) == added, name
        assert [line for line in lines if line not in added] == before[name], name
    assert report["clock_uncertainty"] == {
        "applied": True,
        "setup_ns": 0.2,
        "hold_ns": 0.1,
        "clocks": ["clk"],
    }
    assert set(report) == set(plain) | {"clock_uncertainty"}


def test_both_eco_sessions_declare_it(tmp_path, monkeypatch):
    session = _session(tmp_path, monkeypatch)
    assert _set_lines(repair_script_lines(session)) == []

    with_field = tmp_path / "with"
    with_field.mkdir()
    request_path = _setup_success_env(
        with_field,
        monkeypatch,
        hdl_toplevel="top",
        constraints={**CLOCK, FIELD: 0.2},
    )
    from klayout_tools.place_and_route_eco_request import resolve_fields

    fields = resolve_fields(
        json.loads(Path(request_path).read_text()),
        str(with_field),
        pdk_variant=None,
        pdk_root=str(with_field / "install"),
    )
    session = _session(tmp_path, monkeypatch, odb="top_route.odb")
    session = type(session)(**{**vars(session), "clocks": fields.clocks})
    added = _expected(0.2, 0.2, "clk")
    assert _set_lines(repair_script_lines(session)) == added
    assert _set_lines(after_script_lines(session)) == added


# --------------------------------------------------------------------------- #
# Timing models carry none
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("post_route_spef", [False, True])
def test_no_timing_model_is_written_under_uncertainty(
    tmp_path, monkeypatch, post_route_spef
):
    """A parent applies its own uncertainty to the clock it drives the block
    with, so no session that writes a model may declare the block's."""
    request_path, calls = _setup(
        tmp_path,
        monkeypatch,
        macro_views=True,
        post_route_spef=post_route_spef,
        pdk=SWEEP,
        constraints={**CLOCK, FIELD: 0.2},
    )

    report = run_place_and_route(request_path)

    writers = [script for script, command in calls if command == "write_timing_model"]
    # The `pdk.corner` model has a session of its own, plus one per corner.
    assert len(writers) == 1 + len(CORNERS)
    assert "pnr_gcd_timing_@lib.tcl" in writers
    for script in writers:
        lines = (_stage_dir(tmp_path) / script).read_text().splitlines()
        assert any(line.startswith("create_clock ") for line in lines), script
        assert _set_lines(lines) == [], script
    # While the sessions that report timing still declare it.
    route = (_stage_dir(tmp_path) / "pnr_gcd_route.tcl").read_text().splitlines()
    assert _set_lines(route) == _expected(0.2, 0.2, "clk")
    assert report["macro_views"]["lib"]["liberty_check"]["status"] == "pass"


# --------------------------------------------------------------------------- #
# OpenROAD integration (skipped without openroad + a sky130A PDK_ROOT)
# --------------------------------------------------------------------------- #


def _live_run(directory, constraints, **extra):
    directory.mkdir()
    (directory / "top.v").write_text(_feedback_netlist())
    request = {
        "engine": "openroad",
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "utilization",
            "utilization_pct": 30,
            "core_margin_um": 2.0,
            "site": "unithd",
        },
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "constraints": constraints,
        "seed": 1,
        "target_stage": "place",
        **extra,
    }
    path = directory / "request.json"
    path.write_text(json.dumps(request))
    return run_place_and_route(str(path))


@_LIVE_ONLY
def test_live_slack_moves_by_the_declared_uncertainty(tmp_path, monkeypatch):
    """Resizing off, so the two runs time one identical design."""
    monkeypatch.setenv("PDK", "sky130A")
    clock = {"clock_port": "clk", "clock_period_ns": 20, "input_delay_ns": 1}
    switches = {"resizer_repair": False, "timing_driven_placement": False}
    plain = _live_run(tmp_path / "plain", clock, **switches)
    uncertain = _live_run(
        tmp_path / "uncertain",
        {**clock, FIELD: {"setup_ns": 0.3, "hold_ns": 0.1}},
        **switches,
    )

    before, after = plain["stages"][-1], uncertain["stages"][-1]
    assert after["worst_slack_ns"] == pytest.approx(
        before["worst_slack_ns"] - 0.3, abs=1e-4
    )
    assert after["nominal_hold_slack_ns"] == pytest.approx(
        before["nominal_hold_slack_ns"] - 0.1, abs=1e-4
    )
