"""Per-path-class coverage for ``klt sta``: the
``constraints.report_path_classes`` request field and the engine Tcl behind
the ``path_classes`` response block (issue #11747); the row parser is in
``post_route_sta_path_class_rows``. Nothing here imports ``post_route_sta``,
so there is no import cycle.

``setup_violation_count``, ``hold_violation_count`` and the two
``worst_*_path`` records reduce over every constrained path, so a failing
input path hides whether the paths between registers passed. This block
splits that population by **launch kind x capture kind** -- ``reg_to_reg``
(#10955's population), ``input_to_reg``, ``input_to_async``,
``reg_to_output`` and the complement ``outside_classes`` -- and, per side,
counts the endpoints structurally reachable, timed and violating, with the
worst path of each. ``docs/cli/sta.md`` "Path classes" has the membership
rules.

Engine facts, measured on OpenROAD 26Q3-1510 (sky130A):

- ``all_registers -data`` lists the data pins **and** the async pins; a
  latch is a register. ``all_inputs -no_clocks`` drops the clock ports; an
  ``inout`` port is in ``all_inputs`` and ``all_outputs``.
- ``get_fanout -from <pins> -endpoints_only`` is a structural walk that
  stops at every timing endpoint and never crosses a register, and has no
  ``-to``. A pin with an inferred clock-gating check is such an endpoint,
  even on an OR gate that only forwards the data, so the walk runs with
  ``sta_gated_clock_checks_enabled`` off (and restored), else a register
  behind that gate reads unreachable. **An empty ``-from`` crashes the
  engine (Signal 11, not a Tcl error)**, so nothing is asked for an empty
  start set.
- ``find_timing_paths -endpoint_path_count 1 -group_path_count
  1000000000`` returns one path end per timed endpoint per path group; the
  default of one per path group returns a handful. An empty ``-from``/``-to``
  is refused (``STA-0511``). A path that ``set_false_path`` cuts is absent
  from the path ends and still present in the fanout, which is what makes
  ``timed < reachable`` the signal of a cut. A path end does not outlive the
  next query, so a row is formatted as its path end is read.
- A request creates arrivals on ports only and clocks on ports or, for a
  generated clock, on a linked pin, so a path launches from an input port, a
  register or a clock source used as data. ``-from`` a clock source returns
  only the paths that use it as data, not those of the registers it clocks;
  register data does not propagate through a generated clock's source pin.
"""

from __future__ import annotations

from typing import Any

from .post_route_sta_errors import PostRouteStaError as PostRouteStaError
from .post_route_sta_path_class_rows import (
    _BUCKETS,
    _PATH_CLASSES_BEGIN,
    _PATH_CLASSES_END,
    CLASSES,
    OUTSIDE,
)
from .post_route_sta_path_class_rows import _path_class_block as _path_class_block
from .post_route_sta_path_class_rows import (
    _path_class_corner_field as _path_class_corner_field,
)
from .post_route_sta_register_nets import note_path_pins

#: ``-group_path_count`` no design reaches: every endpoint's path end.
_ALL_PATHS = 1000000000

#: Launch kind -> the classes its paths can be captured in; a path at any
#: other endpoint is outside, as is every path of a clock used as data.
_CAPTURES = {
    "port": ("input_to_reg", "input_to_async"),
    "reg": ("reg_to_reg", "reg_to_output"),
    "clock": (),
}


def _validate_path_classes(constraints: dict[str, Any]) -> bool:
    """``constraints.report_path_classes`` (issue #11747): optional
    boolean, ``False`` when the key is absent, so an unrequested session is
    byte-identical. A supplied value must be a JSON boolean; anything else,
    ``null`` included, is a request error, so a caller that sent the key
    never loses the report silently."""
    field = "request.constraints.report_path_classes"
    value = constraints.get("report_path_classes", False)
    if not isinstance(value, bool):
        raise PostRouteStaError(f"{field} must be a boolean")
    return value


#: One ``PATH`` row: the shared timing-path payload after the bucket and
#: side columns.
_PATH_ROW = (
    '"PATH\\t$klt_pc_bucket\\t$klt_pc_side\\t[$klt_pe check_role]\\t'
    "$klt_pc_slack\\t[get_full_name [get_property $klt_pe startpoint]]\\t"
    '[get_full_name [get_property $klt_pe endpoint]]"'
)


def _launch_set_lines() -> list[str]:
    """Each launch kind's start set, each class's endpoints and reach."""
    captures = " ".join(
        f"{launch} {{{' '.join(classes)}}}" for launch, classes in _CAPTURES.items()
    )
    return [
        "    set klt_pc_starts(port) [all_inputs -no_clocks]",
        "    set klt_pc_starts(reg) [all_registers -output]",
        "    set klt_pc_listed [dict create]",
        "    foreach klt_pc_pin [concat $klt_pc_starts(port) $klt_pc_starts(reg)] {",
        "        dict set klt_pc_listed [get_full_name $klt_pc_pin] 1",
        "    }",
        "    set klt_pc_sources [all_inputs]",
        "    foreach klt_pc_clock [all_clocks] {",
        "        set klt_pc_sources [concat $klt_pc_sources "
        "[get_property $klt_pc_clock sources]]",
        "    }",
        "    set klt_pc_starts(clock) {}",
        "    foreach klt_pc_pin $klt_pc_sources {",
        "        set klt_pc_name [get_full_name $klt_pc_pin]",
        "        if {![dict exists $klt_pc_listed $klt_pc_name]} {",
        "            dict set klt_pc_listed $klt_pc_name 1",
        "            lappend klt_pc_starts(clock) $klt_pc_pin",
        "        }",
        "    }",
        "    set klt_pc_async [dict create]",
        "    foreach klt_pc_pin [all_registers -async] {",
        "        dict set klt_pc_async [get_full_name $klt_pc_pin] $klt_pc_pin",
        "    }",
        "    set klt_pc_ends(reg_to_reg) [all_registers -data]",
        "    set klt_pc_ends(input_to_async) [all_registers -async]",
        "    set klt_pc_ends(reg_to_output) [all_outputs]",
        "    set klt_pc_ends(input_to_reg) {}",
        "    foreach klt_pc_pin $klt_pc_ends(reg_to_reg) {",
        "        if {![dict exists $klt_pc_async [get_full_name $klt_pc_pin]]} {",
        "            lappend klt_pc_ends(input_to_reg) $klt_pc_pin",
        "        }",
        "    }",
        "    set klt_pc_gating $::sta_gated_clock_checks_enabled",
        "    try {",
        "        set ::sta_gated_clock_checks_enabled 0",
        f"        foreach {{klt_pc_launch klt_pc_classes}} {{{captures}}} {{",
        "            set klt_pc_captures($klt_pc_launch) $klt_pc_classes",
        "            set klt_pc_fanout [dict create]",
        "            if {[llength $klt_pc_classes] > 0",
        "                && [llength $klt_pc_starts($klt_pc_launch)] > 0} {",
        "                foreach klt_pc_pin [get_fanout -from "
        "$klt_pc_starts($klt_pc_launch) -endpoints_only] {",
        "                    dict set klt_pc_fanout [get_full_name $klt_pc_pin] 1",
        "                }",
        "            }",
        "            foreach klt_pc_class $klt_pc_classes {",
        "                set klt_pc_in($klt_pc_class) [dict create]",
        "                set klt_pc_seen [dict create]",
        "                foreach klt_pc_pin $klt_pc_ends($klt_pc_class) {",
        "                    set klt_pc_name [get_full_name $klt_pc_pin]",
        "                    dict set klt_pc_in($klt_pc_class) $klt_pc_name 1",
        "                    if {[dict exists $klt_pc_fanout $klt_pc_name]} {",
        "                        dict set klt_pc_seen $klt_pc_name 1",
        "                    }",
        "                }",
        "                set klt_pc_reach($klt_pc_class) [dict size $klt_pc_seen]",
        "            }",
        "        }",
        "    } finally {",
        "        set ::sta_gated_clock_checks_enabled $klt_pc_gating",
        "    }",
    ]


def _side_query_lines() -> list[str]:
    """One side's rows: a query per launch kind, each path end put in the
    bucket of its launch and endpoint, then the unqualified query the launch
    queries are cross-checked against, endpoint by endpoint and violation by
    violation."""
    classes, buckets = " ".join(CLASSES), " ".join(_BUCKETS)
    query = (
        f"-path_delay $klt_pc_side -group_path_count {_ALL_PATHS} "
        "-endpoint_path_count 1]"
    )
    endpoint = "set klt_pc_name [get_full_name [get_property $klt_pe endpoint]]"
    return [
        "        unset -nocomplain klt_pc_least klt_pc_row",
        f"        foreach klt_pc_bucket {{{buckets}}} {{",
        "            set klt_pc_timed($klt_pc_bucket) [dict create]",
        "            set klt_pc_viol($klt_pc_bucket) [dict create]",
        "        }",
        "        set klt_pc_covered [dict create]",
        "        set klt_pc_failing [dict create]",
        f"        foreach klt_pc_launch {{{' '.join(_CAPTURES)}}} {{",
        "            if {[llength $klt_pc_starts($klt_pc_launch)] == 0} {",
        "                continue",
        "            }",
        "            foreach klt_pe [find_timing_paths "
        f"-from $klt_pc_starts($klt_pc_launch) {query} {{",
        f"                {endpoint}",
        f'                set klt_pc_bucket "{OUTSIDE}"',
        "                foreach klt_pc_class $klt_pc_captures($klt_pc_launch) {",
        "                    if {[dict exists $klt_pc_in($klt_pc_class) "
        "$klt_pc_name]} {",
        "                        set klt_pc_bucket $klt_pc_class",
        "                    }",
        "                }",
        "                dict set klt_pc_timed($klt_pc_bucket) $klt_pc_name 1",
        "                dict set klt_pc_covered $klt_pc_name 1",
        "                set klt_pc_slack [$klt_pe slack]",
        "                if {$klt_pc_slack < 0} {",
        "                    dict set klt_pc_viol($klt_pc_bucket) $klt_pc_name 1",
        "                    dict set klt_pc_failing $klt_pc_name 1",
        "                }",
        "                if {![info exists klt_pc_least($klt_pc_bucket)]",
        "                    || $klt_pc_slack < $klt_pc_least($klt_pc_bucket)} {",
        "                    set klt_pc_least($klt_pc_bucket) $klt_pc_slack",
        f"                    set klt_pc_row($klt_pc_bucket) {_PATH_ROW}",
        f"                    {note_path_pins('klt_pe')}",
        "                }",
        "            }",
        "        }",
        f"        foreach klt_pc_class {{{classes}}} {{",
        '            puts "COUNT\\t$klt_pc_class\\t$klt_pc_side\\t'
        "$klt_pc_reach($klt_pc_class)\\t[dict size $klt_pc_timed($klt_pc_class)]\\t"
        '[dict size $klt_pc_viol($klt_pc_class)]"',
        "        }",
        f'        puts "OUTSIDE\\t$klt_pc_side\\t[dict size $klt_pc_timed({OUTSIDE})]'
        f'\\t[dict size $klt_pc_viol({OUTSIDE})]"',
        f"        foreach klt_pc_bucket {{{buckets}}} {{",
        "            if {[info exists klt_pc_row($klt_pc_bucket)]} {",
        "                puts $klt_pc_row($klt_pc_bucket)",
        "            }",
        "        }",
        "        set klt_pc_all [dict create]",
        "        set klt_pc_missed [dict create]",
        f"        foreach klt_pe [find_timing_paths {query} {{",
        f"            {endpoint}",
        "            dict set klt_pc_all $klt_pc_name 1",
        "            if {![dict exists $klt_pc_covered $klt_pc_name]",
        "                || ([$klt_pe slack] < 0",
        "                && ![dict exists $klt_pc_failing $klt_pc_name])} {",
        "                dict set klt_pc_missed $klt_pc_name 1",
        "            }",
        "        }",
        '        puts "TOTAL\\t$klt_pc_side\\t[dict size $klt_pc_all]\\t'
        '[dict size $klt_pc_covered]\\t[dict size $klt_pc_missed]"',
    ]


def _path_class_lines(report_path_classes: bool) -> list[str]:
    """Per-class coverage rows, marker-delimited (issue #11747); no lines
    at all without ``report_path_classes``, so an unrequested session is
    byte-identical.

    Reachability is structural and the same on both sides: per class, the
    endpoints of ``get_fanout`` from its start set that are in its endpoint
    set. Per side, ``find_timing_paths -from`` each launch kind's start set
    gives that kind's worst path per endpoint, *before* the engine would
    prefer another kind's worse path to the same endpoint; each goes to the
    class of its launch and endpoint, else to ``outside_classes``, and is
    counted as distinct endpoints. ``TOTAL`` compares those endpoints, and
    which of them violate, with the unqualified query's, so a launch no query
    follows (data through a transparent latch) cannot hide a violation behind
    a covered endpoint.
    Nothing is queried for an empty start set (the
    engine refuses an empty ``-from`` and crashes on an empty
    ``get_fanout``): an empty result, not a failed query. The one ``catch``
    covers every command, so a failure yields an ``ERROR`` row
    (``status: "unavailable"``), never a fabricated count."""
    if not report_path_classes:
        return []
    return [
        f'puts "{_PATH_CLASSES_BEGIN}"',
        "if {[catch {",
        *_launch_set_lines(),
        "    foreach klt_pc_side {max min} {",
        *_side_query_lines(),
        "    }",
        "} klt_pc_error]} {",
        '    puts "ERROR\\t[string map [list \\n { } \\t { }] $klt_pc_error]"',
        "}",
        f'puts "{_PATH_CLASSES_END}"',
    ]
