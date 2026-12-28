"""Per-path-class coverage for ``klt sta``: the
``constraints.report_path_classes`` request field, the ``path_classes``
response block it adds (issue #11747), the Tcl that queries the engine and
the parser for the rows.

Own module for the same reason :mod:`klayout_tools.post_route_sta_reg_to_reg`
was: ``post_route_sta.py`` sits at its file-size ceiling. Of the STA record
modules it imports only :mod:`klayout_tools.post_route_sta_path_groups`,
whose row builder and check-type spelling it reuses, and
:mod:`klayout_tools.post_route_sta_register_nets`; nothing here imports
``post_route_sta``, so there is no import cycle.

``setup_violation_count``, ``hold_violation_count`` and the two
``worst_*_path`` records reduce over every constrained path, so a failing
input path hides whether the paths between registers passed. This block
splits that population by **launch kind x capture kind** -- ``reg_to_reg``
(the population of ``reg_to_reg``, #10955), ``input_to_reg``,
``input_to_async`` and ``reg_to_output``, plus the complement
``outside_classes`` -- and, per side, counts the endpoints structurally
reachable, the endpoints timed and the violating ones, with the worst path
of each. ``docs/cli/sta.md`` "Path classes" has the membership rules.

Engine facts, measured on OpenROAD 26Q3-1510 (sky130A):

- ``all_registers -data`` lists the data pins **and** the async pins; a
  latch is a register. ``all_inputs`` includes the clock port
  (``-no_clocks`` removes it); an ``inout`` port is in ``all_inputs`` and
  ``all_outputs``.
- ``get_fanout -from <pins> -endpoints_only`` is a structural walk that
  stops at every timing endpoint and never crosses a register, has no
  ``-to``, and does *not* stop at a pin with an inferred clock-gating check
  (why ``outside_classes`` carries no reachable count). **An empty ``-from``
  crashes the engine (Signal 11, not a Tcl error)**, so nothing is asked
  for an empty start set.
- ``find_timing_paths -endpoint_path_count 1 -group_path_count
  1000000000`` returns one path end per timed endpoint; the default of
  one per path group returns a handful. An empty ``-from``/``-to`` is
  refused (``STA-0511``). A path that ``set_false_path`` cuts is absent
  from the path ends and still present in the fanout, which is what makes
  ``timed < reachable`` the signal of a cut.
- A path end's launch kind is ``[$startpoint is_top_level_port]`` for a
  port, else a startpoint whose cell is in ``all_registers -cells``.
"""

from __future__ import annotations

from typing import Any

from ._sta_request_diag import extract_block as _extract_block
from .post_route_sta_errors import PostRouteStaError as PostRouteStaError
from .post_route_sta_path_groups import _path_group_entry, parse_path_fields
from .post_route_sta_register_nets import note_path_pins

#: Issue #11747: brackets the rows :func:`_path_class_lines` emits -- one
#: ``COUNT\t<class>\t<max|min>\t<reachable>\t<timed>\t<violating>`` row per
#: class per side, ``OUTSIDE\t<side>\t<timed>\t<violating>`` and
#: ``TOTAL\t<side>\t<all>\t<classified>\t<union>`` per side, one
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

#: Row side (the engine's ``-path_delay`` value) -> response key.
_SIDE_KEYS = {"max": "setup", "min": "hold"}

#: ``-group_path_count`` that returns every endpoint's path end: a per-group
#: cap the engine requires to be at least 1, so a count no design reaches
#: enumerates everything.
_ALL_PATHS = 1000000000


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
#: side columns, with the pins noted for the register-net fields.
_PATH_ROW = (
    'puts "PATH\\t$klt_pc_bucket\\t$klt_pc_side\\t[$klt_pe check_role]\\t'
    "$klt_pc_slack\\t[get_full_name [get_property $klt_pe startpoint]]\\t"
    '[get_full_name [get_property $klt_pe endpoint]]"'
)


def _path_class_lines(report_path_classes: bool) -> list[str]:
    """Per-class coverage rows, marker-delimited (issue #11747); no lines
    at all without ``report_path_classes``, so an unrequested session is
    byte-identical.

    Reachability is structural and the same on both sides: per class, the
    endpoints of ``get_fanout`` from its start set that are in its endpoint
    set. Per side, each class's ``find_timing_paths -from <starts> -to
    <ends>`` path ends are reduced to distinct endpoints, then one
    unqualified query enumerates every timed path end of the session: those
    whose launch kind and endpoint no class describes are
    ``outside_classes``, and ``TOTAL`` carries the figures the parser
    cross-checks the classes against. Nothing is queried for an empty start
    or endpoint set (the engine refuses an empty ``-from``/``-to`` and
    crashes on an empty ``get_fanout``): an empty result, not a failed
    query. The block is ``catch``-wrapped, so a failure yields an ``ERROR``
    row (``status: "unavailable"``), never a fabricated count."""
    if not report_path_classes:
        return []
    classes = " ".join(CLASSES)
    return [
        f'puts "{_PATH_CLASSES_BEGIN}"',
        "if {[catch {",
        "    set klt_pc_starts(input_to_reg) [all_inputs -no_clocks]",
        "    set klt_pc_starts(input_to_async) $klt_pc_starts(input_to_reg)",
        "    set klt_pc_starts(reg_to_reg) [all_registers -output]",
        "    set klt_pc_starts(reg_to_output) $klt_pc_starts(reg_to_reg)",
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
        f"    foreach klt_pc_class {{{classes}}} {{",
        "        set klt_pc_reach($klt_pc_class) 0",
        "        if {[llength $klt_pc_starts($klt_pc_class)] == 0",
        "            || [llength $klt_pc_ends($klt_pc_class)] == 0} {",
        "            continue",
        "        }",
        "        set klt_pc_end_names [dict create]",
        "        foreach klt_pc_pin $klt_pc_ends($klt_pc_class) {",
        "            dict set klt_pc_end_names [get_full_name $klt_pc_pin] 1",
        "        }",
        "        set klt_pc_seen [dict create]",
        "        foreach klt_pc_pin [get_fanout -from $klt_pc_starts($klt_pc_class) "
        "-endpoints_only] {",
        "            set klt_pc_name [get_full_name $klt_pc_pin]",
        "            if {[dict exists $klt_pc_end_names $klt_pc_name]} {",
        "                dict set klt_pc_seen $klt_pc_name 1",
        "            }",
        "        }",
        "        set klt_pc_reach($klt_pc_class) [dict size $klt_pc_seen]",
        "    }",
        "    set klt_pc_regcells [dict create]",
        "    foreach klt_pc_cell [all_registers -cells] {",
        "        dict set klt_pc_regcells [get_full_name $klt_pc_cell] 1",
        "    }",
        "    set klt_pc_data_names [dict create]",
        "    foreach klt_pc_pin $klt_pc_ends(reg_to_reg) {",
        "        dict set klt_pc_data_names [get_full_name $klt_pc_pin] 1",
        "    }",
        "    set klt_pc_out_names [dict create]",
        "    foreach klt_pc_pin $klt_pc_ends(reg_to_output) {",
        "        dict set klt_pc_out_names [get_full_name $klt_pc_pin] 1",
        "    }",
        "    foreach klt_pc_side {max min} {",
        "        set klt_pc_union [dict create]",
        f"        foreach klt_pc_class {{{classes}}} {{",
        "            set klt_pc_timed [dict create]",
        "            set klt_pc_viol [dict create]",
        '            set klt_pc_worst ""',
        "            if {[llength $klt_pc_starts($klt_pc_class)] > 0",
        "                && [llength $klt_pc_ends($klt_pc_class)] > 0} {",
        "                foreach klt_pe [find_timing_paths "
        "-from $klt_pc_starts($klt_pc_class) -to $klt_pc_ends($klt_pc_class) "
        f"-path_delay $klt_pc_side -group_path_count {_ALL_PATHS} "
        "-endpoint_path_count 1] {",
        "                    set klt_pc_name [get_full_name "
        "[get_property $klt_pe endpoint]]",
        "                    dict set klt_pc_timed $klt_pc_name 1",
        "                    dict set klt_pc_union $klt_pc_name 1",
        "                    set klt_pc_slack [$klt_pe slack]",
        "                    if {$klt_pc_slack < 0} {",
        "                        dict set klt_pc_viol $klt_pc_name 1",
        "                    }",
        '                    if {$klt_pc_worst eq ""',
        "                        || $klt_pc_slack < [lindex $klt_pc_worst 0]} {",
        "                        set klt_pc_worst [list $klt_pc_slack $klt_pe]",
        "                    }",
        "                }",
        "            }",
        '            puts "COUNT\\t$klt_pc_class\\t$klt_pc_side\\t'
        "$klt_pc_reach($klt_pc_class)\\t[dict size $klt_pc_timed]\\t"
        '[dict size $klt_pc_viol]"',
        '            if {$klt_pc_worst ne ""} {',
        "                set klt_pc_bucket $klt_pc_class",
        "                set klt_pc_slack [lindex $klt_pc_worst 0]",
        "                set klt_pe [lindex $klt_pc_worst 1]",
        f"                {_PATH_ROW}",
        f"                {note_path_pins('klt_pe')}",
        "            }",
        "        }",
        "        set klt_pc_out_seen [dict create]",
        "        set klt_pc_out_viol [dict create]",
        '        set klt_pc_out_worst ""',
        "        set klt_pc_all 0",
        "        set klt_pc_classified 0",
        "        foreach klt_pe [find_timing_paths -path_delay $klt_pc_side "
        f"-group_path_count {_ALL_PATHS} -endpoint_path_count 1] {{",
        "            incr klt_pc_all",
        "            set klt_pc_ep_name [get_full_name "
        "[get_property $klt_pe endpoint]]",
        "            set klt_pc_start [get_property $klt_pe startpoint]",
        "            if {[catch {",
        "                if {[$klt_pc_start is_top_level_port]} {",
        "                    set klt_pc_launch port",
        "                } elseif {[dict exists $klt_pc_regcells [get_full_name "
        "[get_cells -of_objects $klt_pc_start]]]} {",
        "                    set klt_pc_launch reg",
        "                } else {",
        "                    set klt_pc_launch other",
        "                }",
        "            }]} {",
        "                set klt_pc_launch other",
        "            }",
        '            if {($klt_pc_launch eq "reg" || $klt_pc_launch eq "port")',
        "                && [dict exists $klt_pc_data_names $klt_pc_ep_name]} {",
        "                incr klt_pc_classified",
        "                continue",
        "            }",
        '            if {$klt_pc_launch eq "reg"',
        "                && [dict exists $klt_pc_out_names $klt_pc_ep_name]} {",
        "                incr klt_pc_classified",
        "                continue",
        "            }",
        "            dict set klt_pc_out_seen $klt_pc_ep_name 1",
        "            set klt_pc_slack [$klt_pe slack]",
        "            if {$klt_pc_slack < 0} {",
        "                dict set klt_pc_out_viol $klt_pc_ep_name 1",
        "            }",
        '            if {$klt_pc_out_worst eq ""',
        "                || $klt_pc_slack < [lindex $klt_pc_out_worst 0]} {",
        "                set klt_pc_out_worst [list $klt_pc_slack $klt_pe]",
        "            }",
        "        }",
        '        puts "OUTSIDE\\t$klt_pc_side\\t[dict size $klt_pc_out_seen]\\t'
        '[dict size $klt_pc_out_viol]"',
        '        if {$klt_pc_out_worst ne ""} {',
        f'            set klt_pc_bucket "{OUTSIDE}"',
        "            set klt_pc_slack [lindex $klt_pc_out_worst 0]",
        "            set klt_pe [lindex $klt_pc_out_worst 1]",
        f"            {_PATH_ROW}",
        f"            {note_path_pins('klt_pe')}",
        "        }",
        '        puts "TOTAL\\t$klt_pc_side\\t$klt_pc_all\\t$klt_pc_classified\\t'
        '[dict size $klt_pc_union]"',
        "    }",
        "} klt_pc_error]} {",
        '    puts "ERROR\\t[string map [list \\n { } \\t { }] $klt_pc_error]"',
        "}",
        f'puts "{_PATH_CLASSES_END}"',
    ]


#: Every bucket in response order.
_BUCKETS = (*CLASSES, OUTSIDE)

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
_TOTAL_COLUMNS = ("all", "classified", "union")


def _side_record(
    counts: list[int | None], worst: dict[str, Any] | None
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
    """``(bucket, side, values)`` of one well-shaped count row: a ``COUNT``
    row names its class before the side, ``OUTSIDE`` is the complement's,
    and ``TOTAL`` has no bucket (``None``)."""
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


def _apply_count_row(
    kind: str, fields: list[str], line: str, counts: _Counts, totals: _Totals
) -> str | None:
    """Fold one ``COUNT`` / ``OUTSIDE`` / ``TOTAL`` row into ``counts`` (by
    bucket and side) or ``totals`` (by side). A row of the wrong width, or
    one naming an unknown bucket or side, is a malformed record; a repeated
    key a duplicate; a non-integer value a malformed count. Each is a
    ``reason`` string, else ``None``."""
    width, buckets = _COUNT_SHAPES[kind]
    if len(fields) != width:
        return f"malformed path-class record: {line!r}"
    bucket, side, values = _split_count_row(kind, fields)
    if side not in _SIDE_KEYS or bucket not in buckets:
        return f"malformed path-class record: {line!r}"
    into, key = (totals, side) if bucket is None else (counts, (bucket, side))
    columns = _TOTAL_COLUMNS if bucket is None else _COUNT_ROWS[bucket]
    if key in into:
        return f"duplicate path-class record: {line!r}"
    if not all(part.isdigit() for part in values):
        return f"malformed path-class {'/'.join(columns)} count: {line!r}"
    into[key] = [int(part) for part in values]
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
    endpoints than the structural walk finds reachable, the classified and
    outside endpoints not adding up to the session's timed endpoints, or
    the class queries finding fewer endpoints than the unqualified query
    classifies into them."""
    reasons: list[str] = []
    for side, key in _SIDE_KEYS.items():
        all_count, classified, union = totals[side]
        for name in CLASSES:
            reachable, timed, _violating = counts[(name, side)]
            if timed > reachable:
                reasons.append(
                    f"{name}.{key}: {timed} endpoints timed exceed "
                    f"{reachable} reachable"
                )
        outside = counts[(OUTSIDE, side)][0]
        if classified + outside != all_count:
            reasons.append(
                f"{key}: {classified} classified plus {outside} outside "
                f"endpoints do not add up to {all_count} timed"
            )
        if union < classified:
            reasons.append(
                f"{key}: {classified} endpoints classified but only {union} "
                "found by the class queries"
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
