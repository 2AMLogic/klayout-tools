"""Unconstrained-run policy for ``klt place-and-route`` (issue #5672) plus
the timing-gated Tcl of ``place`` and ``cts``: the passes a clock turns on
and ``request.timing_driven_placement``/``resizer_repair`` turn off (issue
#11833).

With neither ``constraints.clock_port`` nor ``constraints.clock_period_ns``,
a run past ``floorplan`` is unconstrained, not an error: every timing-driven
pass is skipped and ``timing_status`` reads ``"unconstrained"`` -- so a
timing-free (structural) Liberty can still reach ``place``/``route``.

These helpers live outside ``place_and_route.py``/``place_and_route_script.py``
to keep those files under their size ceilings (the ``place_and_route_hints.py``
precedent, issue #4914); moving the ``cts`` Tcl assembly here also returns
``_stage_script_lines`` to its complexity-ratchet baseline. The stage order is
shared with request validation."""

from __future__ import annotations

import os

from ._dont_use import NO_HOLD_LIFT, HoldRepairExclusions
from .place_and_route_base import STAGE_ORDER
from .place_and_route_clock import CLOCK_MODE_LINE, ClockConstraints
from .place_and_route_feedback import (
    feedback_after_lines,
    feedback_before_lines,
    feedback_reconnect_lines,
    feedback_report_lines,
)
from .place_and_route_fence_audit import FenceAuditTcl
from .place_and_route_timing_repair import TimingRepairMargins


def run_is_unconstrained(clock_port: str | None, clock_period_ns: float | None) -> bool:
    """True when the request defines no clock at all (issue #5672)."""
    return clock_port is None and clock_period_ns is None


def global_placement_line(
    density: float | None,
    default_density: float,
    seed: int,
    unconstrained: bool,
    margins: TimingRepairMargins | None = None,
) -> str:
    """The ``place`` stage's ``global_placement`` call, at the requested or
    default density. ``-timing_driven`` needs a clock and
    ``request.timing_driven_placement`` (issue #11833);
    ``-routability_driven`` is unconditional."""
    used = default_density if density is None else density
    timed = (margins or TimingRepairMargins()).timing_driven_placement
    timing = " -timing_driven" if timed and not unconstrained else ""
    flags = f"-routability_driven{timing} -random_seed {seed}"
    return f"global_placement -density {used} {flags}"


def resizer_pass_lines(
    unconstrained: bool,
    margins: TimingRepairMargins | None = None,
    hold: HoldRepairExclusions = NO_HOLD_LIFT,
) -> list[str]:
    """The ``place`` stage's timing-driven resizer passes. They have nothing
    to work from when no ``create_clock`` was emitted above, so under an
    unconstrained run (issue #5672) they are skipped, as they are under
    ``request.resizer_repair: false`` (issue #11833). ``repair_timing``
    carries the requested ``-setup_margin``/``-hold_margin`` flags (issue
    #8464); with neither requested the line is the bare ``repair_timing``.
    A ``hold`` that lifts a default splits it into its two phases (issue
    #11927)."""
    repair = margins or TimingRepairMargins()
    if unconstrained or not repair.resizer_repair:
        return []
    return ["repair_design", *repair.setup_and_hold_lines(hold)]


def unconstrained_warnings(
    target_stage: str, clock_port: str | None, clock_period_ns: float | None
) -> list[str]:
    """Warn when a ``place``-or-later run has no clock (issue #5672): every
    timing-driven pass was skipped, so a caller who merely forgot
    ``constraints.clock_period_ns`` is told rather than silently handed an
    unoptimised result."""
    if not run_is_unconstrained(clock_port, clock_period_ns):
        return []
    if STAGE_ORDER.index(target_stage) < STAGE_ORDER.index("place"):
        return []
    skipped = ["global_placement -timing_driven", "repair_design", "repair_timing"]
    if STAGE_ORDER.index(target_stage) >= STAGE_ORDER.index("cts"):
        skipped += ["clock_tree_synthesis", "repair_timing -hold"]
    return [
        "unconstrained run: request.constraints.clock_period_ns was not "
        "given, so no clock was created and these passes did not run: "
        + ", ".join(skipped)
        + "; the clock net (if any) is routed as an ordinary signal net and "
        "timing_status is 'unconstrained'"
    ]


def cts_stage_lines(
    unconstrained: bool,
    buf_cell: str,
    clocks: ClockConstraints,
    wire_rc_lines: list[str],
    output_dir: str,
    hdl_toplevel: str,
    margins: TimingRepairMargins | None = None,
    fence: FenceAuditTcl | None = None,
    hold: HoldRepairExclusions = NO_HOLD_LIFT,
) -> list[str]:
    """Only clock nets with registered fanout are candidates for TritonCTS (#1506).

    A clock's root net is the one its source pin drives: the port's net for a
    root clock, the declared pin's net for a generated clock (issue #10034),
    so a divider register's Q net gets a real tree instead of whatever fanout
    buffering ``repair_design`` happened to insert. ``-clk_nets`` names the
    roots explicitly once more than one root clock exists or any generated
    clock is declared; a lone root clock is left for TritonCTS to find, as
    before.

    For a generated clock, the loads on its root net that start a path back
    into the divider's own inputs -- the toggle flip-flop's feedback gate --
    are detached before the tree and reconnected to the root net after it
    (issue #10098, :mod:`klayout_tools.place_and_route_feedback`), so the
    tree buffers the register sinks alone and the feedback gate input stays
    on the divider's Q net. The stage brackets the tree with the slack of
    that path and measures it again after repair.

    After the tree and the parasitics it re-estimates, ``repair_timing``
    runs again: the ``place`` stage's own repair, now with the real tree in
    the timing, so a loop the tree changed is resized or left as a reported
    residual (issue #10098). ``repair_timing -hold`` then runs as before.
    Each carries the requested ``-setup_margin``/``-hold_margin`` flags
    (issue #8464): the setup margin protects the slack ``place`` built from
    hold-buffer insertion, the hold margin sets the target hold slack. The
    hold-only pass stays last: hold repair refuses to create a setup
    violation unless asked to, so it never undoes the setup repair. With
    neither margin requested the lines are the bare calls.
    ``request.resizer_repair: false`` (issue #11833) drops both calls and
    nothing else: the tree, the parasitics estimate and the reports stay.

    With a generated clock declared, both repairs and every later session
    run under propagated clocks (issue #10707). A generated clock is late
    by its source flop's CLK->Q delay whether or not CTS built it a tree,
    and an ideal clock leaves that delay out, so hold repair would pass a
    path that violates hold. Root clocks keep ``clock_tree_synthesis``'s own
    mode: with no tree the two agree, and their scripts are unchanged.

    ``fence`` (issue #11303) splices a hard fence's repeater binder in before
    ``detailed_placement``; it defaults to nothing.

    ``hold`` (issue #11927) names the exclusions lifted while hold is being
    repaired: with any, the first repair is split into ``-setup`` and
    ``-hold`` and only the hold calls run with them lifted."""
    bind = fence.before_legalization if fence else []
    if unconstrained:
        return [
            *wire_rc_lines,
            "estimate_parasitics -placement",
            'puts "klt place-and-route: no clock constraint (request.'
            "constraints.clock_period_ns omitted) -- skipping "
            'clock_tree_synthesis and repair_timing -hold"',
            *bind,
            "detailed_placement",
            f"write_def {os.path.join(output_dir, f'{hdl_toplevel}.cts.def')}",
        ]
    # TritonCTS tokenizes a space-separated string. Tcl list quoting adds literal
    # braces around bus-bit names such as clk[1], which OpenDB cannot find.
    explicit_roots = len(clocks.ports) > 1 or bool(clocks.generated)
    net_filter = ' -clk_nets [join $klt_cts_nets " "]' if explicit_roots else ""
    generated_names = " ".join(row["name"] for row in clocks.generated)
    repair = margins or TimingRepairMargins()
    propagated = ["set_propagated_clock [all_clocks]"] if clocks.generated else []
    repairs = [*repair.setup_and_hold_lines(hold), *repair.hold_lines(hold)]
    if not repair.resizer_repair:
        repairs = []
    return [
        *wire_rc_lines,
        "estimate_parasitics -placement",
        "set klt_cts_nets {}",
        "foreach clk [all_clocks] {",
        "    if {[llength [all_registers -clock $clk]] > 0} {",
        "        set name [get_name $clk]",
        f"        if {{$name in {{{generated_names}}}}} {{",
        "            foreach pin [get_property $clk sources] {",
        "                lappend klt_cts_nets "
        "[get_full_name [get_nets -of_objects $pin]]",
        "            }",
        "        } else {",
        "            set term [[ord::get_db_block] findBTerm $name]",
        "            lappend klt_cts_nets [[$term getNet] getName]",
        "        }",
        "    }",
        "}",
        "if {[llength $klt_cts_nets] > 0} {",
        *feedback_before_lines(clocks.generated),
        f"clock_tree_synthesis -root_buf {buf_cell} -buf_list {buf_cell} "
        f"-sink_clustering_enable -obstruction_aware{net_filter}",
        # Post-CTS parasitics must be re-estimated (the clock tree just
        # added real buffers/wire) *before* repair runs -- slack is only
        # meaningful once a real clock tree (with real skew) exists, the
        # general reason production flows run hold-fixing immediately after
        # CTS, not before (survey section 2.7/3.2,
        # `docs/design/place-and-route-improvements-survey.md`). The
        # feedback loads reconnect first, so the estimate sees the final
        # connectivity (`feedback_reconnect_lines`). The repairs' buffers
        # `detailed_placement` below then legalizes alongside CTS's own
        # buffers -- one legalization pass covers both.
        *feedback_reconnect_lines(clocks.generated),
        "estimate_parasitics -placement",
        *feedback_after_lines(clocks.generated),
        *propagated,
        *repairs,
        *feedback_report_lines(clocks.generated),
        "} else {",
        'puts "klt place-and-route: declared clocks have no '
        "sequential (registered) fanout -- skipping "
        'clock_tree_synthesis (see issue #1506)"',
        "}",
        # Issue #10681: the mode this stage's own reports below run in, and
        # the one every later session has to restore.
        CLOCK_MODE_LINE,
        # `report_clock_skew_metric -setup` -- the caller appends it via
        # `_metrics_report_lines(include_clock_skew=True)` right after this
        # list -- is safe to run either way -- live-verified: it does not
        # error when no clock tree was built in the `else` branch above, it
        # simply reports on the (unbuffered) ideal clock same as it would
        # if this stage never ran at all.
        *bind,
        "detailed_placement",
        # A post-CTS, still-unrouted DEF (issue #1826, reversing #785's own
        # "internal artifact only" decision for the `"place"`-stage DEF in
        # place_and_route_script -- this one is surfaced in the response
        # from the start, never internal-only). Written unconditionally,
        # exactly like that `"place"`-stage `place_def_path` write --
        # `run_place_and_route` only threads it into `unrouted_def_path`
        # when `target_stage` is `"cts"` itself (mirroring `def_path`'s own
        # "only when this is the actual target" convention), but the file
        # always exists on disk once this stage runs, the same "no dead
        # branch" reasoning `place_def_path` already established.
        f"write_def {os.path.join(output_dir, f'{hdl_toplevel}.cts.def')}",
    ]
