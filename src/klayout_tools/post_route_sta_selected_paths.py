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

Worst-*N* paths (issue #11198) live in
:mod:`klayout_tools.post_route_sta_worst_paths`: an entry with ``max_paths``
or a ``*_registers`` end takes its records from that module's block, which
:func:`selected_paths_corner_field` merges with the one-record query's.
"""

from __future__ import annotations

from typing import Any

from ._sta_path_selectors import (
    resolution_lines,
    selection_words,
    selector_fields,
    validate_selections,
)
from ._sta_request_diag import extract_block as _extract_block
from ._sta_selection_errors import selection_request_error
from .post_route_sta_errors import PostRouteStaError
from .post_route_sta_path_groups import (
    _empty_path_record,
    _worst_path_record,
    parse_path_fields,
)
from .post_route_sta_register_nets import note_path_pins
from .post_route_sta_worst_paths import (
    _SIDES,
    MAX_PATHS_KEY,
    REPORT_PATHS_FIELD,
    _validate_entry_extras,
    is_worst_path_entry,
    worst_path_entries,
    worst_path_records,
)

#: Brackets the selected-path records (:func:`selected_path_lines`). Per entry,
#: one ``SPATH\t<index>\t<max|min>\t<check_role>\t<slack_s>\t<startpoint>\t
#: <endpoint>`` row per path group and side the engine found a path for, or an
#: ``ERROR\t<index>\t<message>`` row when that entry's query failed.
SELECTED_PATHS_BEGIN = "===KLT_STA_SELECTED_PATHS_BEGIN==="
SELECTED_PATHS_END = "===KLT_STA_SELECTED_PATHS_END==="

#: One entry's parsed ``{"max": [...], "min": [...]}`` rows, or ``None`` with
#: the reason its query is unusable.
_EntryRows = tuple[dict[str, list[dict[str, Any]]] | None, str | None]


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


def _single_entries(entries: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """The entries the one-record query handles: every entry
    :func:`worst_path_entries` leaves, i.e. pattern selectors without a
    bound."""
    return [entry for entry in entries or () if not is_worst_path_entry(entry)]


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
