"""The stage table of each path group's worst path (issue #11855): the
``constraints.report_path_group_stages`` request field, the
``path_group_stages`` response block it adds, the Tcl that queries the engine
and the parser for what it prints.

``report_path_stages`` stages one path per side, the session's worst, and
``worst_paths_by_group`` names every group's worst path without its group or
its stages. The other way to a per-group table, ``report_paths``, is a search
between two selections and was reported as taking minutes per corner on a
large netlist. This block asks two queries per path group and side instead,
neither with a ``-from``.

Own module for the same reason :mod:`klayout_tools.post_route_sta_stages`
was: ``post_route_sta.py`` sits at its file-size ceiling. The stage tables
are read and gated by that module; nothing here imports ``post_route_sta``,
so there is no import cycle.

Engine facts, measured on OpenROAD 26Q3-1510 (sky130A):

- A path end carries no path group name, so each name of
  ``sta::path_group_names`` is queried on its own with ``-path_group [list
  $name]`` (a bare multi-word name such as ``gated clock`` splits into unknown
  names, which only warn and disable the filter).
- A design clock named like a built-in group (``asynchronous``) is listed
  twice, and one query by that name returns the worst path end of **both**
  groups. Each name is therefore queried once and every returned end is kept.
- ``report_checks -to <the end's own pin object> -path_group [list $name]``
  prints that path's table, top-level ports included.
- A later ``find_timing_paths`` or ``report_checks`` invalidates the path ends
  of an earlier query, so every value is copied out before the next query.
  The endpoint pin is a netlist object and stays valid.
"""

from __future__ import annotations

from typing import Any

from ._sta_request_diag import extract_block as _extract_block
from .post_route_sta_errors import PostRouteStaError
from .post_route_sta_path_groups import (
    _path_group_entry,
    _worst_path_record,
    parse_path_fields,
)
from .post_route_sta_register_nets import note_path_pins
from .post_route_sta_stage_fields import parse_stage_units, units_lines
from .post_route_sta_stages import (
    STAGE_REPORT_CHECKS,
    _parse_path_stage_region,
    _unavailable_stage_block,
)

#: Brackets the block (:func:`group_stage_lines`): the ``UNITS`` row, then per
#: path one ``GPATH\t<k>\t<max|min>\t<check_role>\t<slack_s>\t<startpoint>\t
#: <endpoint>\t<path_group>`` row followed by its ``report_checks`` output
#: between ``GSTAGE\t<k>\tBEGIN`` and ``GSTAGE\t<k>\tEND`` (or
#: ``GSTAGE\t<k>\tERROR\t<message>`` when the table failed), or one ``ERROR\t
#: <message>`` row when a path query failed.
GROUP_STAGES_BEGIN = "===KLT_STA_GROUP_STAGES_BEGIN==="
GROUP_STAGES_END = "===KLT_STA_GROUP_STAGES_END==="

_SIDES = (("setup", "max"), ("hold", "min"))

#: One row's stage region: its ``report_checks`` lines and the engine's error
#: message when the report failed.
_Region = tuple[list[str], str | None]


def _validate_report_path_group_stages(constraints: dict[str, Any]) -> bool:
    """``constraints.report_path_group_stages`` (issue #11855): optional
    boolean, ``False`` when the key is absent, so an unrequested session is
    byte-identical. A supplied value must be a JSON boolean; anything else,
    ``null`` included, is a request error."""
    field = "request.constraints.report_path_group_stages"
    value = constraints.get("report_path_group_stages", False)
    if not isinstance(value, bool):
        raise PostRouteStaError(f"{field} must be a boolean")
    return value


def group_stage_lines(enabled: bool) -> list[str]:
    """The worst path of every path group per side with its stage table,
    marker-delimited; **no lines at all** without ``enabled``, so an
    unrequested session is byte-identical.

    Every path is queried before the first table is printed. A group with no
    constrained path on a side adds no row. The number of queries is (path
    group names x 2 sides) plus one table per row, never a function of the
    design size, and they join the main session. A failed path query is one
    ``ERROR`` row (``status: "unavailable"``); a failed table is that row's
    own ``unavailable`` stages."""
    if not enabled:
        return []
    return [
        f'puts "{GROUP_STAGES_BEGIN}"',
        *units_lines(),
        "if {[catch {",
        "    set klt_gs_rows {}",
        "    foreach klt_stage_side {max min} {",
        "        set klt_gs_seen {}",
        "        foreach klt_gs_group [sta::path_group_names] {",
        "            if {[lsearch -exact $klt_gs_seen $klt_gs_group] >= 0} "
        "{ continue }",
        "            lappend klt_gs_seen $klt_gs_group",
        "            foreach klt_pe [find_timing_paths -path_delay "
        "$klt_stage_side -path_group [list $klt_gs_group] "
        "-group_path_count 1 -endpoint_path_count 1] {",
        "                lappend klt_gs_rows [list $klt_stage_side "
        "[$klt_pe check_role] [$klt_pe slack] "
        "[get_full_name [get_property $klt_pe startpoint]] "
        "[get_full_name [get_property $klt_pe endpoint]] "
        "$klt_gs_group [get_property $klt_pe endpoint]]",
        f"                {note_path_pins('klt_pe')}",
        "            }",
        "        }",
        "    }",
        "    set klt_gs_k 0",
        "    foreach klt_gs_row $klt_gs_rows {",
        "        lassign $klt_gs_row klt_stage_side klt_gs_role klt_gs_slack "
        "klt_gs_start klt_gs_end klt_gs_group klt_gs_to",
        '        puts "GPATH\\t$klt_gs_k\\t$klt_stage_side\\t$klt_gs_role\\t'
        '$klt_gs_slack\\t$klt_gs_start\\t$klt_gs_end\\t$klt_gs_group"',
        '        puts "GSTAGE\\t$klt_gs_k\\tBEGIN"',
        "        if {[catch {report_checks -to $klt_gs_to "
        f"-path_group [list $klt_gs_group] {STAGE_REPORT_CHECKS} }} klt_gs_msg]}} {{",
        '            puts "GSTAGE\\t$klt_gs_k\\tERROR\\t'
        '[string map [list \\n { } \\t { }] $klt_gs_msg]"',
        "        } else {",
        '            puts "GSTAGE\\t$klt_gs_k\\tEND"',
        "        }",
        "        incr klt_gs_k",
        "    }",
        "} klt_gs_error]} {",
        '    puts "ERROR\\t[string map [list \\n { } \\t { }] $klt_gs_error]"',
        "}",
        f'puts "{GROUP_STAGES_END}"',
    ]


def _parse_block(
    block: str,
) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, _Region], str | None]:
    """``([(side, row)], {k: region}, None)``, rows in engine order, or a
    ``reason`` for an ``ERROR`` row or a malformed ``GPATH`` row, so a bad
    block is never partially reported. A ``GSTAGE`` row is always a marker,
    even when an earlier region was never closed; lines outside a region that
    are no row (stray engine warnings) are ignored."""
    rows: list[tuple[str, dict[str, Any]]] = []
    regions: dict[str, _Region] = {}
    current: str | None = None
    for line in block.splitlines():
        parts = line.split("\t")
        if line.startswith("ERROR\t"):
            message = line[len("ERROR\t") :].strip()
            return [], {}, f"engine path-group introspection failed: {message}"
        if parts[0] == "GSTAGE" and len(parts) >= 3:
            current = None
            if parts[2] == "BEGIN":
                current = parts[1]
                regions[current] = ([], None)
            elif parts[2] == "ERROR" and parts[1] in regions:
                regions[parts[1]] = ([], " ".join(parts[3:]).strip())
        elif current is not None:
            regions[current][0].append(line)
        elif parts[0] == "GPATH":
            side, row, reason = parse_path_fields(
                parts[2:], line, label="path-group", extra_keys=("path_group",)
            )
            if side is None or row is None:
                return [], {}, reason
            rows.append((side, {**row, "k": parts[1]}))
    return rows, regions, None


def _stages(
    region: _Region | None,
    row: dict[str, Any],
    side: str,
    units: tuple[float | None, float | None],
) -> dict[str, Any]:
    """One row's ``stages`` block, gated exactly like
    ``report_path_stages``'."""
    if region is None:
        return _unavailable_stage_block("no stage report for this path")
    lines, error = region
    if error:
        return _unavailable_stage_block(f"engine stage report failed: {error}")
    return _parse_path_stage_region(lines, _worst_path_record([row], None), side, units)


def _path_group_stages(stdout: str) -> dict[str, Any]:
    """``path_group_stages`` for one session: ``{status, reason, setup,
    hold}``, each side's rows worst first (engine order on ties) in the
    ``worst_paths_by_group`` row shape plus ``path_group`` and ``stages``."""
    block = _extract_block(stdout, GROUP_STAGES_BEGIN, GROUP_STAGES_END)
    if block is None:
        reason: str | None = "path-group stage records absent from engine output"
    else:
        rows, regions, reason = _parse_block(block)
    if reason is not None:
        return {"status": "unavailable", "reason": reason, "setup": [], "hold": []}
    units = parse_stage_units(block or "")
    listed: dict[str, Any] = {}
    for name, side in _SIDES:
        ordered = sorted(
            (row for row_side, row in rows if row_side == side),
            key=lambda row: row["slack_ns"],
        )
        listed[name] = [
            {
                "path_group": row["path_group"],
                **_path_group_entry(row),
                "stages": _stages(regions.get(row["k"]), row, side, units),
            }
            for row in ordered
        ]
    return {"status": "ok", "reason": None, **listed}


def _group_stages_corner_field(stdout: str, enabled: bool) -> dict[str, Any]:
    """The ``{name: value}`` fragment ``post_route_sta`` folds into its
    per-corner fields: ``{"path_group_stages": ...}`` when requested, ``{}``
    when not, so an unrequested corner's fields stay byte-identical."""
    if not enabled:
        return {}
    return {"path_group_stages": _path_group_stages(stdout)}
