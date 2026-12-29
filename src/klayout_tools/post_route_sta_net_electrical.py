"""``constraints.report_nets`` -> ``net_electrical`` for ``klt sta`` (issue #11998).

A timing path reports capacitance and slew only for the pins it goes through,
and ``electrical_checks`` keeps one worst pin per limit class. An entry here
selects one electrical net, by driver pin or by name, and gets its load count,
capacitance, worst slews and every max-capacitance / max-transition violator.

The session emits facts and this module decides: per selection the net and one
row per pin, then the engine's own ``report_check_types`` table for each limit
class, cut down to the selected nets' pins. That table lists every compared pin
whether it passes or not, so nothing is inferred from an empty violator list.
It is the design-wide one: ``-net`` leaves out top-level ports, which do get
limits (from a driving cell, for one). Names are looked up in dicts keyed by
``get_full_name``, never re-parsed as glob patterns (issue #3050).

``verilog`` mode only; no Tcl and no response key without selections. Nothing
here imports ``post_route_sta``, so there is no import cycle.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from ._sta_net_electrical_tcl import (
    _BEGIN,
    _CLASSES,
    _END,
    _RECORD,
    _SHARED,
)

# Re-exported: this module is the feature's one import for the runner.
from ._sta_net_electrical_tcl import (
    net_electrical_lines as net_electrical_lines,
)
from .post_route_sta_electrical import _ELECTRICAL_NUMBER
from .post_route_sta_errors import PostRouteStaError

_FIELD = "request.constraints.report_nets"
_SELECTOR_KEYS = ("pin", "net")

#: One row of the ``report_check_types`` table without ``-violators``.
_ROW_RE = re.compile(
    rf"(?P<pin>\S+)\s+(?P<limit>{_ELECTRICAL_NUMBER})\s+"
    rf"(?P<value>{_ELECTRICAL_NUMBER})\s+{_ELECTRICAL_NUMBER}"
    r"\s+\((?P<verdict>MET|VIOLATED)\)"
)
_RULE_RE = re.compile(r"-+")
#: ``{pin: (limit, value, violated)}``.
_Rows = dict[str, tuple[float, float, bool]]


def validate_report_nets(
    constraints: dict[str, Any], has_def: bool
) -> list[dict[str, str]] | None:
    """``constraints.report_nets``: optional list of unique ``{"pin": name}``
    / ``{"net": name}`` selections. ``None`` when omitted, ``null`` or empty."""
    if has_def and "report_nets" in constraints:  # `null` is still supplied
        raise PostRouteStaError(f"{_FIELD} is supported only with request.verilog")
    value = constraints.get("report_nets")
    if value is None:
        return None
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
    known = [(slew, name) for slew, name in slews if slew is not None]
    if not eligible:
        status = "ideal_clock" if any(p.ideal for p in pins) else "constant"
    elif len(known) == len(eligible):
        # `max` keeps the first of a tie, and `pins` is sorted by name.
        worst, pin = max(known, key=lambda item: item[0])
        status, value = "measured", round(worst, 5)
    return {"status": status, "value_ns": value, "pin": pin}


def _check_rows(lines: list[str]) -> _Rows | None:
    """``{pin: (limit, value, violated)}`` of one engine check table, or
    ``None`` unless every line of it reads. An empty report is ``{}``."""
    rows: _Rows = {}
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


def _read_tables(records: list[list[str]]) -> dict[str, _Rows | None]:
    """Per limit class its :func:`_check_rows`, ``None`` unless the engine's
    query completed and every line of it reads."""
    lines: dict[str, list[str]] = {}
    complete: set[str] = set()
    for record in records:
        kind, values = record[0], record[1:]
        if kind == "row" and values:
            lines.setdefault(values[0], []).append("\t".join(values[1:]))
        elif kind == "table" and values:
            complete.add(values[0])
    return {
        name: _check_rows(lines.get(name, [])) if name in complete else None
        for _key, name, _unit, _flag in _CLASSES
    }


def _limit_check(
    unit: str,
    population: list[_Pin],
    rows: _Rows | None,
    *,
    skips_constant: bool,
) -> dict[str, Any]:
    """One limit class over the pins of ``population`` the engine could
    compare. ``rows`` is ``None`` when its table is unusable."""
    result: dict[str, Any] = {
        "status": "unavailable",
        "unit": unit,
        "checked_pin_count": None,
        "violation_count": None,
        "violators": None,
        "unlimited_pins": None,
        "skipped_pins": None,
    }
    if rows is None:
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


def _read_records(records: list[list[str]]) -> _Records | str:
    """``records`` sorted, or the reason they cannot be trusted."""
    read = _Records({}, [])
    for record in records:
        kind, values = record[0], record[1:]
        if kind == "error":
            return "engine query failed: " + " ".join(values).strip()
        if kind == "pin":
            pin = _pin_record(values)
            if pin is None:
                return "unreadable pin record in engine output"
            read.pins.append(pin)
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
    index: int,
    selection: dict[str, str],
    records: list[list[str]],
    tables: dict[str, _Rows | None],
) -> dict[str, Any]:
    """One selection's result from its records and the shared check tables."""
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
    for key, record_class, unit, _flag in _CLASSES:
        # Maximum capacitance is a driver check, so a load pin has none to
        # miss, and it alone also skips constant pins.
        capacitance = record_class == "cap"
        result[key] = _limit_check(
            unit,
            drivers if capacitance else pins,
            tables[record_class],
            skips_constant=capacitance,
        )
    return result


def _block_lines(stdout: str) -> list[str]:
    """The lines between the marker lines, or none unless both are there. A
    marker is a whole line: a design may name a net like one."""
    lines = stdout.splitlines()
    try:
        start = lines.index(_BEGIN) + 1
        return lines[start : lines.index(_END, start)]
    except ValueError:
        return []


def net_electrical_corner_field(
    stdout: str, report_nets: list[dict[str, str]] | None
) -> dict[str, Any]:
    """``{"net_electrical": [...]}`` for one session, one result per selection
    in request order, or ``{}`` when the request selected nothing."""
    if not report_nets:
        return {}
    records: dict[str, list[list[str]]] = {}
    for line in _block_lines(stdout):
        parts = line.split("\t")
        if len(parts) >= 3 and parts[0] == _RECORD:
            records.setdefault(parts[1], []).append(parts[2:])
    tables = _read_tables(records.get(_SHARED, []))
    return {
        "net_electrical": [
            _measure(index, selection, records.get(str(index), []), tables)
            for index, selection in enumerate(report_nets)
        ]
    }
