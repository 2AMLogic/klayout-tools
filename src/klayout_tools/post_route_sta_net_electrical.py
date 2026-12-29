"""Per-net electrical measurements for ``klt sta``: the
``constraints.report_nets`` request field (issue #11998), the
``net_electrical`` response key it produces, and the Tcl both sides need.

A timing path reports fanout, capacitance and slew only for the pins it goes
through, and ``electrical_checks`` keeps one worst pin per limit class, so the
branch of a buffered net with the largest load or transition can be in
neither. An entry here selects one electrical net, by its driver pin or by its
name, and gets that net's load count, capacitance, worst rise and fall slew and
every maximum-capacitance / maximum-transition violator.

The session emits facts and this module decides. Per selection the Tcl prints
the net, its capacitance, one row per pin (direction, ideal-clock, constant,
slews) and the engine's own ``report_check_types -net`` table for each limit
class, listing every compared pin whether it passes or not. A pin the engine
did not list is then either skipped (ideal clock, constant driver) or has no
limit; nothing is inferred from an empty violator table.

Names are looked up in dicts keyed by ``get_full_name``, never re-parsed by
``get_pins`` / ``get_nets`` as glob patterns (issue #3050).

``verilog`` mode only. Without ``report_nets`` (or with ``[]``) there is no
Tcl and no response key. Nothing here imports ``post_route_sta``, so there is
no import cycle.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from ._sta_request_diag import extract_block as _extract_block
from ._tcl import tcl_literal as _tcl_literal
from .post_route_sta_electrical import _ELECTRICAL_NUMBER
from .post_route_sta_errors import PostRouteStaError

_BEGIN = "===KLT_STA_NET_ELECTRICAL_BEGIN==="
_END = "===KLT_STA_NET_ELECTRICAL_END==="
#: First column of every record: ``KLT_NET <index> <kind> <values...>``,
#: tab-separated.
_RECORD = "KLT_NET"
_FIELD = "request.constraints.report_nets"
_SELECTOR_KEYS = ("pin", "net")

#: ``(response key, record class, unit, report_check_types flag)``.
_CLASSES = (
    ("max_capacitance", "cap", "pF", "-max_capacitance"),
    ("max_transition", "slew", "ns", "-max_slew"),
)
#: One row of the ``report_check_types`` table without ``-violators``.
_ROW_RE = re.compile(
    rf"(?P<pin>\S+)\s+(?P<limit>{_ELECTRICAL_NUMBER})\s+"
    rf"(?P<value>{_ELECTRICAL_NUMBER})\s+{_ELECTRICAL_NUMBER}"
    r"\s+\((?P<verdict>MET|VIOLATED)\)"
)
_RULE_RE = re.compile(r"-+")


def validate_report_nets(
    constraints: dict[str, Any], has_def: bool
) -> list[dict[str, str]] | None:
    """``constraints.report_nets``: optional list of unique ``{"pin": name}``
    / ``{"net": name}`` selections. ``None`` when omitted, ``null`` or empty."""
    value = constraints.get("report_nets")
    if value is None:
        return None
    if has_def:
        raise PostRouteStaError(f"{_FIELD} is supported only with request.verilog")
    if not isinstance(value, list):
        raise PostRouteStaError(f"{_FIELD} must be a list of selections")
    selections: list[dict[str, str]] = []
    for index, entry in enumerate(value):
        field = f"{_FIELD}[{index}]"
        if (
            not isinstance(entry, dict)
            or len(entry) != 1
            or not set(entry) <= set(_SELECTOR_KEYS)
        ):
            raise PostRouteStaError(
                f"{field} must be an object with exactly one of 'pin' or 'net'"
            )
        ((kind, name),) = entry.items()
        if (
            not isinstance(name, str)
            or not name
            or name != name.strip()
            or not name.isprintable()
        ):
            raise PostRouteStaError(
                f"{field}.{kind} must be a non-empty name string without "
                f"leading/trailing whitespace or control characters (got {name!r})"
            )
        if entry in selections:
            raise PostRouteStaError(f"{field} repeats a selection ({kind} {name!r})")
        selections.append({kind: name})
    return selections or None


def _check_report_lines(record: str, flag: str) -> list[str]:
    """Print the engine's table of every ``flag`` check on ``$klt_net``."""
    return [
        "    if {[catch {",
        "        sta::redirect_string_begin",
        f"        report_check_types {flag} -net $klt_net "
        "-max_count 2147483647 -no_line_splits -digits 5",
        "        set klt_report [sta::redirect_string_end]",
        "    }]} {",
        "        catch {sta::redirect_string_end}",
        f'        puts "{_RECORD}\\t$klt_i\\tcheck_error\\t{record}"',
        "    } else {",
        # One `puts` per line, never one of the whole table (issue #9589).
        '        foreach klt_line [split $klt_report "\\n"] {',
        f'            puts "{_RECORD}\\t$klt_i\\trow\\t{record}\\t$klt_line"',
        "        }",
        "    }",
    ]


def net_electrical_lines(report_nets: list[dict[str, str]] | None) -> list[str]:
    """One marker-delimited record block for the requested selections; no
    lines without them. Each selection is ``catch``-wrapped on its own and
    closed by a ``done`` record, so a partial answer never reads as whole."""
    if not report_nets:
        return []
    words = " ".join(
        f"{index} {kind} {_tcl_literal(name)}"
        for index, selection in enumerate(report_nets)
        for kind, name in selection.items()
    )
    lines = [
        "set_cmd_units -time ns -capacitance pF",
        "set klt_net_pins [dict create]",
        "foreach klt_pin [concat [get_pins -hierarchical *] "
        "[::sta::get_ports_or_pins *]] {",
        "    dict set klt_net_pins [get_full_name $klt_pin] $klt_pin",
        "}",
        "set klt_net_nets [dict create]",
        "foreach klt_net [get_nets -hierarchical *] {",
        "    dict set klt_net_nets [get_full_name $klt_net] $klt_net",
        "}",
        "proc klt_net_measure {klt_i klt_kind klt_name} {",
        "    global klt_net_pins klt_net_nets",
        '    if {$klt_kind eq "pin"} {',
        "        if {![dict exists $klt_net_pins $klt_name]} {",
        f'            puts "{_RECORD}\\t$klt_i\\tstatus\\tnot_found"',
        "            return",
        "        }",
        "        set klt_pin [dict get $klt_net_pins $klt_name]",
        "        if {![$klt_pin is_driver]} {",
        f'            puts "{_RECORD}\\t$klt_i\\tstatus\\tnot_a_driver"',
        "            return",
        "        }",
        # A top-level port's net hangs off its terminal. `get_nets
        # -of_objects` answers a one-element `NULL` list for a port and for an
        # unconnected pin, so neither is detectable by its length.
        "        set klt_net NULL",
        "        if {![$klt_pin is_top_level_port]} {",
        "            set klt_net [$klt_pin net]",
        "        } elseif {[$klt_pin term] ne {NULL}} {",
        "            set klt_net [[$klt_pin term] net]",
        "        }",
        "        if {$klt_net eq {NULL}} {",
        f'            puts "{_RECORD}\\t$klt_i\\tstatus\\tunconnected"',
        "            return",
        "        }",
        "    } elseif {[dict exists $klt_net_nets $klt_name]} {",
        "        set klt_net [dict get $klt_net_nets $klt_name]",
        "    } else {",
        f'        puts "{_RECORD}\\t$klt_i\\tstatus\\tnot_found"',
        "        return",
        "    }",
        f'    puts "{_RECORD}\\t$klt_i\\tnet\\t[get_full_name $klt_net]"',
        "    set klt_cap [$klt_net capacitance [sta::cmd_scene] max]",
        f'    puts "{_RECORD}\\t$klt_i\\tcap\\t[sta::capacitance_sta_ui $klt_cap]"',
        "    set klt_iter [$klt_net connected_pin_iterator]",
        "    while {[$klt_iter has_next]} {",
        "        set klt_pin [$klt_iter next]",
        "        if {[$klt_pin is_hierarchical]} {",
        "            continue",
        "        }",
        "        set klt_rise {}",
        "        set klt_fall {}",
        "        foreach klt_vertex [$klt_pin vertices] {",
        "            foreach {klt_edge klt_var} {rise klt_rise fall klt_fall} {",
        "                set klt_slew [sta::time_sta_ui "
        "[$klt_vertex slew $klt_edge max]]",
        "                if {[set $klt_var] eq {} || $klt_slew > [set $klt_var]} {",
        "                    set $klt_var $klt_slew",
        "                }",
        "            }",
        "        }",
        f'        puts "{_RECORD}\\t$klt_i\\tpin\\t[get_full_name $klt_pin]'
        "\\t[$klt_pin is_driver]\\t[$klt_pin is_load]"
        "\\t[::sta::is_ideal_clock $klt_pin]"
        "\\t[::sta::pin_sim_logic_value $klt_pin]"
        '\\t$klt_rise\\t$klt_fall"',
        "    }",
        "    $klt_iter finish",
    ]
    for _key, record, _unit, flag in _CLASSES:
        lines += _check_report_lines(record, flag)
    lines += [
        "}",
        f'puts "{_BEGIN}"',
        f"foreach {{klt_i klt_kind klt_name}} [list {words}] {{",
        "    if {[catch {klt_net_measure $klt_i $klt_kind $klt_name} klt_msg]} {",
        f'        puts "{_RECORD}\\t$klt_i\\terror\\t'
        '[string map [list \\n { } \\t { }] $klt_msg]"',
        "    } else {",
        f'        puts "{_RECORD}\\t$klt_i\\tdone"',
        "    }",
        "}",
        f'puts "{_END}"',
    ]
    return lines


@dataclass(frozen=True)
class _Pin:
    """One pin of a selected net, as the session reported it."""

    name: str
    is_driver: bool
    is_load: bool
    ideal: bool
    constant: bool
    rise_ns: float | None
    fall_ns: float | None


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _pin_record(values: list[str]) -> _Pin | None:
    if len(values) != 7:
        return None
    name, driver, load, ideal, logic, rise, fall = values
    if not name or {driver, load, ideal} - {"0", "1"}:
        return None
    return _Pin(
        name=name,
        is_driver=driver == "1",
        is_load=load == "1",
        ideal=ideal == "1",
        constant=logic in ("0", "1"),
        rise_ns=_number(rise),
        fall_ns=_number(fall),
    )


def _result(
    index: int,
    selection: dict[str, str],
    status: str,
    reason: str | None,
    net: str | None = None,
) -> dict[str, Any]:
    """One result with every measurement ``null``."""
    return {
        "index": index,
        "selection": dict(selection),
        "status": status,
        "reason": reason,
        "driver_pin": None,
        "net": net,
        "load_count": None,
        "capacitance_pf": None,
        "worst_rise_slew": None,
        "worst_fall_slew": None,
        "max_capacitance": None,
        "max_transition": None,
    }


def _worst_slew(pins: list[_Pin], edge: str) -> dict[str, Any]:
    """The largest ``edge`` slew over the pins that have a measured one. An
    ideal-clock or constant pin has none, and one unreadable pin leaves the
    worst unknown."""
    status, value, pin = "unavailable", None, None
    eligible = [p for p in pins if not (p.ideal or p.constant)]
    slews = [(p.rise_ns if edge == "rise" else p.fall_ns, p.name) for p in eligible]
    if not eligible:
        status = "ideal_clock" if any(p.ideal for p in pins) else "constant"
    elif all(slew is not None for slew, _ in slews):
        # `max` keeps the first of a tie, and `pins` is sorted by name.
        worst = max(slews, key=lambda item: item[0] or 0.0)
        status, value, pin = "measured", round(worst[0] or 0.0, 5), worst[1]
    return {"status": status, "value_ns": value, "pin": pin}


def _check_rows(lines: list[str]) -> dict[str, tuple[float, float, bool]] | None:
    """``{pin: (limit, value, violated)}`` of one engine check table, or
    ``None`` unless every line of it reads. An empty report is ``{}``."""
    rows: dict[str, tuple[float, float, bool]] = {}
    body = [line.strip() for line in lines if line.strip()]
    rule = next((i for i, line in enumerate(body) if _RULE_RE.fullmatch(line)), None)
    if rule is None:
        return None if body else rows
    for line in body[rule + 1 :]:
        match = _ROW_RE.fullmatch(line)
        if match is None:
            return None
        limit, value = _number(match["limit"]), _number(match["value"])
        if limit is None or value is None:
            return None
        rows[match["pin"]] = (limit, value, match["verdict"] == "VIOLATED")
    return rows


def _limit_check(
    unit: str,
    population: list[_Pin],
    report: list[str] | None,
    net_pins: set[str],
    *,
    skips_constant: bool,
) -> dict[str, Any]:
    """One limit class over the pins of ``population`` the engine could
    compare. ``report`` is ``None`` when the engine's query raised."""
    result: dict[str, Any] = {
        "status": "unavailable",
        "unit": unit,
        "checked_pin_count": None,
        "violation_count": None,
        "violators": None,
        "unlimited_pins": None,
        "skipped_pins": None,
    }
    rows = None if report is None else _check_rows(report)
    if rows is None or not rows.keys() <= net_pins:
        return result
    checked = 0
    violators: list[dict[str, Any]] = []
    unlimited: list[str] = []
    skipped: list[dict[str, str]] = []
    for pin in population:
        if pin.name in rows:
            limit, value, violated = rows[pin.name]
            checked += 1
            if violated:
                violators.append({"pin": pin.name, "value": value, "limit": limit})
        elif pin.ideal or (skips_constant and pin.constant):
            reason = "ideal_clock" if pin.ideal else "constant"
            skipped.append({"pin": pin.name, "reason": reason})
        else:
            unlimited.append(pin.name)
    if violators:
        status = "violated"
    elif not checked:
        status = "not_checked"
    else:
        status = "partial" if unlimited or skipped else "met"
    result.update(
        status=status,
        checked_pin_count=checked,
        violation_count=len(violators) if checked else None,
        violators=violators if checked else None,
        unlimited_pins=unlimited,
        skipped_pins=skipped,
    )
    return result


#: ``status`` values the session decides itself, with their ``reason``.
_UNRESOLVED = {
    "not_found": "nothing in the design has exactly this name",
    "not_a_driver": "the pin does not drive a net (an instance input or output port)",
    "unconnected": "the pin is not connected to a net",
}


@dataclass
class _Records:
    """One selection's records, sorted by what they describe."""

    single: dict[str, str]
    pins: list[_Pin]
    reports: dict[str, list[str]]
    #: Limit classes whose engine query raised.
    failed: set[str]


def _read_records(records: list[list[str]]) -> _Records | str:
    """``records`` sorted, or the reason they cannot be trusted."""
    read = _Records({}, [], {}, set())
    for record in records:
        kind, values = record[0], record[1:]
        if kind == "error":
            return "engine query failed: " + " ".join(values).strip()
        if kind == "pin":
            pin = _pin_record(values)
            if pin is None:
                return "unreadable pin record in engine output"
            read.pins.append(pin)
        elif kind == "row" and values:
            read.reports.setdefault(values[0], []).append("\t".join(values[1:]))
        elif kind == "check_error" and values:
            read.failed.add(values[0])
        else:
            read.single[kind] = "\t".join(values)
    if "done" not in read.single:
        return "selection is absent or incomplete in engine output"
    read.pins.sort(key=lambda p: p.name)
    return read


def _driver_problem(
    selection: dict[str, str], drivers: list[_Pin]
) -> tuple[str, str] | None:
    """``(status, reason)`` when the net has no one driver to report."""
    selected = selection.get("pin")
    if selected is not None:
        if any(p.name == selected for p in drivers):
            return None
        return "unavailable", "driver pin is absent from its net's pin records"
    if not drivers:
        return "no_driver", "the net has no driver"
    if len(drivers) > 1:
        listed = ", ".join(p.name for p in drivers)
        reason = f"the net has {len(drivers)} drivers ({listed}); select one pin"
        return "multiple_drivers", reason
    return None


def _measure(
    index: int, selection: dict[str, str], records: list[list[str]]
) -> dict[str, Any]:
    """One selection's result from its records."""
    read = _read_records(records)
    if isinstance(read, str):
        return _result(index, selection, "unavailable", read)
    status = read.single.get("status")
    if status in _UNRESOLVED:
        return _result(index, selection, status, _UNRESOLVED[status])
    net = read.single.get("net")
    if net is None:
        reason = "net record is absent from engine output"
        return _result(index, selection, "unavailable", reason)
    pins = read.pins
    drivers = [p for p in pins if p.is_driver]
    problem = _driver_problem(selection, drivers)
    if problem is not None:
        return _result(index, selection, *problem, net)

    driver = selection.get("pin") or drivers[0].name
    cap = _number(read.single.get("cap", ""))
    result = _result(index, selection, "measured", None, net)
    result.update(
        driver_pin=driver,
        load_count=sum(p.is_load and p.name != driver for p in pins),
        capacitance_pf=None if cap is None else round(cap, 6),
        worst_rise_slew=_worst_slew(pins, "rise"),
        worst_fall_slew=_worst_slew(pins, "fall"),
    )
    net_pins = {p.name for p in pins}
    for key, record_class, unit, _flag in _CLASSES:
        report = (
            None if record_class in read.failed else read.reports.get(record_class, [])
        )
        # Maximum capacitance is a driver check, so a load pin has none to
        # miss, and it alone also skips constant pins.
        capacitance = record_class == "cap"
        result[key] = _limit_check(
            unit,
            drivers if capacitance else pins,
            report,
            net_pins,
            skips_constant=capacitance,
        )
    return result


def net_electrical_corner_field(
    stdout: str, report_nets: list[dict[str, str]] | None
) -> dict[str, Any]:
    """``{"net_electrical": [...]}`` for one session, one result per selection
    in request order, or ``{}`` when the request selected nothing."""
    if not report_nets:
        return {}
    records: dict[str, list[list[str]]] = {}
    block = _extract_block(stdout, _BEGIN, _END)
    for line in (block or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[0] == _RECORD:
            records.setdefault(parts[1], []).append(parts[2:])
    return {
        "net_electrical": [
            _measure(index, selection, records.get(str(index), []))
            for index, selection in enumerate(report_nets)
        ]
    }
