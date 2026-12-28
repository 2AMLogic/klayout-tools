"""Per-path-class coverage for ``klt sta``: the
``constraints.report_path_classes`` request field, the ``path_classes``
response block it adds (issue #11747), the engine Tcl and the row parser.
Nothing here imports ``post_route_sta``, so there is no import cycle.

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
  stops at every timing endpoint and never crosses a register, has no
  ``-to``, and does *not* stop at a pin with an inferred clock-gating check
  (why ``outside_classes`` carries no reachable count). **An empty ``-from``
  crashes the engine (Signal 11, not a Tcl error)**, so nothing is asked
  for an empty start set.
- ``find_timing_paths -endpoint_path_count 1 -group_path_count
  1000000000`` returns one path end per timed endpoint per path group; the
  default of one per path group returns a handful. An empty ``-from``/``-to``
  is refused (``STA-0511``). A path that ``set_false_path`` cuts is absent
  from the path ends and still present in the fanout, which is what makes
  ``timed < reachable`` the signal of a cut. A path end does not outlive the
  next query, so a row is formatted as its path end is read.
- A request creates clocks and arrivals on ports only, so a path launches
  from an input port or a register. ``-from`` a clock port returns only the
  paths that use it as data, not those of the registers it clocks.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ._sta_request_diag import extract_block as _extract_block
from .post_route_sta_errors import PostRouteStaError as PostRouteStaError
from .post_route_sta_path_groups import _path_group_entry, parse_path_fields
from .post_route_sta_register_nets import note_path_pins

#: Issue #11747: brackets the rows :func:`_path_class_lines` emits -- one
#: ``COUNT\t<class>\t<max|min>\t<reachable>\t<timed>\t<violating>`` row per
#: class per side, ``OUTSIDE\t<side>\t<timed>\t<violating>`` and
#: ``TOTAL\t<side>\t<timed>\t<covered>\t<missed>`` per side, one
#: ``PATH\t<class>\t<max|min>\t<check_role>\t<slack_s>\t<startpoint>\t
#: <endpoint>`` row per bucket per side that timed anything (the worst-path
#: row's own columns), or a single ``ERROR\t<message>`` row when a query
#: failed.
_PATH_CLASSES_BEGIN = "===KLT_STA_PATH_CLASSES_BEGIN==="
_PATH_CLASSES_END = "===KLT_STA_PATH_CLASSES_END==="

#: The four classes in response order.
CLASSES = ("reg_to_reg", "input_to_reg", "input_to_async", "reg_to_output")

#: The complement: timed path ends in none of the four classes.
OUTSIDE = "outside_classes"

#: Every bucket in response order.
_BUCKETS = (*CLASSES, OUTSIDE)

#: Row side (the engine's ``-path_delay`` value) -> response key.
_SIDE_KEYS = {"max": "setup", "min": "hold"}

#: ``-group_path_count`` no design reaches: every endpoint's path end.
_ALL_PATHS = 1000000000

#: Launch kind -> the classes its paths can be captured in; a path at any
#: other endpoint is outside, as is every path of a clock port used as data.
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
        "    set klt_pc_data_ports [dict create]",
        "    foreach klt_pc_pin $klt_pc_starts(port) {",
        "        dict set klt_pc_data_ports [get_full_name $klt_pc_pin] 1",
        "    }",
        "    set klt_pc_starts(clock) {}",
        "    foreach klt_pc_pin [all_inputs] {",
        "        if {![dict exists $klt_pc_data_ports [get_full_name $klt_pc_pin]]} {",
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
        f"    foreach {{klt_pc_launch klt_pc_classes}} {{{captures}}} {{",
        "        set klt_pc_captures($klt_pc_launch) $klt_pc_classes",
        "        set klt_pc_fanout [dict create]",
        "        if {[llength $klt_pc_classes] > 0",
        "            && [llength $klt_pc_starts($klt_pc_launch)] > 0} {",
        "            foreach klt_pc_pin [get_fanout -from "
        "$klt_pc_starts($klt_pc_launch) -endpoints_only] {",
        "                dict set klt_pc_fanout [get_full_name $klt_pc_pin] 1",
        "            }",
        "        }",
        "        foreach klt_pc_class $klt_pc_classes {",
        "            set klt_pc_in($klt_pc_class) [dict create]",
        "            set klt_pc_seen [dict create]",
        "            foreach klt_pc_pin $klt_pc_ends($klt_pc_class) {",
        "                set klt_pc_name [get_full_name $klt_pc_pin]",
        "                dict set klt_pc_in($klt_pc_class) $klt_pc_name 1",
        "                if {[dict exists $klt_pc_fanout $klt_pc_name]} {",
        "                    dict set klt_pc_seen $klt_pc_name 1",
        "                }",
        "            }",
        "            set klt_pc_reach($klt_pc_class) [dict size $klt_pc_seen]",
        "        }",
        "    }",
    ]


def _side_query_lines() -> list[str]:
    """One side's rows: a query per launch kind, each path end put in the
    bucket of its launch and endpoint, then the unqualified query the launch
    queries are cross-checked against."""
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
        "            if {![dict exists $klt_pc_covered $klt_pc_name]} {",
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
    counted as distinct endpoints. ``TOTAL`` compares those endpoints with the
    unqualified query's. Nothing is queried for an empty start set (the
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


#: The parser's three maps: counts by (bucket, side), totals by side, and
#: the worst path row by (bucket, side).
_Counts = dict[tuple[str, str], list[int]]
_Totals = dict[str, list[int]]
_Worst = dict[tuple[str, str], dict[str, Any]]

#: The count rows' columns after the side: a class carries a reachable
#: count, the complement does not.
_CLASS_COLUMNS = ("reachable", "timed", "violating")
_COUNT_ROWS = {
    **dict.fromkeys(CLASSES, _CLASS_COLUMNS),
    OUTSIDE: ("timed", "violating"),
}
_TOTAL_COLUMNS = ("timed", "covered", "missed")


def _side_record(
    counts: Sequence[int | None], worst: dict[str, Any] | None
) -> dict[str, Any]:
    """One bucket's side from its count columns, ``(reachable, timed,
    violating)`` for a class and ``(timed, violating)`` for the complement
    (so only a class carries ``reachable_endpoints``); ``None`` in every
    column of an unavailable block, never a fabricated zero."""
    reachable = {"reachable_endpoints": counts[0]} if len(counts) == 3 else {}
    return {
        **reachable,
        "timed_endpoints": counts[-2],
        "violating_endpoints": counts[-1],
        "worst_path": worst,
    }


def _unavailable(reason: str) -> dict[str, Any]:
    """The block for a query that did not run to a trustworthy result: every
    count ``null``, every worst path ``null``, and the ``reason``."""
    return {
        "status": "unavailable",
        "reason": reason,
        **{
            name: {
                key: _side_record([None] * len(columns), None)
                for key in _SIDE_KEYS.values()
            }
            for name, columns in _COUNT_ROWS.items()
        },
    }


def _apply_path_row(fields: list[str], line: str, worst: _Worst) -> str | None:
    """Fold one ``PATH\t<bucket>\t<side>\t<payload>`` row into ``worst``:
    the shared timing-path payload after the bucket and side columns, one row
    per bucket per side. Returns a failure reason, else ``None``."""
    if not fields or fields[0] not in _BUCKETS:
        return f"malformed path-class record: {line!r}"
    side, row, reason = parse_path_fields(fields[1:], line, label="path-class")
    if reason is not None or side is None or row is None:
        return reason
    key = (fields[0], side)
    if key in worst:
        return f"duplicate path-class record: {line!r}"
    worst[key] = row
    return None


def _split_count_row(kind: str, fields: list[str]) -> tuple[str | None, str, list[str]]:
    """``(bucket, side, values)`` of one well-shaped count row: only
    ``COUNT`` names its class; ``TOTAL`` has no bucket (``None``)."""
    if kind == "TOTAL":
        return None, fields[0], fields[1:]
    if kind == "COUNT":
        return fields[0], fields[1], fields[2:]
    return OUTSIDE, fields[0], fields[1:]


#: Count row kind -> (its field count, the buckets it may name); the keys
#: are also the block's count row kinds.
_COUNT_SHAPES = {
    "COUNT": (5, CLASSES),
    "OUTSIDE": (3, (OUTSIDE,)),
    "TOTAL": (4, (None,)),
}


def _count_values(values: list[str]) -> list[int] | None:
    """A count row's columns as non-negative integers, or ``None`` when one
    is not: ASCII digits only (``str.isdigit`` also accepts superscripts),
    within the interpreter's integer digit limit."""
    if not all(part.isascii() and part.isdigit() for part in values):
        return None
    try:
        return [int(part) for part in values]
    except ValueError:
        return None


def _apply_count_row(
    kind: str, fields: list[str], line: str, counts: _Counts, totals: _Totals
) -> str | None:
    """Fold one ``COUNT`` / ``OUTSIDE`` / ``TOTAL`` row into ``counts`` (by
    bucket and side) or ``totals`` (by side). A row of the wrong width, or
    one naming an unknown bucket or side, is a malformed record; a repeated
    key a duplicate; a non-integer value a malformed count; more violating
    than timed endpoints an impossible one. Each is a ``reason`` string, else
    ``None``."""
    width, buckets = _COUNT_SHAPES[kind]
    if len(fields) != width:
        return f"malformed path-class record: {line!r}"
    bucket, side, values = _split_count_row(kind, fields)
    if side not in _SIDE_KEYS or bucket not in buckets:
        return f"malformed path-class record: {line!r}"
    if (side in totals) if bucket is None else ((bucket, side) in counts):
        return f"duplicate path-class record: {line!r}"
    numbers = _count_values(values)
    if numbers is None:
        columns = _TOTAL_COLUMNS if bucket is None else _COUNT_ROWS[bucket]
        return f"malformed path-class {'/'.join(columns)} count: {line!r}"
    if bucket is None:
        totals[side] = numbers
    elif numbers[-1] > numbers[-2]:
        return f"impossible path-class violating count: {line!r}"
    else:
        counts[(bucket, side)] = numbers
    return None


def _apply_row(
    line: str, counts: _Counts, totals: _Totals, worst: _Worst
) -> str | None:
    """Fold one ``COUNT`` / ``OUTSIDE`` / ``TOTAL`` / ``PATH`` row of the
    block into the three maps; return a failure reason when the row is bad
    or repeated, else ``None``. A line that is no row of this block (stray
    engine warnings) is ignored -- it can never be mistaken for a count."""
    kind, *fields = line.split("\t")
    if kind == "PATH":
        return _apply_path_row(fields, line, worst)
    if kind in _COUNT_SHAPES:
        return _apply_count_row(kind, fields, line, counts, totals)
    return None


def _incomplete(counts: _Counts, totals: _Totals, worst: _Worst) -> str | None:
    """Why the rows that arrived do not form a whole block, or ``None``:
    every bucket and side has one count row, both sides a total, and a
    bucket's side a worst path exactly when it timed anything."""
    for side in _SIDE_KEYS:
        if side not in totals:
            return f"path-class records incomplete: no total for {side}"
        for name in _BUCKETS:
            if (name, side) not in counts:
                return f"path-class records incomplete: no count for {name}/{side}"
            timed = counts[(name, side)][-2]
            if ((name, side) in worst) != (timed > 0):
                return f"path-class records incomplete: {name}/{side} has " + (
                    "a worst path but no timed endpoint"
                    if timed == 0
                    else "a timed endpoint but no worst path"
                )
    return None


def _inconsistencies(counts: _Counts, totals: _Totals) -> list[str]:
    """Where the engine's own figures disagree: a class timing more
    endpoints than the structural walk finds reachable, or the launch queries
    and the unqualified query not timing the same endpoints."""
    reasons: list[str] = []
    for side, key in _SIDE_KEYS.items():
        for name in CLASSES:
            reachable, timed, _violating = counts[(name, side)]
            if timed > reachable:
                reasons.append(
                    f"{name}.{key}: {timed} endpoints timed exceed "
                    f"{reachable} reachable"
                )
        timed, covered, missed = totals[side]
        if missed or covered != timed:
            reasons.append(
                f"{key}: the launch queries timed {covered} endpoints and missed "
                f"{missed} of the {timed} the session timed"
            )
    return reasons


def _path_class_block(stdout: str) -> dict[str, Any]:
    """``path_classes`` for one session (issue #11747): ``status`` is ``"ok"``
    when the rows parsed and agree with each other, ``"inconsistent"`` with
    a ``reason`` when they do not (:func:`_inconsistencies`) and the counts
    still reported, or ``"unavailable"`` with a ``reason`` when the block is
    absent, reports an engine error, or is malformed or incomplete -- then
    every count is ``null`` and nothing is partially reported."""
    block = _extract_block(stdout, _PATH_CLASSES_BEGIN, _PATH_CLASSES_END)
    if block is None:
        return _unavailable("path-class records absent from engine output")
    counts: _Counts = {}
    totals: _Totals = {}
    worst: _Worst = {}
    for line in block.splitlines():
        if line.startswith("ERROR\t"):
            return _unavailable(
                "engine path-class introspection failed: " + line[len("ERROR\t") :]
            )
        reason = _apply_row(line, counts, totals, worst)
        if reason is not None:
            return _unavailable(reason)
    reason = _incomplete(counts, totals, worst)
    if reason is not None:
        return _unavailable(reason)
    reasons = _inconsistencies(counts, totals)
    return {
        "status": "inconsistent" if reasons else "ok",
        "reason": "; ".join(reasons) if reasons else None,
        **{
            name: {
                key: _side_record(
                    counts[(name, side)],
                    _path_group_entry(worst[(name, side)])
                    if (name, side) in worst
                    else None,
                )
                for side, key in _SIDE_KEYS.items()
            }
            for name in _BUCKETS
        },
    }


def _path_class_corner_field(stdout: str, report_path_classes: bool) -> dict[str, Any]:
    """The ``{name: value}`` fragment ``post_route_sta`` folds into its
    per-corner fields: ``{"path_classes": ...}`` when the request set
    ``report_path_classes``, ``{}`` when it did not -- so the caller needs
    no branch of its own and an unrequested corner's fields stay
    byte-identical."""
    if not report_path_classes:
        return {}
    return {"path_classes": _path_class_block(stdout)}
