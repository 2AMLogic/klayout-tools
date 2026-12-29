"""The ``constraints.report_ports`` block of ``klt sta`` (issue #3042): the
request validator, the Tcl that asks the engine for each port's own worst
paths, and the parser that turns the rows into ``port_paths``. For the one
path end that supplies each record's ``slack_ns`` it also carries the data
arrival, transition, slew, launch clock and launch clock edge (issue #11786).

Split out of :mod:`klayout_tools.post_route_sta` and
:mod:`klayout_tools.post_route_sta_path_groups` to keep both under their
file-size ceilings; ``post_route_sta`` re-imports the names it uses.

Engine facts behind the #11786 values, measured on OpenROAD 26Q3-1510
(sky130A):

- ``PathEnd::data_arrival_time`` is the path report's ``data arrival time``
  in SI seconds. Clock-relative checks include the launch edge time, clock
  latency and any input delay. An absolute ``path_delays`` bound measures
  from the launch edge, excluding its time and, with ``ignore_clock_latency``,
  the launch clock latency. ``Path::arrival`` can omit the launch edge time
  even for a clock-relative check timed against a later edge.
- ``PathEnd::end_transition`` is ``^`` or ``v``, and ``Vertex::slew`` of the
  end vertex for that transition and side is the report's ``Slew`` column, in
  seconds.
- ``startpoint_clock`` is the launch clock object, or ``NULL``.
- No method gives the launch clock *edge*; the path's tag string does:
  ``<index> <scene> <^|v><max|min> <clock> <^|v> ...``. The last is the edge
  of the clock's own waveform -- ``v`` for a register behind a clock
  inverter, which the report spells ``clock clk' (rise edge)``.
- Every value is read before the next ``find_timing_paths``, which frees the
  previous path ends; reading a freed one crashes the engine.

The clock name and the tag are free text that may spell a block marker, and
some block readers find their markers anywhere in stdout. Both therefore cross
stdout as hex-encoded UTF-8.
"""

from __future__ import annotations

import re
from typing import Any

from . import post_route_sta_register_nets as _register_nets
from ._sta_request_diag import extract_block as _extract_block
from ._sta_request_diag import validate_name_list
from ._tcl import tcl_literal as _tcl_literal
from .post_route_sta_path_groups import (
    _empty_path_record,
    _worst_path_record,
    parse_path_fields,
)

#: Issue #3042: brackets the per-port worst-path records
#: (:func:`_port_path_lines`) a ``constraints.report_ports`` request emits.
#: Per requested port: one ``DIR\t<port>\t<direction>`` row, then
#: ``PATH\t<port>\t<max|min>\t<check_role>\t<slack_s>\t<startpoint>\t
#: <endpoint>\t<arrival_s>\t<end_transition>\t<slew_s>\t<launch_clock_hex>\t
#: <path_tag_hex>`` rows (an ``inout`` port contributes its ``-from`` and its
#: ``-to`` paths; a value the engine cannot give is an empty column), or a
#: single ``ERROR\t<port>\t<message>`` row when that port's query failed.
_PORT_PATHS_BEGIN = "===KLT_STA_PORT_PATHS_BEGIN==="
_PORT_PATHS_END = "===KLT_STA_PORT_PATHS_END==="

#: The fields issue #11786 adds to every ``setup``/``hold`` record of
#: ``port_paths``, as a record with no path carries them.
PORT_ARRIVAL_FIELDS: dict[str, None] = {
    "arrival_ns": None,
    "arrival_edge": None,
    "slew_ns": None,
    "launch_clock": None,
    "launch_clock_edge": None,
}

#: The engine's spellings of a transition -> the reported one.
_EDGES = {"^": "rise", "v": "fall", "rise": "rise", "fall": "fall"}

#: A time (s) this large is the engine's "no value" sentinel (``1e30``).
_ENGINE_INFINITY_S = 1e20

#: Tcl proc ``klt_port_arrival`` returns the five #11786 columns of one path
#: end, tab-joined, with its free-text ones through ``klt_port_hex``. A value
#: that fails stays empty under its ``catch`` (the clock name and tag share
#: one, the name first), so none of them can cost the port its slack rows.
_ARRIVAL_PROC = (
    "proc klt_port_hex {text} {",
    "    return [binary encode hex [encoding convertto utf-8 $text]]",
    "}",
    "proc klt_port_arrival {pe side} {",
    '    set arrival ""',
    '    set edge ""',
    '    set slew ""',
    '    set clock ""',
    '    set tag ""',
    "    catch {set arrival [$pe data_arrival_time]}",
    "    catch {set edge [$pe end_transition]}",
    "    catch {",
    "        set rf [dict get {^ rise v fall rise rise fall fall} $edge]",
    "        set slew [[$pe vertex] slew $rf $side]",
    "    }",
    "    catch {",
    "        set launch [get_property $pe startpoint_clock]",
    '        if {$launch ne "NULL"} {',
    "            set clock [klt_port_hex [get_full_name $launch]]",
    "            set tag [klt_port_hex [[$pe path] tag]]",
    "        }",
    "    }",
    "    return [join [list $arrival $edge $slew $clock $tag] \\t]",
    "}",
)


def _validate_report_ports(
    constraints: dict[str, Any], clock_port: str
) -> list[str] | None:
    """``constraints.report_ports`` (issue #3042): optional list of unique
    literal port names (one scalar port or one bus bit, e.g. ``data[3]`` --
    the same key rules as the :func:`_validate_port_delay_maps` maps) whose
    own worst setup/hold path is reported as ``port_paths``. Returns the
    list, or ``None`` when the field is omitted *or* empty (nothing is
    emitted, so the generated Tcl is byte-identical to a request without
    it). Existence and direction are verified inside the engine session
    (:func:`_port_check_lines`); the clock port is rejected here."""
    return validate_name_list(
        constraints,
        "report_ports",
        clock_port=clock_port,
        clock_reason="it has no data path of its own",
    )


def _port_path_lines(report_ports: list[str] | None) -> list[str]:
    """Per-port worst setup (``max``) and hold (``min``) path ends,
    marker-delimited (issue #3042); no lines at all without
    ``report_ports``, so an unrequested session is byte-identical.

    For each port: its direction, then ``find_timing_paths -from <port>``
    when the port can launch a path (``input``/``inout``/``bidirect``) and
    ``-to <port>`` when it can capture one (``output``/``inout``/
    ``bidirect``), each with ``-group_path_count 1 -endpoint_path_count 1``
    -- so output is bounded by (ports x path groups x 2), never by design
    size. Every port is ``catch``-wrapped on its own: a failed query yields
    an ``ERROR`` row for that port (reported as ``status: "unavailable"``),
    never a fabricated path. Port names were verified by
    :func:`_port_check_lines` before this runs."""
    if not report_ports:
        return []
    ports = " ".join(_tcl_literal(port) for port in report_ports)
    query = "find_timing_paths {flag} $klt_rp_port -path_delay $klt_rp_side "
    query += "-group_path_count 1 -endpoint_path_count 1"
    row = (
        'puts "PATH\\t$klt_rp_name\\t$klt_rp_side\\t[$klt_pe check_role]\\t'
        "[$klt_pe slack]\\t[get_full_name [get_property $klt_pe startpoint]]\\t"
        "[get_full_name [get_property $klt_pe endpoint]]\\t"
        '[klt_port_arrival $klt_pe $klt_rp_side]"'
    )
    lines = [
        f'puts "{_PORT_PATHS_BEGIN}"',
        *_ARRIVAL_PROC,
        f"foreach klt_rp_name [list {ports}] {{",
        "    if {[catch {",
        "        set klt_rp_port [get_ports $klt_rp_name]",
        "        set klt_rp_dir [get_property $klt_rp_port direction]",
        '        puts "DIR\\t$klt_rp_name\\t$klt_rp_dir"',
        "        foreach klt_rp_side {max min} {",
    ]
    for flag, excluded in (("-from", "output"), ("-to", "input")):
        lines += [
            f'            if {{$klt_rp_dir ne "{excluded}"}} {{',
            f"                foreach klt_pe [{query.format(flag=flag)}] {{",
            f"                    {row}",
            f"                    {_register_nets.note_path_pins('klt_pe')}",
            "                }",
            "            }",
        ]
    lines += [
        "        }",
        "    } klt_rp_error]} {",
        '        puts "ERROR\\t$klt_rp_name\\t'
        '[string map [list \\n { } \\t { }] $klt_rp_error]"',
        "    }",
        "}",
        f'puts "{_PORT_PATHS_END}"',
    ]
    return lines


def _time_ns(seconds: str, digits: int) -> float | None:
    """An engine time column in ns, or ``None`` when it is empty, not a
    number or the engine's infinite sentinel -- never a stand-in ``0``."""
    try:
        value = float(seconds)
    except ValueError:
        return None
    # A NaN fails this comparison too.
    return round(value * 1e9, digits) if abs(value) < _ENGINE_INFINITY_S else None


def _decoded(column: str) -> str:
    """The text of a ``klt_port_hex`` column, or ``""`` when it is empty or
    does not decode."""
    try:
        return bytes.fromhex(column).decode("utf-8")
    except ValueError:  # includes UnicodeDecodeError
        return ""


def _launch_clock_edge(tag: str, clock: str) -> str | None:
    """``rise``/``fall`` of ``clock``'s own waveform as the path tag states
    it, or ``None`` when the tag does not read as expected. The match is
    anchored ahead of the clock name, so a clock named later in the tag (an
    exception's ``-from``) cannot supply the edge."""
    if not clock:
        return None
    match = re.match(
        r"\s*(?:\d+ +)?\S+ +[\^v](?:max|min) +" + re.escape(clock) + r" +([\^v])(?!\S)",
        tag,
    )
    return _EDGES[match.group(1)] if match else None


def _arrival_fields(columns: list[str]) -> dict[str, Any]:
    """:data:`PORT_ARRIVAL_FIELDS` of one ``PATH`` row from its five
    :data:`_ARRIVAL_PROC` columns. ``arrival_ns`` is rounded like
    ``slack_ns``, ``slew_ns`` like a stage table's."""
    arrival, edge, slew, clock_hex, tag_hex = columns
    clock = _decoded(clock_hex)
    return {
        "arrival_ns": _time_ns(arrival, 5),
        "arrival_edge": _EDGES.get(edge),
        "slew_ns": _time_ns(slew, 6),
        "launch_clock": clock or None,
        "launch_clock_edge": _launch_clock_edge(_decoded(tag_hex), clock),
    }


def _apply_port_record(
    parts: list[str],
    line: str,
    directions: dict[str, str],
    port_rows: dict[str, list[dict[str, Any]]],
) -> str | None:
    """Fold one ``DIR``/``PATH``/``ERROR`` record into ``directions`` /
    ``port_rows``; return a failure reason when the record is bad, else
    ``None``."""
    kind, port = parts[0], parts[1]
    if kind == "ERROR":
        return "engine path introspection failed: " + "\t".join(parts[2:]).strip()
    if kind == "DIR":
        if len(parts) != 3 or not parts[2]:
            return f"malformed port record: {line!r}"
        directions[port] = "inout" if parts[2] == "bidirect" else parts[2]
        return None
    # The shared path payload, then the five arrival columns.
    side, row, reason = parse_path_fields(parts[2:7], line, label="port path")
    if side is None or row is None:
        return reason
    if len(parts) != 12:
        return f"malformed port path record: {line!r}"
    row["arrival"] = _arrival_fields(parts[7:])
    port_rows[side].append(row)
    return None


def _parse_port_path_rows(
    stdout: str, ports: list[str]
) -> dict[str, tuple[str | None, dict[str, list[dict[str, Any]]] | None, str | None]]:
    """``{port: (direction, rows, reason)}`` from :func:`_port_path_lines`'
    block, in request order. ``rows`` is ``{"max": [...], "min": [...]}``
    (``None`` with a ``reason`` when the port's query failed, its record was
    malformed, or the block/port is absent). Lines that are neither ``DIR``,
    ``PATH`` nor ``ERROR`` rows (stray engine warnings) are ignored."""
    block = _extract_block(stdout, _PORT_PATHS_BEGIN, _PORT_PATHS_END)
    if block is None:
        reason = "per-port path records absent from engine output"
        return {port: (None, None, reason) for port in ports}
    directions: dict[str, str] = {}
    rows: dict[str, dict[str, list[dict[str, Any]]]] = {
        port: {"max": [], "min": []} for port in ports
    }
    failures: dict[str, str] = {}
    for line in block.splitlines():
        parts = line.split("\t")
        if parts[0] not in ("DIR", "PATH", "ERROR") or len(parts) < 2:
            continue
        port = parts[1]
        if port not in rows or port in failures:
            continue
        failure = _apply_port_record(parts, line, directions, rows[port])
        if failure is not None:
            failures[port] = failure
    parsed: dict[
        str, tuple[str | None, dict[str, list[dict[str, Any]]] | None, str | None]
    ] = {}
    for port in ports:
        if port in failures:
            parsed[port] = (directions.get(port), None, failures[port])
        elif port not in directions:
            parsed[port] = (None, None, "no record emitted for this port")
        else:
            parsed[port] = (directions[port], rows[port], None)
    return parsed


def _port_side_record(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One side's record from its rows. Only the minimum-slack row is handed
    to :func:`_worst_path_record`, so ``slack_ns`` and the arrival fields
    always come from that one path end."""
    if not rows:
        return {**_worst_path_record([], None), **PORT_ARRIVAL_FIELDS}
    worst = min(rows, key=lambda row: row["slack_ns"])
    return {**_worst_path_record([worst], None), **worst["arrival"]}


def _port_paths(stdout: str, report_ports: list[str]) -> dict[str, dict[str, Any]]:
    """``port_paths`` for one session (issue #3042): per requested port, in
    request order, its ``direction`` and the worst ``setup``/``hold``
    records. There is no per-port aggregate to cross-check against, so
    ``consistent_with_aggregate`` stays ``null`` and ``inconsistent`` is
    never produced; a side with no constrained path is ``no_paths``."""
    result: dict[str, dict[str, Any]] = {}
    for port, (direction, rows, reason) in _parse_port_path_rows(
        stdout, report_ports
    ).items():
        if rows is None:
            setup, hold = (
                {**_empty_path_record("unavailable", reason), **PORT_ARRIVAL_FIELDS}
                for _ in range(2)
            )
        else:
            setup = _port_side_record(rows["max"])
            hold = _port_side_record(rows["min"])
        result[port] = {"direction": direction, "setup": setup, "hold": hold}
    return result
