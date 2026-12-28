"""Issue #10034: ``constraints.generated_clocks`` in ``klt place-and-route``.

A divided clock driven by a register (a toggle flip-flop's Q) is declared the
way ``klt sta`` declares it; every session re-emits ``create_generated_clock``,
CTS builds the divider's net a real tree, and registers no clock reaches are
counted and warned about instead of reading as a clean sweep.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _sta_generated_clocks as sta_generated
from klayout_tools import place_and_route
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock import (
    _GENERATED_CLOCK_CHECK_BEGIN,
    _GENERATED_CLOCK_CHECK_END,
    ClockConstraints,
    generated_clock_link_error,
)
from klayout_tools.place_and_route_request import _validate_constraints
from klayout_tools.place_and_route_warnings import unclocked_registers_warning
from test_place_and_route import (
    _REAL_SKY130_PNR_VARIANT,
    _STAGE_METRICS,
    HAVE_OPENROAD,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
    _write_request,
)
from test_place_and_route_feedback import _pin_nets

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

DIVIDER = {"source": "clk", "pin": "div_ff/Q", "divide_by": 2}
ROOT = {"port": "clk", "period_ns": 1.1, "clocked_registers": 2}
MEASURED = {
    **DIVIDER,
    "index": 0,
    "name": "klt_gen_clk_0",
    "period_ns": 20,
    "clocked_registers": 4,
}
GEN_KEY = b"klt_gen_clk_0".hex()
SESSIONS = ("floorplan", "place", "cts", "route", "route_corners", "route_spef")
CREATED = (
    "create_generated_clock -name klt_gen_clk_0 -source $klt_gen_source_0 "
    "-divide_by 2 $klt_gen_pin_0"
)
UNRESOLVED = (
    f"{_GENERATED_CLOCK_CHECK_BEGIN}\n"
    "generated_clock\t0.pin\tdiv_ff/NOPE matches 0 linked pins\n"
    f"{_GENERATED_CLOCK_CHECK_END}\n"
)
UNRESOLVED_MESSAGE = (
    r"constraints\.generated_clocks\[0\]\.pin: div_ff/NOPE matches 0 linked pins"
)
FLAG = "in-flow constraints"


def _constraints(entries):
    return {"clock_port": "clk", "clock_period_ns": 10, "generated_clocks": entries}


def _clocks(constraints):
    return _validate_constraints(constraints)[0]


def _stage_metrics(unclocked: int | None) -> dict[str, dict]:
    measured = {f"clock__period_ns__{GEN_KEY}": 20, f"clock__registers__{GEN_KEY}": 4}
    if unclocked is not None:
        measured["timing__unclocked__registers"] = unclocked
    return {stage: {**values, **measured} for stage, values in _STAGE_METRICS.items()}


def _scripts(tmp_path) -> dict[str, str]:
    return {
        path.stem: path.read_text()
        for path in sorted((tmp_path / ".klt/place-and-route").glob("*.tcl"))
    }


def _setup(tmp_path, monkeypatch, constraints, *, unclocked=0):
    request = _setup_success_env(
        tmp_path, monkeypatch, constraints=constraints, post_route_spef=True
    )
    _stub_openroad_success_with_post_route_spef(
        monkeypatch, stage_metrics=_stage_metrics(unclocked)
    )
    _stub_run_extract_for_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return request


def _run(tmp_path, monkeypatch, constraints, *, unclocked=0):
    return run_place_and_route(
        _setup(tmp_path, monkeypatch, constraints, unclocked=unclocked)
    )


def _coverage(unclocked: int | None) -> dict:
    return {
        "unclocked_registers": unclocked,
        "corner_sweep_excludes_unclocked_registers": (
            None if unclocked is None else unclocked != 0
        ),
    }


# --------------------------------------------------------------------------- #
# Request validation: klt sta's shape and rules
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("entry", "diagnostic"),
    [
        ([], "object"),
        ({"source": "clk", "pin": "div_ff/Q"}, "exactly one"),
        (DIVIDER | {"edges": [1, 2, 3]}, "exactly one"),
        (DIVIDER | {"divide_by": 0}, "divide_by"),
        (DIVIDER | {"divide_by": 2.0}, "divide_by"),
        (DIVIDER | {"divide_by": True}, "divide_by"),
        ({"source": "clk", "pin": "div_ff/Q", "edges": [0, 2, 4]}, "edges"),
        ({"source": "clk", "pin": "div_ff/Q", "edges": [1, 3, 3]}, "edges"),
        ({"source": "clk", "pin": "div_ff/Q", "edges": [1, 3]}, "edges"),
        ({"source": "clk", "pin": "div_ff/Q", "edges": "1 3 5"}, "edges"),
        (DIVIDER | {"source": "aux"}, "source"),
        (DIVIDER | {"source": "klt_gen_clk_0"}, "source"),
        (DIVIDER | {"port": "clk_out"}, "klt sta only"),
        (DIVIDER | {"pin": ""}, "literal"),
        (DIVIDER | {"pin": "div*/Q"}, "literal"),
        (DIVIDER | {"pin": "-quiet"}, "literal"),
        (DIVIDER | {"pin": "div;$ff/Q"}, "literal"),
    ],
)
def test_invalid_entry_names_its_index_and_field(entry, diagnostic):
    with pytest.raises(
        PlaceAndRouteError, match=rf"generated_clocks\[0\].*{diagnostic}"
    ):
        _clocks(_constraints([entry]))


def test_invalid_array_duplicate_and_undeclared_source_clock():
    with pytest.raises(PlaceAndRouteError, match=r"generated_clocks\[1\].pin"):
        _clocks(_constraints([DIVIDER, DIVIDER]))
    with pytest.raises(PlaceAndRouteError, match="generated_clocks must be an array"):
        _clocks(_constraints(None))
    for constraints in ({"clock_period_ns": 10}, {}):
        constraints["generated_clocks"] = [DIVIDER]
        with pytest.raises(PlaceAndRouteError, match=r"generated_clocks\[0\].source"):
            _clocks(constraints)


def test_entries_are_validated_in_klt_sta_s_own_shape():
    constraints = {
        "clocks": [{"port": "clk", "period_ns": 10}, {"port": "aux", "period_ns": 12}],
        "generated_clocks": [
            DIVIDER,
            {"source": "aux", "pin": "divider[2]/Q", "edges": [1, 3, 5]},
        ],
    }
    clocks = _clocks(constraints)
    assert clocks.generated == tuple(
        sta_generated.validate(constraints, {"clk", "aux"})
    )
    assert [row["name"] for row in clocks.generated] == [
        "klt_gen_clk_0",
        "klt_gen_clk_1",
    ]
    for omitted in ({"clock_port": "clk", "clock_period_ns": 10}, _constraints([])):
        assert _clocks(omitted) == ClockConstraints("clk", 10.0)


def test_async_groups_are_emitted_after_all_their_generated_clocks():
    clocks = _clocks(
        {
            "clocks": [
                {"port": "clk", "period_ns": 10},
                {"port": "aux", "period_ns": 12},
            ],
            "clock_groups": [["clk"], ["aux"]],
            "generated_clocks": [
                DIVIDER,
                {**DIVIDER, "source": "aux", "pin": "aux_ff/Q"},
            ],
        }
    )
    lines = clocks.declaration_lines()
    groups = lines.index(
        "set_clock_groups -asynchronous -group [get_clocks [list clk klt_gen_clk_0]] "
        "-group [get_clocks [list aux klt_gen_clk_1]]"
    )
    assert (
        sum(line.startswith("create_generated_clock ") for line in lines[:groups]) == 2
    )


# --------------------------------------------------------------------------- #
# SDC emission and response inventory
# --------------------------------------------------------------------------- #


def test_every_session_emits_the_generated_clock(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, _constraints([DIVIDER]))
    scripts = _scripts(tmp_path)
    for session in SESSIONS:
        tcl = scripts[f"pnr_gcd_{session}"]
        created = tcl.index(CREATED)
        assert tcl.index("create_clock -name clk") < created
        assert tcl.index("get_pins -quiet [list div_ff/Q]") < created
    for stage in ("floorplan", "place", "cts", "route"):
        lines = scripts[f"pnr_gcd_{stage}"].splitlines()
        # The period is read after a timing update has computed it.
        reported = [
            i for i, line in enumerate(lines) if "report_worst_slack_metric" in line
        ]
        assert reported[0] < next(
            i for i, line in enumerate(lines) if "get_clocks klt_gen_clk_0" in line
        )
    assert report["generated_clocks"] == [MEASURED]
    assert report["clock_roots"] == [ROOT]
    assert report["timing_coverage"] == _coverage(0)
    for stage in report["stages"]:
        assert stage["generated_clocks"] == [MEASURED]
        assert stage["unclocked_registers"] == 0
    assert not any(FLAG in warning for warning in report["warnings"])


@pytest.mark.parametrize("entries", [None, []])
def test_omitted_or_empty_emits_nothing(tmp_path, monkeypatch, entries):
    constraints = {"clock_port": "clk", "clock_period_ns": 10}
    if entries is not None:
        constraints["generated_clocks"] = entries
    report = _run(tmp_path, monkeypatch, constraints)
    assert report["generated_clocks"] == []
    assert all("klt_gen" not in text for text in _scripts(tmp_path).values())


# --------------------------------------------------------------------------- #
# An unresolved target stops the session as a request error
# --------------------------------------------------------------------------- #


def test_link_error_names_the_entry():
    assert generated_clock_link_error("") is None
    empty = f"{_GENERATED_CLOCK_CHECK_BEGIN}\n{_GENERATED_CLOCK_CHECK_END}"
    assert generated_clock_link_error(empty) is None
    assert generated_clock_link_error(UNRESOLVED) == (
        "constraints.generated_clocks[0].pin: div_ff/NOPE matches 0 linked pins"
    )


@pytest.mark.parametrize("session", ["floorplan", "route_corners", "route_spef"])
def test_unresolved_pin_fails_the_request_in_every_session(
    tmp_path, monkeypatch, session
):
    request = _setup(tmp_path, monkeypatch, _constraints([DIVIDER]))
    stubbed = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[-1].endswith(f"_{session}.tcl"):
            return fake_completed(returncode=3, stdout=UNRESOLVED)
        return stubbed(cmd, **kwargs)

    patch_openroad_run(monkeypatch, fake_run)
    with pytest.raises(PlaceAndRouteError, match=UNRESOLVED_MESSAGE):
        run_place_and_route(request)


# --------------------------------------------------------------------------- #
# Registers no clock reaches
# --------------------------------------------------------------------------- #


def test_warning_carries_the_count_and_names_the_exclusion():
    (warning,) = unclocked_registers_warning(
        {"name": "route", "unclocked_registers": 4}
    )
    assert warning.startswith("4 registers reached the 'route' stage")
    assert "corner_sweep_excludes_unclocked_registers is true" in warning
    assert "constraints.generated_clocks" in warning
    (single,) = unclocked_registers_warning({"name": "cts", "unclocked_registers": 1})
    assert single.startswith("1 register reached the 'cts' stage")
    for unclocked in (0, None):
        assert (
            unclocked_registers_warning(
                {"name": "route", "unclocked_registers": unclocked}
            )
            == []
        )


@pytest.mark.parametrize("unclocked", [4, 0, None])
def test_response_states_whether_the_sweep_covers_every_register(
    tmp_path, monkeypatch, unclocked
):
    report = _run(
        tmp_path,
        monkeypatch,
        {"clock_port": "clk", "clock_period_ns": 10},
        unclocked=unclocked,
    )
    assert report["timing_coverage"] == _coverage(unclocked)
    flagged = [warning for warning in report["warnings"] if FLAG in warning]
    assert len(flagged) == (1 if unclocked else 0)
    if flagged:
        assert flagged[0].startswith("4 registers reached the 'route' stage")
    assert all(stage["unclocked_registers"] == unclocked for stage in report["stages"])


def test_unconstrained_run_counts_every_linked_register(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, {}, unclocked=3)
    assert report["timing_coverage"] == _coverage(3)
    scripts = _scripts(tmp_path)
    for stage in report["stages"]:
        assert stage["unclocked_registers"] == 3
        assert (
            "timing__unclocked__registers [llength [all_registers]]"
            in scripts[f"pnr_gcd_{stage['name']}"]
        )
    assert any(
        w.startswith("3 registers reached the 'route' stage")
        for w in report["warnings"]
    )


# --------------------------------------------------------------------------- #
# Live: a toggle flip-flop driving four registers on sky130_fd_sc_hd
# --------------------------------------------------------------------------- #


NETLIST = """module divider(input clk, input klt_gen_clk_0, input [2:0] data,
                   output base_q, output [3:0] slow_q);
  wire div_q;
  wire toggle;
  sky130_fd_sc_hd__inv_1 inv (.A(div_q), .Y(toggle));
  sky130_fd_sc_hd__dfxtp_1 div_ff (.CLK(clk), .D(toggle), .Q(div_q));
  sky130_fd_sc_hd__dfxtp_1 source_ff (.CLK(clk), .D(data[0]), .Q(base_q));
  sky130_fd_sc_hd__dfxtp_1 sink_ff0 (.CLK(div_q), .D(base_q), .Q(slow_q[0]));
  sky130_fd_sc_hd__dfxtp_1 sink_ff1 (.CLK(div_q), .D(data[1]), .Q(slow_q[1]));
  sky130_fd_sc_hd__dfxtp_1 sink_ff2 (.CLK(div_q), .D(data[2]), .Q(slow_q[2]));
  sky130_fd_sc_hd__dfxtp_1 sink_ff3 (.CLK(div_q), .D(klt_gen_clk_0), .Q(slow_q[3]));
endmodule
"""
LIVE_ROOT = {"port": "clk", "period_ns": 10, "clocked_registers": 2}
#: The generated tree's leaf nets (issue #10098), the registers behind them.
LEAVES = {"clknet_1_0__leaf_div_q", "clknet_1_1__leaf_div_q"}


@pytest.mark.parametrize("grouped", [False, True])
def test_generated_clock_inherits_its_sources_async_group(tmp_path, grouped):
    engine = shutil.which("openroad") if HAVE_OPENROAD else shutil.which("sta")
    if not engine or not _REAL_SKY130_PNR_VARIANT:
        pytest.skip("requires OpenSTA or OpenROAD and the sky130 PDK")
    root, variant = _REAL_SKY130_PNR_VARIANT
    library = Path(root, variant, "libs.ref/sky130_fd_sc_hd")
    # Give one divider-domain flop a path from clk and another a path from aux.
    netlist = NETLIST.replace("input clk,", "input clk, aux,")
    netlist = netlist.replace(".D(data[1])", ".D(aux_q)").replace(
        "wire toggle;",
        "wire toggle, aux_q;\n"
        "  sky130_fd_sc_hd__dfxtp_1 aux_ff (.CLK(aux), .D(data[1]), .Q(aux_q));",
    )
    (tmp_path / "divider.v").write_text(netlist)
    clocks = _clocks(
        {
            "clocks": [
                {"port": "clk", "period_ns": 10},
                {"port": "aux", "period_ns": 12},
            ],
            **({"clock_groups": [["clk"], ["aux"]]} if grouped else {}),
            "generated_clocks": [DIVIDER],
        }
    )
    lines = [
        "if {[llength [info commands read_lef]]} {",
        f"    read_lef {{{library}/techlef/sky130_fd_sc_hd__nom.tlef}}",
        f"    read_lef {{{library}/lef/sky130_fd_sc_hd.lef}}",
        "}",
        f"read_liberty {{{library}/lib/sky130_fd_sc_hd__tt_025C_1v80.lib}}",
        "read_verilog divider.v",
        "link_design divider",
        *clocks.declaration_lines(),
        "foreach {launch capture} {clk sink_ff0 aux sink_ff1} {",
        "    set paths [find_timing_paths -from [get_clocks $launch] "
        "-to [get_pins $capture/D]]",
        '    puts "paths from $launch: [llength $paths]"',
        "}",
    ]
    script = tmp_path / "paths.tcl"
    script.write_text("\n".join(lines))
    result = subprocess.run(
        [engine, "-exit", script],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "paths from clk: 1" in result.stdout
    assert f"paths from aux: {0 if grouped else 1}" in result.stdout


def _request(tmp_path, constraints: dict) -> str:
    return _write_request(
        tmp_path / "divider.json",
        {
            "netlist": "divider.v",
            "hdl_toplevel": "divider",
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "floorplan": {
                "method": "utilization",
                "utilization_pct": 40,
                "aspect_ratio": 1.0,
                "core_margin_um": 2.0,
                "site": "unithd",
            },
            "io": {"layer_h": "met3", "layer_v": "met2"},
            "constraints": constraints,
            "seed": 1,
            "target_stage": "cts",
        },
    )


@pytest.fixture
def divider(tmp_path, monkeypatch):
    if not HAVE_OPENROAD or _REAL_SKY130_PNR_VARIANT is None:
        pytest.skip("requires OpenROAD and the sky130 PDK")
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "divider.v").write_text(NETLIST)
    return tmp_path


def _cts_stdout(tmp_path, report: dict) -> str:
    (cts,) = [
        log for log in report["engine_logs"] if log["script_name"].endswith("_cts.tcl")
    ]
    logs = tmp_path / ".klt/place-and-route/openroad-logs" / cts["invocation_id"]
    return (logs / "stdout.log").read_text()


def _cts_def(tmp_path) -> str:
    return (tmp_path / ".klt/place-and-route/divider.cts.def").read_text()


def test_live_divider_domain_gets_a_clock_tree_and_timing(divider):
    report = run_place_and_route(_request(divider, _constraints([DIVIDER])))
    assert report["clock_roots"] == [LIVE_ROOT]
    assert report["generated_clocks"] == [MEASURED]
    assert report["timing_coverage"] == _coverage(0)
    stdout = _cts_stdout(divider, report)
    assert "user-specified clock roots: clk div_q" in stdout
    assert 'Clock net "div_q" has 4 sinks' in stdout
    assert "clkbuf_0_div_q" in _cts_def(divider)
    assert not any(FLAG in warning for warning in report["warnings"])
    # Issue #10098: the feedback inverter input stays on the divider's Q net
    # before and after CTS; only the registers sit behind the tree.
    placed = _pin_nets((divider / ".klt/place-and-route/divider.place.def").read_text())
    treed = _pin_nets(_cts_def(divider))
    assert placed["inv A"] == treed["inv A"] == treed["clkbuf_0_div_q A"] == "div_q"
    assert {treed[f"sink_ff{i} CLK"] for i in range(4)} == LEAVES
    (path,) = [s for s in report["stages"] if s["name"] == "cts"][0]["feedback_paths"]
    assert (path["clock"], path["off_tree_pins"]) == ("klt_gen_clk_0", ["inv/A"])
    assert (path["from_pin"], path["to_pin"]) == ("div_ff/Q", "div_ff/D")
    assert min(v for k, v in path.items() if k.startswith("setup_slack")) > 0
    assert (
        any("own feedback path" in w for w in report["warnings"])
        == path["cts_changed_slack"]
    )


def test_live_undeclared_divider_is_counted_and_warned(divider):
    report = run_place_and_route(
        _request(divider, {"clock_port": "clk", "clock_period_ns": 10})
    )
    assert report["generated_clocks"] == []
    assert report["timing_coverage"] == _coverage(4)
    flagged = [warning for warning in report["warnings"] if FLAG in warning]
    assert len(flagged) == 1 and flagged[0].startswith("4 registers reached")
    assert "clkbuf_0_div_q" not in _cts_def(divider)
    assert 'Clock net "div_q"' not in _cts_stdout(divider, report)


def test_live_unresolved_pin_names_the_entry(divider):
    request = _request(divider, _constraints([DIVIDER | {"pin": "div_ff/Q_NOPE"}]))
    with pytest.raises(
        PlaceAndRouteError, match=r"generated_clocks\[0\]\.pin: div_ff/Q_NOPE matches 0"
    ):
        run_place_and_route(request)
