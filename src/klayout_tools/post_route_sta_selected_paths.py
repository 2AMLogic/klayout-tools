"""Selected-path queries for ``klt sta``: the ``constraints.report_paths``
request field (issue #10679), the ``selected_paths`` response key it produces,
and the Tcl both sides need.

``report_ports``, ``report_instances`` and ``violating_endpoints`` each return
the worst path per port, instance side or endpoint, so a path that is worse
than its neighbours at neither end is in no field. An entry here names both
ends and gets the worst setup and hold path between them. It selects paths
with the ``constraints.multicycle_paths`` keys
(:mod:`klayout_tools._sta_path_selectors`) and takes no ``setup``/``hold``
multiplier: the query declares no exception and adds no engine session.

Two blocks join the main session. :func:`selected_path_resolution_lines`
resolves the selectors before any timing is reported, so a rejected entry stops
the session. :func:`selected_path_lines` queries the resolved objects among the
other path reports: after ``read_spef``, with every requested exception applied.

A selection the design does not connect is ``no_paths``, where the same entry
under ``multicycle_paths`` is a request error: an exception on nothing is a
mistake, a question about nothing has an answer. There is no per-selection
aggregate to cross-check, so ``consistent_with_aggregate`` stays ``null`` and
``status`` is never ``"inconsistent"``, exactly as for ``port_paths``.

Without ``report_paths`` (or with ``[]``) there is no Tcl and no
``selected_paths`` key: the generated script is byte-identical to a request
without the field. Nothing here imports ``post_route_sta``, so there is no
import cycle.

Worst-*N* paths (issue #11198)
-----------------------------

An entry with ``max_paths`` asks for up to *N* worst paths per side instead
of one, each with its own stage table, and ``from_registers`` / ``to_registers``
name every clocked register that is not a hard macro at an end. Such an entry
(:func:`worst_path_entries`) is resolved by the same resolution block (its
third form) but queried by :func:`worst_path_lines` instead of the one-record
query, over **data pins**: a register end is its instance's input pins that
are neither clock pins nor asynchronous set/reset pins, so no ``recovery`` /
``removal`` row is among its paths.
Rows from every path group are merged, sorted worst first (engine order on
ties), cut to one per endpoint and to *N*, and only then printed -- every
value is copied out of the path ends before the first ``report_checks``,
which on the pinned engine invalidates them (reading one afterwards
segfaults).

Engine facts, measured on OpenROAD 26Q3-1510 (sky130A ``tt_025C_1v80`` and
ihp ``sg13g2``):

- ``all_registers -data_pins`` also returns the asynchronous set/reset pins;
  ``all_registers -async_pins`` names them, so data pins are the difference.
- ``find_timing_paths`` returns its path ends in path-group order, not slack
  order, with ``-group_path_count N -endpoint_path_count 1`` giving up to N
  per group and one per endpoint.
- The engine's ``lsort`` has no ``-stable``; ties are kept by a sequence
  number (:func:`worst_path_lines`' comparator).
- ``find_timing_paths`` returns its path ends in path-group order, not slack
  order; the block merges, sorts and cuts them before anything is printed.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_int
from ._sta_path_selectors import (
    SelectionField,
    endpoint_flag,
    resolution_lines,
    selection_request_error,
    selection_words,
    selector_fields,
    validate_selections,
)
from ._sta_register_ends import has_register_endpoint
from ._sta_request_diag import extract_block as _extract_block
from ._tcl import tcl_literal as _tcl_literal
from .post_route_sta_errors import PostRouteStaError
from .post_route_sta_path_groups import (
    _empty_path_record,
    _worst_path_record,
    parse_path_fields,
)
from .post_route_sta_register_nets import note_path_pins
from .post_route_sta_stages import (
    STAGE_REPORT_CHECKS,
    _parse_path_stage_region,
    _unavailable_stage_block,
    parse_stage_units,
    units_lines,
)

#: ``constraints.report_paths`` as a path-selecting request field.
REPORT_PATHS_FIELD = SelectionField(
    name="constraints.report_paths",
    tcl="klt_spath",
    row="SPATHERR",
    begin="===KLT_STA_SPATHERR_BEGIN===",
    end="===KLT_STA_SPATHERR_END===",
    purpose="a timed path",
)

#: Brackets the selected-path records (:func:`selected_path_lines`). Per entry,
#: one ``SPATH\t<index>\t<max|min>\t<check_role>\t<slack_s>\t<startpoint>\t
#: <endpoint>`` row per path group and side the engine found a path for, or an
#: ``ERROR\t<index>\t<message>`` row when that entry's query failed.
SELECTED_PATHS_BEGIN = "===KLT_STA_SELECTED_PATHS_BEGIN==="
SELECTED_PATHS_END = "===KLT_STA_SELECTED_PATHS_END==="

#: Issue #11198: the per-entry bound on the paths each side reports.
MAX_PATHS_KEY = "max_paths"

#: The documented upper limit of :data:`MAX_PATHS_KEY`: every kept path costs
#: one ``report_checks`` per side, so the bound also bounds the session.
MAX_PATHS = 100

#: Issue #11198: brackets the worst-*N* records (:func:`worst_path_lines`).
#: Per entry, up to ``WPATH\t<index>\t<k>\t<max|min>\t<check_role>\t
#: <slack_s>\t<startpoint>\t<endpoint>`` rows per side in rank order, then
#: one ``WSTAGE\t<index>\t<k>\t<side>\tBEGIN`` / ``...\tEND`` region per
#: row (``...\tERROR\t<message>`` when its table failed), or an ``ERROR\t
#: <index>\t<message>`` row when the entry's query failed.
WORST_PATHS_BEGIN = "===KLT_STA_SELECTED_WORST_PATHS_BEGIN==="
WORST_PATHS_END = "===KLT_STA_SELECTED_WORST_PATHS_END==="

#: One entry's parsed ``{"max": [...], "min": [...]}`` rows, or ``None`` with
#: the reason its query is unusable.
_EntryRows = tuple[dict[str, list[dict[str, Any]]] | None, str | None]

_SIDES = (("setup", "max"), ("hold", "min"))


def _validate_entry_extras(entry: dict[str, Any], field: str) -> dict[str, Any]:
    """``max_paths`` (issue #11198): optional integer in ``[1, MAX_PATHS]``
    (``bool`` excluded, as for ``max_violating_endpoints``); omitted means
    the one-record query."""
    value = entry.get(MAX_PATHS_KEY)
    if value is None:
        return {}
    label = f"{field}.{MAX_PATHS_KEY}"
    if not is_int(value):
        raise PostRouteStaError(f"{label} must be an integer")
    if not 1 <= value <= MAX_PATHS:
        raise PostRouteStaError(f"{label} must be between 1 and {MAX_PATHS}")
    return {MAX_PATHS_KEY: value}


def validate_report_paths(constraints: dict[str, Any]) -> list[dict[str, Any]] | None:
    """``constraints.report_paths``: optional list of path selections. Returns
    the normalized entries (each carrying its request ``index``), or ``None``
    when the field is omitted *or* empty. Issue #11198: an entry may also
    carry ``max_paths`` and name ``from_registers`` / ``to_registers``."""
    entries = validate_selections(
        constraints,
        REPORT_PATHS_FIELD,
        extra_keys=(MAX_PATHS_KEY,),
        validate_extra=_validate_entry_extras,
        register_endpoints=True,
    )
    return entries


def worst_path_entries(entries: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """The entries :func:`worst_path_lines` resolves and queries (issue
    #11198): those with a bound or a ``*_registers`` end. Their records come
    from that block alone, so the one-record query never reports them."""
    return [
        entry
        for entry in entries or ()
        if MAX_PATHS_KEY in entry or has_register_endpoint(entry)
    ]


def _single_entries(entries: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """The entries the one-record query handles: every entry
    :func:`worst_path_entries` leaves, i.e. pattern selectors without a
    bound."""
    return [
        entry for entry in entries or () if entry not in worst_path_entries(entries)
    ]


def selected_path_resolution_lines(
    entries: list[dict[str, Any]] | None, macro_cells: list[str] | None = None
) -> list[str]:
    """Resolve every entry's selectors, ending the session on a rejected
    one (:func:`check_selected_path_errors`). No lines without entries.
    ``macro_cells`` (issue #11198) are the ``request.macros`` cell names a
    ``*_registers`` end leaves out."""
    if not entries:
        return []
    return resolution_lines(
        entries, REPORT_PATHS_FIELD, register_cells=list(macro_cells or [])
    )


def selected_path_lines(entries: list[dict[str, Any]] | None) -> list[str]:
    """The worst setup (``max``) and hold (``min``) path of each entry the
    one-record query handles (:func:`_single_entries`), marker-delimited; no
    lines without them (issue #11198: bounded and ``*_registers`` entries are
    queried by :func:`worst_path_lines`).

    ``-group_path_count 1 -endpoint_path_count 1`` bounds the output by
    (entries x path groups x 2), never by design size. The objects are the ones
    :func:`selected_path_resolution_lines` stored, never a re-parsed name, and
    are never empty -- so a query cannot widen to a design-wide search. Every
    entry is ``catch``-wrapped on its own: a failed query is that entry's
    ``ERROR`` row, never a fabricated path."""
    entries = _single_entries(entries)
    if not entries:
        return []
    tcl = REPORT_PATHS_FIELD.tcl
    lines = [f'puts "{SELECTED_PATHS_BEGIN}"']
    for entry in entries:
        index = entry["index"]
        lines += [
            "if {[catch {",
            f"    foreach {tcl}_side {{max min}} {{",
            f"        foreach klt_pe [find_timing_paths {selection_words(entry, tcl)} "
            f"-path_delay ${tcl}_side -group_path_count 1 -endpoint_path_count 1] {{",
            f'            puts "SPATH\\t{index}\\t${tcl}_side\\t[$klt_pe check_role]\\t'
            "[$klt_pe slack]\\t[get_full_name [get_property $klt_pe startpoint]]\\t"
            '[get_full_name [get_property $klt_pe endpoint]]"',
            f"            {note_path_pins('klt_pe')}",
            "        }",
            "    }",
            f"}} {tcl}_error]}} {{",
            f'    puts "ERROR\\t{index}\\t'
            f'[string map [list \\n {{ }} \\t {{ }}] ${tcl}_error]"',
            "}",
        ]
    lines.append(f'puts "{SELECTED_PATHS_END}"')
    return lines


def check_selected_path_errors(stdout: str) -> None:
    """Raise the request error of a session that stopped on a rejected
    ``report_paths`` selector; a session without that block passes."""
    error = selection_request_error(stdout, REPORT_PATHS_FIELD)
    if error is not None:
        raise PostRouteStaError(error)


# --------------------------------------------------------------------------- #
# Worst-N paths over data pins (issue #11198)
# --------------------------------------------------------------------------- #


def _end_kind(entry: dict[str, Any], side: str) -> str:
    if f"{side}_registers" in entry:
        return "regs"
    return "port" if f"{side}_port" in entry else "cells"


def _to_lines(entry: dict[str, Any], tcl: str) -> list[str]:
    """The Tcl lines setting ``klt_wn_to``, the entry's ``-to`` objects:
    register cells resolved to their data pins (a ``*_registers`` end, or
    the register cells a ``to`` pattern matched), explicit pins and ports as
    the resolution block stored them."""
    index, kind = entry["index"], _end_kind(entry, "to")
    if kind == "port":
        return [f"    set klt_wn_to ${tcl}_to({index})"]
    if kind == "regs":
        cells = f"${tcl}_to({index})"
        return [f"    set klt_wn_to [klt_wn_data_pins {cells}]"]
    resolved = f"[klt_spath_end_objs {_tcl_literal(entry['to'])}]"
    return [
        f"    set klt_wn_regs [lindex {resolved} 0]",
        f"    set klt_wn_pins [lindex {resolved} 2]",
        "    set klt_wn_to [concat [klt_wn_data_pins $klt_wn_regs] $klt_wn_pins]",
    ]


def worst_path_lines(entries: list[dict[str, Any]] | None) -> list[str]:
    """The worst-*N* records of every :func:`worst_path_entries` entry (issue
    #11198), marker-delimited; **no lines at all** without one, so a request
    without the opt-in is byte-identical.

    Per entry and side: ``find_timing_paths -from <the resolved objects>
    [-through ...] -to <the resolved objects> -path_delay <side>
    -group_path_count N -endpoint_path_count 1`` -- the objects the
    resolution block stored, except that register cells at the ``to`` end
    (a ``to`` pattern's, or a ``*_registers`` end's) become their data pins
    (:func:`_to_lines`). Output is bounded by (entries x path groups x N x
    2), never by design size. The rows are merged over the path groups,
    sorted worst first with the engine's order kept on ties, cut to one per
    endpoint and to N, and
    only then printed and resolved into stage tables -- every value is copied
    into the row first. A register list that resolved to nothing asks nothing
    (the engine refuses an empty ``-from``/``-to``): that is ``no_paths``, not
    a failed query. Each entry is ``catch``-wrapped; a stage table that fails
    is that row's ``unavailable`` block."""
    handled = worst_path_entries(entries)
    if not handled:
        return []
    tcl = REPORT_PATHS_FIELD.tcl
    lines = [f'puts "{WORST_PATHS_BEGIN}"', *units_lines(), *_WORST_PATH_PROCS]
    for entry in handled:
        index, n = entry["index"], entry.get(MAX_PATHS_KEY, 1)
        from_objs = f"${tcl}_from({index})"
        through = (
            f" -through ${tcl}_thr({index})" if entry["through"] is not None else ""
        )
        lines += [
            "if {[catch {",
            f"    set klt_wn_from {from_objs}",
            *_to_lines(entry, tcl),
            "    foreach klt_stage_side {max min} {",
            "        set klt_wn_rows($klt_stage_side) {}",
            "        set klt_wn_candidates {}",
            "        set klt_wn_seq 0",
            "        if {[llength $klt_wn_from] > 0 && [llength $klt_wn_to] > 0} {",
            "            foreach klt_pe [find_timing_paths "
            f"{endpoint_flag(entry, 'from')} $klt_wn_from{through} "
            f"{endpoint_flag(entry, 'to')} $klt_wn_to "
            f"-path_delay $klt_stage_side -group_path_count {n} "
            "-endpoint_path_count 1] {",
            "                lappend klt_wn_candidates [list [$klt_pe slack] "
            "$klt_wn_seq [$klt_pe check_role] "
            "[get_full_name [get_property $klt_pe startpoint]] "
            "[get_full_name [get_property $klt_pe endpoint]]]",
            f"                {note_path_pins('klt_pe')}",
            "                incr klt_wn_seq",
            "            }",
            "        }",
            "        set klt_wn_seen {}",
            "        foreach klt_wn_row [lsort -command klt_wn_compare "
            "$klt_wn_candidates] {",
            "            set klt_wn_end [lindex $klt_wn_row 4]",
            "            if {[lsearch -exact $klt_wn_seen $klt_wn_end] >= 0} "
            "{ continue }",
            "            lappend klt_wn_seen $klt_wn_end",
            "            lappend klt_wn_rows($klt_stage_side) $klt_wn_row",
            f"            if {{[llength $klt_wn_rows($klt_stage_side)] >= {n}}} "
            "{ break }",
            "        }",
            "    }",
            "    foreach klt_stage_side {max min} {",
            "        set klt_wn_k 0",
            "        foreach klt_wn_row $klt_wn_rows($klt_stage_side) {",
            f'            puts "WPATH\\t{index}\\t$klt_wn_k\\t$klt_stage_side\\t'
            "[lindex $klt_wn_row 2]\\t[lindex $klt_wn_row 0]\\t"
            '[lindex $klt_wn_row 3]\\t[lindex $klt_wn_row 4]"',
            "            incr klt_wn_k",
            "        }",
            "    }",
            "    foreach klt_stage_side {max min} {",
            "        set klt_wn_k 0",
            "        foreach klt_wn_row $klt_wn_rows($klt_stage_side) {",
            "            set klt_wn_start [lindex $klt_wn_row 3]",
            "            set klt_wn_end [lindex $klt_wn_row 4]",
            f'            puts "WSTAGE\\t{index}\\t$klt_wn_k\\t$klt_stage_side'
            '\\tBEGIN"',
            "            if {[catch {report_checks "
            f"{endpoint_flag(entry, 'from')} $klt_wn_start{through} "
            f"{endpoint_flag(entry, 'to')} $klt_wn_end {STAGE_REPORT_CHECKS} "
            "} klt_wn_msg]} {",
            f'                puts "WSTAGE\\t{index}\\t$klt_wn_k\\t$klt_stage_side'
            '\\tERROR\\t[string map [list \\n { } \\t { }] $klt_wn_msg]"',
            "            } else {",
            f'                puts "WSTAGE\\t{index}\\t$klt_wn_k\\t$klt_stage_side'
            '\\tEND"',
            "            }",
            "            incr klt_wn_k",
            "        }",
            "    }",
            "} klt_wn_error]} {",
            f'    puts "ERROR\\t{index}\\t'
            '[string map [list \\n { } \\t { }] $klt_wn_error]"',
            "}",
        ]
    lines.append(f'puts "{WORST_PATHS_END}"')
    return lines


#: The procs the block defines once. ``klt_wn_data_pins`` is a register
#: list's input pins that are neither clock nor asynchronous set/reset pins
#: (``all_registers -async_pins`` names the latter; ``-data_pins`` also
#: returns them, measured on OpenROAD 26Q3-1510); ``klt_wn_compare`` orders
#: rows by slack with the engine's order kept on ties (the engine's ``lsort``
#: has no ``-stable``).
_WORST_PATH_PROCS = [
    "proc klt_wn_data_pins {klt_cells} {",
    "    set klt_async {}",
    "    foreach klt_p [all_registers -async_pins] { "
    "lappend klt_async [get_full_name $klt_p] }",
    "    set klt_pins {}",
    "    foreach klt_c $klt_cells {",
    "        foreach klt_p [get_pins -of_objects $klt_c] {",
    '            if {[get_property $klt_p direction] ne "input"} { continue }',
    "            if {[get_property $klt_p is_clock]} { continue }",
    "            if {[lsearch -exact $klt_async [get_full_name $klt_p]] >= 0} "
    "{ continue }",
    "            lappend klt_pins $klt_p",
    "        }",
    "    }",
    "    return $klt_pins",
    "}",
    "proc klt_wn_compare {a b} {",
    "    set klt_d [expr {[lindex $a 0] - [lindex $b 0]}]",
    "    if {$klt_d < 0} { return -1 }",
    "    if {$klt_d > 0} { return 1 }",
    "    return [expr {[lindex $a 1] < [lindex $b 1] ? -1 : 1}]",
    "}",
]


def parse_selected_path_rows(
    stdout: str, entries: list[dict[str, Any]]
) -> list[_EntryRows]:
    """Each entry's rows from :func:`selected_path_lines`' block, in request
    order: ``(rows, None)``, or ``(None, reason)`` when its query failed, one
    of its rows was malformed, or the block is absent -- so an entry is never
    partially reported, and its siblings still are. Lines that are neither
    ``SPATH`` nor ``ERROR`` rows (stray engine warnings) are ignored."""
    block = _extract_block(stdout, SELECTED_PATHS_BEGIN, SELECTED_PATHS_END)
    if block is None:
        return [(None, "selected-path records absent from engine output")] * len(
            entries
        )
    parsed: dict[str, _EntryRows] = {
        str(entry["index"]): ({"max": [], "min": []}, None) for entry in entries
    }
    for line in block.splitlines():
        kind, *fields = line.split("\t")
        if kind not in ("SPATH", "ERROR") or not fields:
            continue
        rows, _ = parsed.get(fields[0], (None, None))
        if rows is None:  # not an entry of this request, or already failed
            continue
        if kind == "ERROR":
            message = " ".join(fields[1:]).strip()
            parsed[fields[0]] = (None, f"engine path query failed: {message}")
            continue
        side, row, reason = parse_path_fields(fields[1:], line, label="selected path")
        if side is None or row is None:
            parsed[fields[0]] = (None, reason)
        else:
            rows[side].append(row)
    return list(parsed.values())


# --------------------------------------------------------------------------- #
# Parsing the worst-N block
# --------------------------------------------------------------------------- #

#: One kept row's stage region: its ``report_checks`` lines, or the engine's
#: error message as a one-line list (the row's own ``unavailable`` reason).
_Region = tuple[list[str], str | None]

#: One entry's parsed worst-N block: ``({"max": [...], "min": [...]},
#: {(k, side): region}, reason_or_None)``.
_WorstEntry = tuple[
    dict[str, list[dict[str, Any]]], dict[tuple[int, str], _Region], str | None
]


def _worst_entry(parsed: dict[str, _WorstEntry], index: str) -> _WorstEntry:
    """The parsed state of entry ``index``, created on first sight."""
    return parsed.setdefault(index, ({"max": [], "min": []}, {}, None))


def _stage_marker(
    parsed: dict[str, _WorstEntry],
    current: tuple[str, int, str] | None,
    parts: list[str],
) -> tuple[str, int, str] | None:
    """Apply one ``WSTAGE`` marker row and return the region now open: a
    ``BEGIN`` opens its row's region unless the entry already failed, ``END``
    closes the open one, ``ERROR`` marks the open one as the engine's
    failure."""
    index, side = parts[1], parts[3]
    if parts[4] == "BEGIN":
        if _worst_entry(parsed, index)[2] is not None:
            return None
        k = int(parts[2]) if parts[2].isdigit() else -1
        parsed[index][1][(k, side)] = ([], None)
        return (index, k, side)
    if current is None:
        return None
    if parts[4] == "ERROR":
        index, k, side = current
        parsed[index][1][(k, side)] = ([], " ".join(parts[5:]).strip())
    return None


def _worst_row(parsed: dict[str, _WorstEntry], parts: list[str], line: str) -> None:
    """Apply one ``WPATH`` or ``ERROR`` row outside any region: a malformed
    ``WPATH`` row or an ``ERROR`` row fails its whole entry, never a
    sibling; a truncated row names no entry."""
    if parts[0] not in ("ERROR", "WPATH") or len(parts) < 2:
        return
    rows, _, _ = _worst_entry(parsed, parts[1])
    if parts[0] == "ERROR":
        message = " ".join(parts[2:]).strip()
        parsed[parts[1]] = (rows, {}, f"engine path query failed: {message}")
        return
    side, row, reason = parse_path_fields(parts[3:], line, label="worst path")
    if side is None or row is None:
        parsed[parts[1]] = ({"max": [], "min": []}, {}, reason)
    elif parsed[parts[1]][2] is None:
        rows[side].append({**row, "k": int(parts[2])})


def _parse_worst_block(stdout: str) -> dict[str, _WorstEntry] | None:
    """``{index: entry}`` from :func:`worst_path_lines`' block, or ``None``
    when the block is absent. A malformed ``WPATH`` row or an ``ERROR`` row
    fails its whole entry, never a sibling. A region marker is always a
    marker, even when an earlier region was never closed (a session that
    died mid-table); the lines between a row's markers are its table."""
    block = _extract_block(stdout, WORST_PATHS_BEGIN, WORST_PATHS_END)
    if block is None:
        return None
    parsed: dict[str, _WorstEntry] = {}
    current: tuple[str, int, str] | None = None
    for line in block.splitlines():
        parts = line.split("\t")
        if parts[0] == "WSTAGE" and len(parts) >= 5 and parts[3] in ("max", "min"):
            current = _stage_marker(parsed, current, parts)
        elif current is not None:
            parsed[current[0]][1][(current[1], current[2])][0].append(line)
        else:
            _worst_row(parsed, parts, line)
    return parsed


def _rank(rows: list[dict[str, Any]], bound: int) -> list[dict[str, Any]]:
    """``rows`` worst first (engine order on ties), one per endpoint, cut to
    ``bound`` -- the same reduction the Tcl block already did, re-applied so
    the contract does not depend on the engine's ``lsort``."""
    kept: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in sorted(rows, key=lambda row: row["slack_ns"]):
        if row["endpoint"] in seen:
            continue
        seen.add(row["endpoint"])
        kept.append(row)
        if len(kept) >= bound:
            break
    return kept


def worst_path_records(
    stdout: str, entries: list[dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    """``{index: {setup, hold[, worst_paths]}}`` for every
    :func:`worst_path_entries` entry (issue #11198): its worst data path per
    side in the ``worst_*_path`` shape, and -- with a bound -- the
    ``worst_paths`` block of up to N rows per side, worst first, each with
    its own ``stages`` block (gated exactly like ``report_path_stages``). An
    absent block, an engine error or a malformed row is ``"unavailable"``
    with a ``reason``; a side with no path is ``no_paths`` / an empty list."""
    parsed = _parse_worst_block(stdout)
    units = parse_stage_units(
        _extract_block(stdout, WORST_PATHS_BEGIN, WORST_PATHS_END) or ""
    )
    records: dict[int, dict[str, Any]] = {}
    for entry in entries:
        index, bound = entry["index"], entry.get(MAX_PATHS_KEY, 1)
        rows: dict[str, list[dict[str, Any]]] | None
        regions: dict[tuple[int, str], _Region]
        reason: str | None
        if parsed is None:
            rows, regions, reason = (
                None,
                {},
                "worst-path records absent from engine output",
            )
        else:
            rows, regions, reason = parsed.get(
                str(index), ({"max": [], "min": []}, {}, None)
            )
        block: dict[str, Any]
        if rows is None or reason is not None:
            sides = {
                name: _empty_path_record("unavailable", reason) for name, _ in _SIDES
            }
            block = {"status": "unavailable", "reason": reason, "setup": [], "hold": []}
        else:
            ranked = {side: _rank(rows[side], bound) for _, side in _SIDES}
            records_with_stages = {}
            for name, side in _SIDES:
                listed = []
                for row in ranked[side]:
                    record = _worst_path_record([row], None)
                    region = regions.get((row["k"], side))
                    if region is None:
                        stages = _unavailable_stage_block(
                            "no stage report for this path"
                        )
                    else:
                        lines, error = region
                        stages = (
                            _unavailable_stage_block(
                                f"engine stage report failed: {error}"
                            )
                            if error
                            else _parse_path_stage_region(lines, record, side, units)
                        )
                    record["stages"] = stages
                    listed.append(record)
                records_with_stages[name] = listed
            sides = {
                name: _worst_path_record([ranked[side][0]], None)
                if ranked[side]
                else _empty_path_record("no_paths", None)
                for name, side in _SIDES
            }
            block = {
                "status": "ok",
                "reason": None,
                **records_with_stages,
            }
        records[index] = {
            **sides,
            **({"worst_paths": block} if MAX_PATHS_KEY in entry else {}),
        }
    return records


def selected_paths_corner_field(
    stdout: str, entries: list[dict[str, Any]] | None
) -> dict[str, Any]:
    """The ``{name: value}`` fragment ``post_route_sta`` folds into its
    per-corner fields: ``{"selected_paths": [...]}``, one record per entry in
    request order -- its selector keys as requested, then the worst ``setup``
    and ``hold`` record -- or ``{}`` when the request named none. Issue
    #11198: an entry with a bound or a ``*_registers`` end takes its records
    from :func:`worst_path_records` instead, and with a bound also carries
    ``max_paths`` and ``worst_paths``."""
    if not entries:
        return {}
    records: dict[int, dict[str, Any]] = {}
    singles = _single_entries(entries)
    for entry, (rows, reason) in zip(
        singles, parse_selected_path_rows(stdout, singles), strict=True
    ):
        sides = {
            name: _empty_path_record("unavailable", reason)
            if rows is None
            else _worst_path_record(rows[side], None)
            for name, side in _SIDES
        }
        records[entry["index"]] = sides
    records.update(
        {
            index: record
            for index, record in worst_path_records(
                stdout, worst_path_entries(entries)
            ).items()
        }
    )
    ordered = []
    for entry in entries:
        index = entry["index"]
        ordered.append(
            {
                "index": index,
                **selector_fields(entry, "from"),
                "through": entry["through"],
                **selector_fields(entry, "to"),
                **(
                    {MAX_PATHS_KEY: entry[MAX_PATHS_KEY]}
                    if MAX_PATHS_KEY in entry
                    else {}
                ),
                **records[index],
            }
        )
    return {"selected_paths": ordered}
