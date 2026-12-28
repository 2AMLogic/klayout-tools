"""Issue #10098: a generated clock's own feedback path through CTS.

The ``cts`` stage keeps a toggle flip-flop's feedback gate off its clock
tree, brackets the tree with the slack of that path, repairs setup once the
tree exists and reports the residual. Script-text, stdout-parser, warning
and response tests with controlled timing inputs; the live connectivity
check on sky130 is in ``test_place_and_route_generated_clocks``.
"""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_feedback import (
    FEEDBACK_BEGIN,
    FEEDBACK_END,
    FEEDBACK_SLACK_CHANGE_NS,
    parse_feedback_paths,
)
from klayout_tools.place_and_route_request import _validate_constraints
from klayout_tools.place_and_route_timing_repair import TimingRepairMargins
from klayout_tools.place_and_route_unconstrained import cts_stage_lines
from klayout_tools.place_and_route_warnings import feedback_path_warnings
from test_place_and_route import (
    _STAGE_METRICS,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)
from test_place_and_route_resume import STAGES

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

DIVIDER = {"source": "clk", "pin": "div_ff/Q", "divide_by": 2}
ROOT_ONLY = {"clock_port": "clk", "clock_period_ns": 10}
FLAG = "own feedback path"
GEN_KEY = b"klt_gen_clk_0".hex()
ROW = "klt_gen_clk_0\tdiv_ff/Q\tdiv_ff/D\t9.514419\t9.545728\t-0.465\tinv/A"
BLOCK = f"{FEEDBACK_BEGIN}\n{ROW}\n{FEEDBACK_END}"
PATH = {
    "clock": "klt_gen_clk_0",
    "from_pin": "div_ff/Q",
    "to_pin": "div_ff/D",
    "off_tree_pins": ["inv/A"],
    "setup_slack_before_cts_ns": 9.514419,
    "setup_slack_after_cts_ns": 9.545728,
    "setup_slack_after_repair_ns": -0.465,
    "cts_changed_slack": True,
}


def _constraints(entries) -> dict:
    return {"clock_port": "clk", "clock_period_ns": 10, "generated_clocks": entries}


def _clocks(constraints) -> ClockConstraints:
    return _validate_constraints(constraints)[0]


def _stage_metrics() -> dict[str, dict]:
    """The stubbed engine's inventory with the divider's generated clock."""
    measured = {f"clock__period_ns__{GEN_KEY}": 20, f"clock__registers__{GEN_KEY}": 4}
    return {stage: {**values, **measured} for stage, values in _STAGE_METRICS.items()}


def _block(*rows: str) -> str:
    return f"{FEEDBACK_BEGIN}\n" + "".join(f"{row}\n" for row in rows) + FEEDBACK_END


def _warn(paths) -> list[str]:
    return feedback_path_warnings({"name": "cts", "feedback_paths": paths})


def _path(**overrides):
    """``PATH`` repaired clean, unless an override says otherwise."""
    return {**PATH, "setup_slack_after_repair_ns": 9.545728, **overrides}


# --------------------------------------------------------------------------- #
# Generated Tcl
# --------------------------------------------------------------------------- #


def _cts(constraints, margins=None, unconstrained=False):
    return cts_stage_lines(
        unconstrained, "buf", _clocks(constraints), [], "/out", "top", margins
    )


def _tree(lines: list[str]) -> int:
    """The index of the ``clock_tree_synthesis`` line, net filter or not."""
    return next(
        i for i, line in enumerate(lines) if line.startswith("clock_tree_synthesis")
    )


def _after(lines: list[str], previous: int, line: str) -> int:
    """The index of ``line``'s first occurrence after index ``previous``."""
    return lines.index(line, previous)


def _pin_nets(def_text: str) -> dict[str, str]:
    """``{"<component> <pin>": net}`` for every NETS-section connection of a
    DEF -- OpenROAD's own ``- <net> ( <inst> <pin> ) ... + USE`` rows."""
    return {
        f"{component} {pin}": net
        for net, pins in re.findall(r"^ {4}- (\S+) (.*) \+ USE", def_text, re.M)
        for component, pin in re.findall(r"\( (\S+) (\S+) \)", pins)
    }


def test_generated_clock_feedback_load_leaves_the_net_around_the_tree():
    lines = _cts(_constraints([DIVIDER]))
    # The rule: a non-clock input on the root net with a timed path back
    # into the divider's own inputs.
    detect = (
        "        foreach load [get_pins -of_objects [get_nets -of_objects $pin] "
        "-filter {direction == input && is_clock == 0}] {"
    )
    assert lines[lines.index(detect) + 1] == (
        "            if {[llength [find_timing_paths -through $load -to $inputs "
        "-group_path_count 1]] > 0} {"
    )
    assert (
        "        set inputs [get_pins -of_objects [get_cells -of_objects $pin] "
        "-filter {direction == input}]" in lines
    )
    # The OpenDB terminal of the STA pin, not an escaped-name lookup.
    assert "    if {[catch {sta::sta_to_db_pin $pin} iterm]} { return [list] }" in lines
    measure = lines.index(
        "        lappend klt_feedback_before [klt_feedback_slack $pin $inputs]"
    )
    detach = lines.index("            lappend detached {*}$pair")
    tree = _tree(lines)
    reconnect = lines.index(
        "        foreach {iterm net} $detached { $iterm connect $net }"
    )
    parasitics = _after(lines, tree, "estimate_parasitics -placement")
    after = lines.index(
        "        lappend klt_feedback_after [klt_feedback_slack $pin $inputs]"
    )
    setup = _after(lines, tree, "repair_timing")
    hold = _after(lines, tree, "repair_timing -hold")
    # Measured with the load attached, detached, treed, reconnected before
    # the estimate the repairs time against, measured again, then repaired.
    assert measure < detach < tree < reconnect < parasitics < after < setup < hold
    # The residual is measured after both repairs.
    assert hold < lines.index(f'puts "{FEEDBACK_BEGIN}"')
    assert lines.index(f'puts "{FEEDBACK_END}"') < lines.index("detailed_placement")
    # Both tree-side measurements run under propagated clocks: CTS switches
    # to them, and an ideal clock leaves the divider's CLK->Q arc out; the
    # repairs run in that mode too (issue #10707).
    propagated = [
        i
        for i, line in enumerate(lines)
        if line.strip() == "set_propagated_clock [all_clocks]"
    ]
    assert len(propagated) == 3
    assert propagated[0] < measure < tree < reconnect < parasitics < propagated[1]
    assert after < propagated[2] < setup < hold


def test_post_cts_setup_repair_sits_between_the_tree_and_the_hold_repair():
    lines = _cts(ROOT_ONLY)
    assert not any("klt_feedback" in line or "FEEDBACK" in line for line in lines)
    tree = _tree(lines)
    parasitics = _after(lines, tree, "estimate_parasitics -placement")
    assert (
        parasitics < lines.index("repair_timing") < lines.index("repair_timing -hold")
    )
    assert lines.index("repair_timing -hold") < lines.index("detailed_placement")
    margins = _cts(
        _constraints([DIVIDER]), TimingRepairMargins(setup_ns=0.5, hold_ns=0.1)
    )
    tree = _tree(margins)
    setup_at = _after(margins, tree, "repair_timing -setup_margin 0.5 -hold_margin 0.1")
    hold_at = _after(
        margins, tree, "repair_timing -hold -setup_margin 0.5 -hold_margin 0.1"
    )
    assert setup_at < hold_at
    unconstrained = _cts(_constraints([DIVIDER]), unconstrained=True)
    assert "repair_timing" not in "\n".join(unconstrained).replace(
        "skipping clock_tree_synthesis and repair_timing -hold", ""
    )
    assert "klt_feedback" not in "\n".join(unconstrained)


# --------------------------------------------------------------------------- #
# The generated Tcl against a faked engine (tclsh)
# --------------------------------------------------------------------------- #

#: A faked OpenSTA/OpenDB surface for the ``cts`` script: one divider
#: (``div_ff``) whose Q net ``div_q`` carries the register clock pins and
#: the feedback inverter input ``inv/A``. Every step appends an event to
#: stderr; the feedback path's slack follows the phase the script is in.
FAKE_ENGINE = """\
namespace eval ord {proc get_db_block {} {return block}}
namespace eval sta {}
proc block {op name} {return root}
proc root {op} {return clk}
proc clk {op} {return clk}
set phase before
set propagated 0
set tree 1
proc note {event} {puts stderr $event}
proc all_clocks {} {return {clk klt_gen_clk_0}}
proc all_registers {args} {return ff}
proc get_name {clk} {return $clk}
proc get_clocks {name} {return $name}
proc get_property {obj prop} {
    if {$prop eq "sources"} {return {div_ff/Q}}
    if {$prop eq "is_propagated"} {return $::propagated}
    return [dict get $obj slack]
}
proc get_cells {flag pin} {return div_ff}
proc get_nets {flag pin} {return div_q}
proc get_full_name {obj} {return $obj}
proc get_pins {args} {
    set obj [lindex $args [expr {[lsearch $args -of_objects] + 1}]]
    set filter [lindex $args [expr {[lsearch $args -filter] + 1}]]
    if {$obj eq "div_ff"} {return {div_ff/CLK div_ff/D}}
    if {[string match "*is_clock == 0*" $filter]} {return inv/A}
    return {sink_ff0/CLK sink_ff1/CLK inv/A}
}
proc find_timing_paths {args} {
    set to [lindex $args [expr {[lsearch $args -to] + 1}]]
    if {[lsearch $args -through] >= 0} {
        set through [lindex $args [expr {[lsearch $args -through] + 1}]]
        if {$through eq "inv/A" && "div_ff/D" in $to} {return DETECTED}
        return {}
    }
    if {$to eq "div_ff/CLK"} {return {}}
    note "measure $::phase"
    set slack [dict get {before 9.514419 after 9.545728 residual -0.465} $::phase]
    return [list [dict create slack $slack]]
}
proc set_propagated_clock {clocks} {note propagate; set ::propagated 1}
proc unset_propagated_clock {clocks} {note ideal; set ::propagated 0}
namespace eval utl {proc metric_integer {key value} {note "$key $value"}}
proc sta::sta_to_db_pin {pin} {return $pin}
proc inv/A {op args} {
    note "$op inv/A [lindex $args 0]"
    return div_q
}
proc clock_tree_synthesis {args} {
    note cts
    set ::phase after
    if {$::tree} {set ::propagated 1}
}
proc estimate_parasitics {args} {note estimate}
proc repair_timing {args} {
    note "repair $args"
    if {"-hold" in $args} {set ::phase residual}
}
foreach cmd {detailed_placement write_def} {proc $cmd {args} {}}
"""

#: The script's own order: the pre-tree estimate, the propagated-clock
#: measurement with the load attached, the detach, the tree, the reconnect
#: before the estimate the repairs time against, the repaired residual. The
#: pre-tree switch is undone before the tree; the stage's own switch is not.
EVENTS = (
    "estimate|propagate|measure before|getNet inv/A |disconnect inv/A |ideal|"
    "cts|connect inv/A div_q|estimate|propagate|measure after|propagate|repair |"
    "repair -hold|propagate|measure residual|clock__propagated 1"
).split("|")
NO_PATH_EVENTS = (
    "estimate|cts|estimate|propagate|repair |repair -hold|clock__propagated 1".split(
        "|"
    )
)


def _under_tclsh(tmp_path, engine=FAKE_ENGINE):
    if not shutil.which("tclsh"):
        pytest.skip("requires tclsh")
    script = tmp_path / "cts.tcl"
    script.write_text(engine + "\n".join(_cts(_constraints([DIVIDER]))))
    return subprocess.run(
        [shutil.which("tclsh"), script], capture_output=True, text=True
    )


def test_generated_tcl_detaches_reconnects_and_reports_under_a_faked_engine(tmp_path):
    result = _under_tclsh(tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines() == EVENTS
    (entry,) = parse_feedback_paths(result.stdout)["feedback_paths"]
    assert entry == PATH
    (warning,) = _warn([entry])
    assert warning.endswith("; the path is still violated.")


def test_a_clock_net_without_a_feedback_load_is_left_alone(tmp_path):
    # `inv/A` starts no path into the divider: it stays an ordinary sink,
    # no feedback measurement switches clocks, and the empty block says so.
    result = _under_tclsh(
        tmp_path, FAKE_ENGINE.replace("{return DETECTED}", "return {}")
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines() == NO_PATH_EVENTS
    assert parse_feedback_paths(result.stdout) == {"feedback_paths": []}


# --------------------------------------------------------------------------- #
# The stdout block
# --------------------------------------------------------------------------- #


def test_block_rows_become_stage_fields():
    other = "klt_gen_clk_1\tb/Q\tb/D\t0.10\t0.09\t\tinv1/A inv2/A"
    first, second = parse_feedback_paths(_block(ROW, other))["feedback_paths"]
    assert first == PATH
    assert (second["clock"], second["to_pin"], second["off_tree_pins"]) == (
        "klt_gen_clk_1",
        "b/D",
        ["inv1/A", "inv2/A"],
    )
    assert (second["setup_slack_after_repair_ns"], second["cts_changed_slack"]) == (
        None,
        True,
    )
    assert parse_feedback_paths(_block()) == {"feedback_paths": []}
    for absent in (
        "",
        FEEDBACK_BEGIN,
        FEEDBACK_END,
        f"{FEEDBACK_END}\n{ROW}\n{FEEDBACK_BEGIN}",
    ):
        assert parse_feedback_paths(absent) == {}


@pytest.mark.parametrize("text", ["", "nan", "inf", "-inf", "unavailable"])
def test_unmeasured_slacks_stay_unavailable(text):
    (entry,) = parse_feedback_paths(
        _block(f"klt_gen_clk_0\td/Q\t\t{text}\t{text}\t{text}")
    )["feedback_paths"]
    assert entry["to_pin"] is None and entry["off_tree_pins"] == []
    assert not any(entry[key] is not None for key in entry if "slack" in key)
    assert entry["cts_changed_slack"] is None
    assert _warn([entry]) == []


def test_a_shift_below_the_threshold_is_not_a_measured_change():
    def changed(before, after) -> bool | None:
        return parse_feedback_paths(_block(f"k\tq/Q\tq/D\t{before}\t{after}\t1\tq/A"))[
            "feedback_paths"
        ][0]["cts_changed_slack"]

    assert FEEDBACK_SLACK_CHANGE_NS == 0.01
    assert changed(1.0, 1.0 + FEEDBACK_SLACK_CHANGE_NS) is True
    assert changed(1.0, 1.0 - FEEDBACK_SLACK_CHANGE_NS) is True
    assert changed(1.0, 1.0 + FEEDBACK_SLACK_CHANGE_NS / 2) is False
    assert changed("1.0", "") is None


# --------------------------------------------------------------------------- #
# Warnings
# --------------------------------------------------------------------------- #


def test_warning_names_the_clock_the_path_and_the_three_slacks():
    (warning,) = _warn([PATH])
    assert warning.startswith(
        "generated clock klt_gen_clk_0's own feedback path div_ff/Q -> div_ff/D "
        "at the 'cts' stage: "
    )
    assert (
        "setup slack 9.5144 ns before clock_tree_synthesis, 9.5457 ns after it "
        "(+0.0313 ns), -0.4650 ns after post-CTS repair" in warning
    )
    assert "inv/A stayed on the clock's root net, off the tree" in warning
    assert warning.endswith("; the path is still violated.")
    # Repaired cleanly: the same facts, without the violated verdict.
    (clean,) = _warn([_path(cts_changed_slack=True)])
    assert "9.5457 ns after post-CTS repair; inv/A stayed" in clean
    assert "still violated" not in clean
    assert "nothing was kept off the tree" in _warn([_path(off_tree_pins=[])])[0]
    # A tree that left the path alone with slack to spare says nothing.
    assert _warn([_path(cts_changed_slack=False)]) == []
    assert _warn([]) == [] and feedback_path_warnings({"name": "route"}) == []


def test_a_negative_residual_warns_even_when_the_tree_left_the_path_alone():
    (warning,) = _warn(
        [_path(cts_changed_slack=False, setup_slack_after_repair_ns=-0.465)]
    )
    assert "-0.4650 ns after post-CTS repair" in warning and "still violated" in warning
    unmeasured = _path(
        setup_slack_before_cts_ns=None,
        setup_slack_after_cts_ns=None,
        cts_changed_slack=None,
        setup_slack_after_repair_ns=-0.2,
    )
    (warning,) = _warn([unmeasured])
    assert (
        "setup slack unavailable ns before clock_tree_synthesis, "
        "unavailable ns after it, -0.2000 ns after post-CTS repair" in warning
    )
    assert "(+" not in warning and "(-" not in warning
    # Unmeasured tree sides with a clean residual are nothing to flag.
    assert _warn([unmeasured | {"setup_slack_after_repair_ns": 0.2}]) == []


# --------------------------------------------------------------------------- #
# Response
# --------------------------------------------------------------------------- #


def _response_run(tmp_path, monkeypatch, constraints, *, block, **overrides):
    """A stubbed run whose ``cts`` session appends ``block`` to its stdout.
    Returns the request path, so a test may re-run it with ``resume``."""
    request = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=constraints,
        post_route_spef=True,
        **overrides,
    )
    _stub_openroad_success_with_post_route_spef(
        monkeypatch, stage_metrics=_stage_metrics()
    )
    _stub_run_extract_for_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    if block is None:
        return request
    stubbed = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        completed = stubbed(cmd, **kwargs)
        if cmd[-1].endswith("_cts.tcl"):
            return fake_completed(returncode=0, stdout=completed.stdout + "\n" + block)
        return completed

    patch_openroad_run(monkeypatch, fake_run)
    return request


@pytest.mark.parametrize("target_stage", ["cts", "route"])
@pytest.mark.parametrize(
    ("block", "paths", "warned"),
    [(BLOCK, [PATH], True), (_block(), [], False), (None, None, False)],
)
def test_cts_stage_carries_the_rows_and_the_warning_follows_the_response(
    tmp_path, monkeypatch, target_stage, block, paths, warned
):
    report = run_place_and_route(
        _response_run(
            tmp_path,
            monkeypatch,
            _constraints([DIVIDER]),
            block=block,
            target_stage=target_stage,
        )
    )
    assert [s["name"] for s in report["stages"] if "feedback_paths" in s] == (
        ["cts"] if block is not None else []
    )
    assert "feedback_paths" not in report
    if block is not None:
        (cts,) = [s for s in report["stages"] if s["name"] == "cts"]
        assert cts["feedback_paths"] == paths
    flagged = [w for w in report["warnings"] if FLAG in w]
    assert len(flagged) == (1 if warned else 0)


def test_root_clock_only_run_is_unchanged(tmp_path, monkeypatch):
    report = run_place_and_route(
        _response_run(tmp_path, monkeypatch, ROOT_ONLY, block=None, target_stage="cts")
    )
    assert not any("feedback_paths" in stage for stage in report["stages"])
    assert not any(FLAG in warning for warning in report["warnings"])


def test_resumed_cts_stage_keeps_its_rows_and_warning(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir(exist_ok=True)
    request = _response_run(
        tmp_path,
        monkeypatch,
        _constraints([DIVIDER]),
        block=BLOCK,
        outputs={"dir": "artifacts"},
        target_stage="cts",
    )
    first = run_place_and_route(request)
    reused = run_place_and_route(request, resume=True)
    assert reused["resume"]["resumed_stages"] == STAGES[:3]
    for report in (first, reused):
        (cts,) = [s for s in report["stages"] if s["name"] == "cts"]
        assert cts["feedback_paths"] == [PATH]
        assert any(FLAG in w for w in report["warnings"])
