"""Issue #11785: the ``klt place-and-route`` sessions the boundary data
constraints reach, run with a stubbed engine.

Every session that times or repairs applies them after it links or reloads the
design, no timing model is written under them, and a request without them
generates the previous Tcl. The request rules and the emitted Tcl itself are in
``test_place_and_route_boundary.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.place_and_route_boundary import (
    BUF,
    CLOCKS,
    FIELDS,
    MIXED,
    _clocks,
)
from helpers.place_and_route_macro_view_fakes import _setup as _view_setup
from helpers.place_and_route_macro_view_fakes import _stub_view_writers
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_eco_edits import parse_eco_request
from klayout_tools.place_and_route_eco_request import (
    build_session,
    resolve_fields,
    resolve_liberty,
)
from klayout_tools.place_and_route_eco_script import repair_script_lines
from klayout_tools.post_route_sta_io_constraints import (
    _PORT_CHECK_BEGIN,
    _PORT_CHECK_END,
)
from test_place_and_route import (
    _STAGE_METRICS,
    _make_pdk_install,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

BOUNDARY_PREFIXES = ("set_input_transition ", "set_driving_cell ", "set_load ")
#: The commands that place, repair, time or characterise a design.
USES = (
    "initialize_floorplan",
    "global_placement",
    "detailed_placement",
    "clock_tree_synthesis",
    "repair_design",
    "repair_timing",
    "repair_clock_nets",
    "estimate_parasitics",
    "global_route",
    "detailed_route",
    "report_worst_slack",
    "report_tns",
    "report_checks",
    "read_spef",
    "write_timing_model",
)


# --------------------------------------------------------------------------- #
# Every session
# --------------------------------------------------------------------------- #

CORNERS = ["ss_100C_1v60", "tt_025C_1v80"]
TIMING_SESSIONS = (
    "floorplan",
    "place",
    "cts",
    "route",
    "route_corners",
    *(f"route_corner_{corner}" for corner in CORNERS),
    "route_spef",
)
#: ``pdk.corner``'s model, then one per swept corner.
MODEL_SESSIONS = ("timing_@lib", *(f"timing_{corner}" for corner in CORNERS))


def _setup(tmp_path, monkeypatch, constraints) -> str:
    """A stubbed-engine run through ``route`` with a two-corner sweep, the SPEF
    pass and both kinds of timing model, so it writes every timing session."""
    request = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=constraints,
        post_route_spef=True,
        macro_views=True,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": CORNERS,
        },
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner="ss_100C_1v60")
    measured = {
        "clock__period_ns__636c6b5f736c6f77": 40,
        "clock__registers__636c6b5f736c6f77": 1,
        "clock__period_ns__636c6b5f66617374": 10,
        "clock__registers__636c6b5f66617374": 1,
    }
    _stub_openroad_success_with_post_route_spef(
        monkeypatch,
        stage_metrics={s: {**m, **measured} for s, m in _STAGE_METRICS.items()},
    )
    _stub_run_extract_for_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_view_writers(monkeypatch)
    return request


def _scripts(tmp_path) -> dict[str, list[str]]:
    directory = tmp_path / ".klt/place-and-route"
    return {
        path.stem.removeprefix("pnr_gcd_"): path.read_text().splitlines()
        for path in directory.glob("*.tcl")
    }


def test_every_session_applies_them_before_it_places_repairs_or_times(
    tmp_path, monkeypatch
):
    report = run_place_and_route(_setup(tmp_path, monkeypatch, MIXED))
    clocks = _clocks(MIXED)
    # From the first default to the last mapped load: the whole block.
    block = clocks.delay_lines(1.0, 2.0)
    block = block[block.index("set_input_transition " + _port("rst_n", 0.0)) :]
    assert sum(line.lstrip().startswith(BOUNDARY_PREFIXES) for line in block) == 5

    scripts = _scripts(tmp_path)
    assert set(scripts) == set(TIMING_SESSIONS) | set(MODEL_SESSIONS)
    for name in TIMING_SESSIONS:
        lines = scripts[name]
        start = lines.index(block[0])
        assert lines[start : start + len(block)] == block, name
        commands = [
            i
            for i, line in enumerate(lines)
            if line.lstrip().startswith(BOUNDARY_PREFIXES)
        ]
        assert len(commands) == 5, name
        load = next(
            i
            for i, line in enumerate(lines)
            if line.startswith(("link_design ", "read_db "))
        )
        check = lines.index(f'puts "{_PORT_CHECK_BEGIN}"')
        assert load < check < commands[0], name
        first_use = next(
            (i for i, line in enumerate(lines) if line.startswith(USES)), len(lines)
        )
        assert commands[-1] < first_use, name
    # The stages that repair really do so after the constraints.
    assert any(line.startswith("repair_design") for line in scripts["place"])
    assert any(line.startswith("repair_timing") for line in scripts["cts"])

    assert {key: report[key] for key in FIELDS if key in report} == clocks.boundary


def _port(name: str, value: float) -> str:
    return f"{value!r} [dict get $klt_ports_by_name {name}]"


def _writes_model(lines: list[str]) -> bool:
    return any(line.startswith("write_timing_model ") for line in lines)


def test_no_timing_model_is_written_by_a_session_that_applies_them(
    tmp_path, monkeypatch
):
    """``write_timing_model`` bakes a boundary load or driver into the arcs, so
    the ``pdk.corner`` model moves to a session of its own."""
    report = run_place_and_route(_setup(tmp_path, monkeypatch, MIXED))
    scripts = _scripts(tmp_path)
    for name in TIMING_SESSIONS:
        assert not _writes_model(scripts[name]), name
    for name in MODEL_SESSIONS:
        assert _writes_model(scripts[name]), name
        assert not any(
            line.lstrip().startswith(BOUNDARY_PREFIXES) for line in scripts[name]
        ), name
    lib = scripts["timing_@lib"]
    assert any(line.startswith("read_spef ") for line in lib)
    assert lib[-1].startswith("write_timing_model -library_name gcd.timing ")
    assert report["macro_views"]["lib"]["path"].endswith("gcd.timing.lib")


def test_resume_rewrites_the_clean_run_corner_model_from_the_estimate(
    tmp_path, monkeypatch
):
    """Without the SPEF pass the clean session writes the estimate ``lib`` is
    published from, so no stage record depends on it."""
    constraints = {"clock_port": "clk", "clock_period_ns": 1.1, "output_load_pf": 0.1}
    request, calls = _view_setup(
        tmp_path, monkeypatch, macro_views=True, constraints=constraints
    )
    first = run_place_and_route(request)
    assert ("pnr_gcd_timing_@lib.tcl", "write_timing_model") in calls
    assert ("pnr_gcd_route.tcl", "write_timing_model") not in calls

    calls.clear()
    second = run_place_and_route(request, resume=True)

    assert "route" in second["resume"]["resumed_stages"]
    assert ("pnr_gcd_timing_@lib.tcl", "write_timing_model") in calls
    assert second["macro_views"]["lib"] == first["macro_views"]["lib"]
    assert second["macro_views"]["parasitics_source"] == "global_routing_estimate"


@pytest.mark.parametrize("post_route_spef", [False, True], ids=["estimate", "spef"])
def test_resume_never_publishes_an_earlier_clean_run_corner_model(
    tmp_path, monkeypatch, post_route_spef
):
    """``--resume`` reuses ``route``, so an earlier run's model is still on
    disk; a clean session that writes nothing must not publish it."""
    constraints = {"clock_port": "clk", "clock_period_ns": 1.1, "output_load_pf": 0.1}
    request, _ = _view_setup(
        tmp_path,
        monkeypatch,
        macro_views=True,
        constraints=constraints,
        post_route_spef=post_route_spef,
    )
    run_place_and_route(request)
    stubbed = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[-1].endswith("_timing_@lib.tcl"):
            return fake_completed(returncode=0)
        return stubbed(cmd, **kwargs)

    patch_openroad_run(monkeypatch, fake_run)
    with pytest.raises(PlaceAndRouteError, match="wrote no file at .*timing"):
        run_place_and_route(request, resume=True)


def test_the_clean_run_corner_script_name_encodes_tcl_metacharacters(
    tmp_path, monkeypatch
):
    """OpenROAD splices its script argument into Tcl source, so a Yosys
    ``$paramod`` top must not reach the model session's file name as spelled
    (issue #11679)."""
    constraints = {"clock_port": "clk", "clock_period_ns": 1.1, "output_load_pf": 0.1}
    request, calls = _view_setup(
        tmp_path,
        monkeypatch,
        hdl_toplevel="gcd$x",
        macro_views=True,
        constraints=constraints,
    )

    run_place_and_route(request)

    assert ("pnr_gcd%24x_timing_@lib.tcl", "write_timing_model") in calls


def test_omitting_the_fields_leaves_scripts_and_response_as_before(
    tmp_path, monkeypatch
):
    base = {key: value for key, value in MIXED.items() if key not in FIELDS}
    empty = {"input_transitions": {}, "driving_cells": {}, "output_load_pf": None}
    before = run_place_and_route(_setup(tmp_path, monkeypatch, base))
    scripts = _scripts(tmp_path)
    after = run_place_and_route(_setup(tmp_path, monkeypatch, {**base, **empty}))
    assert _scripts(tmp_path) == scripts
    for name, lines in scripts.items():
        assert not any(line.lstrip().startswith(BOUNDARY_PREFIXES) for line in lines), (
            name
        )
    assert not set(FIELDS) & (set(before) | set(after))


@pytest.mark.parametrize(
    ("constraints", "row", "message"),
    [
        (
            {"driving_cells": {"nope": BUF}},
            "driving_cell\tnope\tnot_found",
            r"constraints\.driving_cells\['nope'\]: no port",
        ),
        (
            {"output_loads": {"rst_n": 0.1}},
            "output_load\trst_n\tdirection_input",
            r"constraints\.output_loads\['rst_n'\]: port direction is 'input'",
        ),
    ],
)
def test_a_bad_mapped_port_fails_in_floorplan_before_any_optimization(
    tmp_path, monkeypatch, constraints, row, message
):
    request = _setup(tmp_path, monkeypatch, {"clocks": CLOCKS, **constraints})
    stubbed = place_and_route.subprocess.run
    stopped = f"{_PORT_CHECK_BEGIN}\n{row}\n{_PORT_CHECK_END}\n"

    def fake_run(cmd, **kwargs):
        if cmd[-1].endswith("_floorplan.tcl"):
            return fake_completed(returncode=3, stdout=stopped)
        return stubbed(cmd, **kwargs)

    patch_openroad_run(monkeypatch, fake_run)
    with pytest.raises(PlaceAndRouteError, match=message):
        run_place_and_route(request)
    assert set(_scripts(tmp_path)) == {"floorplan"}


def test_the_eco_sessions_resolve_them_as_a_stage_does(tmp_path, monkeypatch):
    """``--eco`` takes the run's own ``constraints`` block, so it measures the
    repair under the same boundary."""
    request_path = _setup_success_env(
        tmp_path, monkeypatch, hdl_toplevel="top", constraints=MIXED
    )
    install = str(tmp_path / "install")
    fields = resolve_fields(
        json.loads(Path(request_path).read_text()),
        str(tmp_path),
        pdk_variant=None,
        pdk_root=install,
    )
    liberty, corner, pdk_info = resolve_liberty(
        fields, pdk_variant=None, pdk_root=install
    )
    (tmp_path / "top.odb").write_bytes(b"odb")
    edit = {"op": "resize", "instance": "_1_", "cell": "lib__buf_2"}
    session = build_session(
        parse_eco_request({"odb": "top.odb", "edits": [edit]}, str(tmp_path)),
        fields,
        liberty_path=liberty,
        corner=corner,
        pdk_info=pdk_info,
        tech_lef="tech.lef",
        cell_lef="cell.lef",
        output_dir=str(tmp_path / "artifacts"),
    )

    text = "\n".join(repair_script_lines(session))

    assert "\n".join(_clocks(MIXED).delay_lines(1.0, 2.0)) in text
    assert "set_load 0.2 [dict get $klt_ports_by_name q]" in text
