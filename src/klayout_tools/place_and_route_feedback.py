"""A generated clock's own feedback path through CTS (issue #10098).

A register-made divided clock is a toggle flip-flop: its Q clocks other
registers *and* feeds the inverter (or NOR, with the reset) driving its own
D. That gate input is a load on the generated clock's root net, and
TritonCTS buffers it like any other sink, so the loop becomes ``Q -> root
buffer -> leaf buffer -> feedback gate -> D``: a one-period path on the root
clock that gains two buffer delays, which no later pass times or repairs.

The ``cts`` stage, for every declared generated clock:

1. finds the loads on its root net that start a timed path back into the
   divider's own input pins, measures the divider pin -> input setup slack
   with the loads still attached, then detaches those loads from the net
   (OpenDB), so the tree serves the register sinks alone;
2. reconnects each load to the root net once the tree exists, so it stays
   electrically on the divider's Q net, and measures the same path again;
3. measures it once more after the post-CTS setup and hold repair.

The two tree-side measurements run under propagated clocks: CTS itself
switches to propagated clocks, and under an ideal clock the divider's own
CLK->Q arc is left out of the path, so an ideal "before" would not compare
with the "after". Restore ideal clocks before CTS so the tree builder sets
its own mode. After CTS, keep clocks propagated through setup and hold repair
so both see the divider's CLK->Q delay. If CTS skipped every net, restore
ideal clocks after measuring the residual slack, before the stage reports.
One tab-separated stdout row per path inside
:data:`FEEDBACK_BEGIN`/:data:`FEEDBACK_END` carries the clock, the pins and
the three slacks; :func:`parse_feedback_paths` reads them onto the ``cts``
stage entry and
:func:`klayout_tools.place_and_route_warnings.feedback_path_warnings` states
what the tree did.
"""

from __future__ import annotations

import math
from typing import Any

from ._sta_request_diag import extract_block

#: Bracket the ``cts`` stage's feedback rows: one ``clock\\tfrom\\tto\\t
#: before\\tafter\\tresidual\\tloads`` line per divider feedback path, an
#: empty block meaning the stage built trees for generated clocks and found
#: no such path. Absent when no generated clock is declared.
FEEDBACK_BEGIN = "===KLT_PNR_FEEDBACK_BEGIN==="
FEEDBACK_END = "===KLT_PNR_FEEDBACK_END==="

#: A before/after slack shift of at least this many ns is a measurable
#: change of the feedback path. The tree the issue describes moved the path
#: by hundreds of ps; the root net's own load change moves it by a few ps.
FEEDBACK_SLACK_CHANGE_NS = 0.01

# `find_timing_paths` is quiet (it returns path objects), so the slack of
# one divider pin -> input path is read, not parsed off a report. Loads
# are detached through the STA pin's own OpenDB terminal: the linked
# database escapes bus brackets (`inv\[0\]/A`) where OpenSTA reports
# `inv[0]/A`, so a name lookup would miss them.
_PROCS = """\
proc klt_feedback_slack {pin inputs} {
    set endpoint ""
    set worst ""
    foreach to $inputs {
        set opts [list -from $pin -to $to -path_delay max -group_path_count 1]
        set paths [find_timing_paths {*}$opts]
        if {[llength $paths] == 0} { continue }
        set slack [get_property [lindex $paths 0] slack]
        if {$worst eq "" || $slack < $worst} { set worst $slack; set endpoint $to }
    }
    list $endpoint $worst
}
proc klt_feedback_detach {pin} {
    if {[catch {sta::sta_to_db_pin $pin} iterm]} { return [list] }
    set net [$iterm getNet]
    $iterm disconnect
    list $iterm $net
}"""


def feedback_before_lines(generated: tuple[dict[str, Any], ...]) -> list[str]:
    """The detection, the pre-tree measurement and the detach, emitted
    right before ``clock_tree_synthesis``. Empty without a generated
    clock, leaving the script of every root-clock-only run free of it."""
    if not generated:
        return []
    names = " ".join(row["name"] for row in generated)
    return [
        *_PROCS.splitlines(),
        "set klt_feedback {}",
        "set klt_feedback_before {}",
        "set klt_feedback_after {}",
        "set klt_feedback_detached {}",
        "set klt_feedback_kept {}",
        f"foreach name {{{names}}} {{",
        "    foreach pin [get_property [get_clocks $name] sources] {",
        "        set inputs [get_pins -of_objects [get_cells -of_objects $pin] "
        "-filter {direction == input}]",
        "        set loads {}",
        "        foreach load [get_pins -of_objects [get_nets -of_objects $pin] "
        "-filter {direction == input && is_clock == 0}] {",
        "            if {[llength [find_timing_paths -through $load -to $inputs "
        "-group_path_count 1]] > 0} {",
        "                lappend loads $load",
        "            }",
        "        }",
        "        if {[llength $loads] > 0} {",
        "            lappend klt_feedback [list $name $pin $inputs $loads]",
        "        }",
        "    }",
        "}",
        "if {[llength $klt_feedback] > 0} {",
        "    set_propagated_clock [all_clocks]",
        "    foreach entry $klt_feedback {",
        "        lassign $entry name pin inputs loads",
        "        lappend klt_feedback_before [klt_feedback_slack $pin $inputs]",
        "        set detached {}",
        "        set kept {}",
        "        foreach load $loads {",
        "            set pair [klt_feedback_detach $load]",
        "            if {[llength $pair] == 0} { continue }",
        "            lappend detached {*}$pair",
        "            lappend kept [get_full_name $load]",
        "        }",
        "        lappend klt_feedback_detached $detached",
        '        lappend klt_feedback_kept [join $kept " "]',
        "    }",
        "    unset_propagated_clock [all_clocks]",
        "}",
    ]


def feedback_reconnect_lines(generated: tuple[dict[str, Any], ...]) -> list[str]:
    """The reconnect onto the root net, emitted right after
    ``clock_tree_synthesis`` and *before* the stage's own ``estimate_
    parasitics -placement``: the estimate has to see the final
    connectivity, or the root net keeps parasitics estimated without the
    reconnected load and OpenSTA later aborts the stage with
    ``EST-0104 inconsistent parasitics state``."""
    if not generated:
        return []
    return [
        "if {[llength $klt_feedback] > 0} {",
        "    foreach entry $klt_feedback detached $klt_feedback_detached {",
        "        foreach {iterm net} $detached { $iterm connect $net }",
        "    }",
        "}",
    ]


def feedback_after_lines(generated: tuple[dict[str, Any], ...]) -> list[str]:
    """The post-tree measurement, emitted after the tree's own
    ``estimate_parasitics -placement`` and before any repair, so the pair
    brackets the tree alone."""
    if not generated:
        return []
    return [
        "if {[llength $klt_feedback] > 0} {",
        "    set klt_tree_built [get_property [lindex [all_clocks] 0] is_propagated]",
        "    set_propagated_clock [all_clocks]",
        "    foreach entry $klt_feedback {",
        "        lassign $entry name pin inputs loads",
        "        lappend klt_feedback_after [klt_feedback_slack $pin $inputs]",
        "    }",
        "}",
    ]


def feedback_report_lines(generated: tuple[dict[str, Any], ...]) -> list[str]:
    """The post-repair measurement and the stdout block, emitted after the
    ``cts`` stage's repair so the last slack is the residual the stage
    leaves behind."""
    if not generated:
        return []
    return [
        "if {[llength $klt_feedback] > 0} {set_propagated_clock [all_clocks]}",
        f'puts "{FEEDBACK_BEGIN}"',
        "foreach entry $klt_feedback before $klt_feedback_before "
        "after $klt_feedback_after kept $klt_feedback_kept {",
        "    lassign $entry name pin inputs loads",
        "    lassign $before before_endpoint before_slack",
        "    lassign $after after_endpoint after_slack",
        "    lassign [klt_feedback_slack $pin $inputs] residual_endpoint residual",
        "    set to $before_endpoint",
        '    if {$to eq ""} { set to $after_endpoint }',
        '    if {$to eq ""} { set to $residual_endpoint }',
        '    set endpoint ""',
        '    if {$to ne ""} { set endpoint [get_full_name $to] }',
        "    puts [join [list $name [get_full_name $pin] $endpoint $before_slack "
        '$after_slack $residual $kept] "\\t"]',
        "}",
        f'puts "{FEEDBACK_END}"',
        "if {[llength $klt_feedback] > 0 && !$klt_tree_built} "
        "{unset_propagated_clock [all_clocks]}",
    ]


def _slack(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _changed(before: float | None, after: float | None) -> bool | None:
    if before is None or after is None:
        return None
    return abs(after - before) >= FEEDBACK_SLACK_CHANGE_NS


def _entry(line: str) -> dict[str, Any]:
    clock, from_pin, to_pin, before, after, residual, loads = (
        line.split("\t") + [""] * 7
    )[:7]
    measured = [_slack(value) for value in (before, after, residual)]
    return {
        "clock": clock,
        "from_pin": from_pin,
        "to_pin": to_pin or None,
        "off_tree_pins": loads.split(),
        "setup_slack_before_cts_ns": measured[0],
        "setup_slack_after_cts_ns": measured[1],
        "setup_slack_after_repair_ns": measured[2],
        "cts_changed_slack": _changed(measured[0], measured[1]),
    }


def parse_feedback_paths(stdout: str) -> dict[str, Any]:
    """The ``cts`` stage entry's ``feedback_paths`` field: one row per
    divider feedback path, in declaration order. A measurement the engine
    did not report reads ``null`` and ``cts_changed_slack`` with it; ``[]``
    when the block is present and empty (generated clocks, no feedback
    path); ``{}`` when the block is absent, so every other stage's entry
    and every run without a generated clock is unchanged."""
    block = extract_block(stdout, FEEDBACK_BEGIN, FEEDBACK_END)
    if block is None:
        return {}
    return {"feedback_paths": [_entry(line) for line in block.splitlines() if line]}
