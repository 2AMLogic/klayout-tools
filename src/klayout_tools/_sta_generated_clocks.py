"""Validate, constrain and measure generated clocks in standalone linked STA."""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Sequence
from typing import Any

from ._jsonnum import require_finite_number
from ._sta_request_diag import extract_block
from ._tcl import tcl_literal
from .post_route_sta_errors import PostRouteStaError

_BEGIN = "===KLT_STA_GENERATED_CLOCKS_BEGIN==="
_END = "===KLT_STA_GENERATED_CLOCKS_END==="
# Numeric indices are literal pin- and port-name characters. Other bracket
# expressions would be selectors, and the request names exactly one linked
# pin or top-level port.
_PIN = re.compile(r'(?:[^\s\x00-\x1f\x7f\\{};$"*?\[\]]|\[[0-9]+\])+')
# A caller-supplied clock name is also a ``get_clocks`` pattern argument, so
# unlike a pin or port name it cannot carry a bracket at all.
_NAME = re.compile(r'[^\s\x00-\x1f\x7f\\{};$"*?\[\]]+')
_KEYS = {
    "source",
    "pin",
    "port",
    "name",
    "divide_by",
    "edges",
    "source_latency_ns",
}

_MISSING_PATH_CODE = "STA-1062"
_MISSING_PATH_RE = re.compile(r"\[WARNING STA-1062\]\s*(.*)")
_MISSING_PATH_CLOCK_RE = re.compile(r"generated clock (\S+) source pin ")


def _ratio(entry: dict[str, Any], where: str) -> dict[str, Any]:
    if ("divide_by" in entry) == ("edges" in entry):
        raise PostRouteStaError(f"{where} requires exactly one of divide_by or edges")
    if "divide_by" in entry:
        n = entry["divide_by"]
        if type(n) is not int or n < 1:
            raise PostRouteStaError(f"{where}.divide_by must be an integer >= 1")
        return {"divide_by": n}
    edges = entry["edges"]
    if not (
        isinstance(edges, list)
        and len(edges) == 3
        and all(type(n) is int for n in edges)
        and 0 < edges[0] < edges[1] < edges[2]
    ):
        raise PostRouteStaError(
            f"{where}.edges requires three increasing positive integers"
        )
    return {"edges": list(edges)}


def _target(value: dict[str, Any], where: str) -> tuple[str, str]:
    """``(field, literal)`` of the declaration's target: exactly one of a
    linked instance ``pin`` or a top-level ``port``."""
    given = [field for field in ("pin", "port") if field in value]
    if len(given) != 1:
        raise PostRouteStaError(f"{where} requires exactly one of pin or port")
    field = given[0]
    target = value[field]
    kind = "top-level port" if field == "port" else "linked pin"
    if (
        not isinstance(target, str)
        or target.startswith("-")
        or not _PIN.fullmatch(target)
    ):
        raise PostRouteStaError(f"{where}.{field} must name a single literal {kind}")
    return field, target


def _target_field(row: dict[str, Any]) -> str:
    """``"port"`` or ``"pin"``: the key a validated row carries its target under."""
    return "port" if "port" in row else "pin"


def _name(
    value: dict[str, Any], index: int, where: str, declared: Collection[object]
) -> str:
    """The clock's name: ``name`` when given, else ``klt_gen_clk_<index>``."""
    if "name" not in value:
        name = f"klt_gen_clk_{index}"
    else:
        name = value["name"]
        if (
            not isinstance(name, str)
            or name.startswith("-")
            or not _NAME.fullmatch(name)
        ):
            raise PostRouteStaError(
                f"{where}.name must be a literal clock name (no whitespace, "
                "wildcards, brackets, braces, backslashes, quotes, semicolons, "
                "dollar signs or leading dash)"
            )
    if name in declared:
        raise PostRouteStaError(f"{where}: generated name '{name}' is a declared clock")
    return name


def _entry(
    value: Any, index: int, declared: Collection[object], port_targets: bool
) -> dict[str, Any]:
    """One declaration as its response row. An optional ``source_latency_ns``
    is any finite number, stored as a float and absent when omitted; the
    engine applies a negative insertion exactly as ``set_clock_latency
    -source`` writes it."""
    where = f"request.constraints.generated_clocks[{index}]"
    if not isinstance(value, dict):
        raise PostRouteStaError(f"{where} must be an object")
    if "port" in value and not port_targets:
        raise PostRouteStaError(
            f"{where}.port is accepted by klt sta only -- name a linked pin in 'pin'"
        )
    unknown = value.keys() - _KEYS
    if unknown:
        raise PostRouteStaError(
            f"{where} has unknown keys: {', '.join(sorted(unknown))}"
        )
    source = value.get("source")
    if not isinstance(source, str) or source not in declared:
        raise PostRouteStaError(f"{where}.source must name a declared clock port")
    field, target = _target(value, where)
    entry: dict[str, Any] = {
        "index": index,
        "name": _name(value, index, where, declared),
        "source": source,
        field: target,
        **_ratio(value, where),
    }
    if "source_latency_ns" in value:
        entry["source_latency_ns"] = require_finite_number(
            value["source_latency_ns"],
            PostRouteStaError,
            f"{where}.source_latency_ns",
            message="{field} must be a finite number, got {value!r}",
        )
    return entry


def validate(
    constraints: dict[str, Any],
    declared: Collection[object],
    *,
    port_targets: bool = True,
) -> list[dict[str, Any]]:
    """The request's ``generated_clocks`` rows, in array order.

    ``port_targets`` (issue #10193) accepts a top-level ``port`` target, for
    a block that forwards its clock out of the design. ``klt
    place-and-route`` passes ``False``: its generated clocks are CTS roots
    at linked pins, and a port there has no tree to build.
    """
    raw = constraints.get("generated_clocks", [])
    if not isinstance(raw, list):
        raise PostRouteStaError("request.constraints.generated_clocks must be an array")
    rows = []
    targets: set[str] = set()
    names: dict[str, int] = {}
    for index, value in enumerate(raw):
        row = _entry(value, index, declared, port_targets)
        field = _target_field(row)
        if row[field] in targets:
            raise PostRouteStaError(
                f"request.constraints.generated_clocks[{index}].{field} "
                f"'{row[field]}' is duplicated"
            )
        targets.add(row[field])
        first = names.setdefault(row["name"], index)
        if first != index:
            raise PostRouteStaError(
                f"request.constraints.generated_clocks[{index}]: generated name "
                f"'{row['name']}' is already the name of generated_clocks[{first}]"
            )
        rows.append(row)
    return rows


def clock_ports(rows: Sequence[dict[str, Any]]) -> tuple[str, ...]:
    """The top-level ports carrying a generated clock, in declaration order
    (issue #10193) -- the ports a completeness check leaves out of its
    unconstrained endpoints, since each is a clock and not a data endpoint."""
    return tuple(row["port"] for row in rows if "port" in row)


def session_clock_ports(extras: dict[str, Any] | None) -> tuple[str, ...]:
    """:func:`clock_ports` of one session's ``clock_extras``."""
    return clock_ports((extras or {}).get("generated_clocks", []))


def constraint_lines(
    rows: list[dict[str, Any]], begin: str, end: str, exit_code: int
) -> list[str]:
    """Resolve every target and source before defining the first generated clock.

    A declared ``source_latency_ns`` follows its ``create_generated_clock``
    as ``set_clock_latency -source`` on that clock alone: OpenSTA consults
    the explicit insertion before tracing the master clock through the
    divider, so it replaces a traced CLK->Q insertion and stands in where
    the trace fails."""
    if not rows:
        return []
    lines = []
    for row in rows:
        index = row["index"]
        target = _target_field(row)
        for field, kind in (("source", "ports"), (target, target + "s")):
            word = tcl_literal(row[field])
            var = f"klt_gen_{field}_{index}"
            lines.extend(
                [
                    f"set {var} [get_{kind} -quiet [list {word}]]",
                    f"if {{[llength ${var}] != 1}} {{",
                    f'    puts "{begin}"',
                    f"    set matches [llength ${var}]",
                    f"    puts [join [list generated_clock {index}.{field} "
                    f'[list {word} matches $matches linked {kind}]] "\\t"]',
                    f'    puts "{end}"',
                    f"    exit {exit_code}",
                    "}",
                ]
            )
    for row in rows:
        index = row["index"]
        target = _target_field(row)
        ratio = (
            f"-divide_by {row['divide_by']}"
            if "divide_by" in row
            else "-edges {" + " ".join(map(str, row["edges"])) + "}"
        )
        lines.append(
            f"create_generated_clock -name {tcl_literal(row['name'])} "
            f"-source $klt_gen_source_{index} {ratio} $klt_gen_{target}_{index}"
        )
        if "source_latency_ns" in row:
            lines.append(
                f"set_clock_latency -source {row['source_latency_ns']} "
                f"[get_clocks {tcl_literal(row['name'])}]"
            )
    return lines


def evidence_lines(extras: dict[str, Any] | None) -> list[str]:
    rows = (extras or {}).get("generated_clocks", [])
    if not rows:
        return []
    names = " ".join(row["name"] for row in rows)
    return [
        f'puts "{_BEGIN}"',
        f"foreach name {{{names}}} {{",
        "    set clock [get_clocks -quiet $name]",
        '    set period ""; set count ""',
        "    if {[llength $clock] == 1} {",
        "        if {[catch {get_property $clock period} period]} {set period {}}",
        "        if {[catch {llength [all_registers -clock $clock]} count]} {",
        "            set count {}",
        "        }",
        "    }",
        '    puts [join [list $name $period $count] "\\t"]',
        "}",
        f'puts "{_END}"',
    ]


def _measurement(columns: list[str]) -> dict[str, Any]:
    try:
        period = float(columns[0])
        measured = period if math.isfinite(period) and period > 0 else None
    except ValueError:
        measured = None
    count = int(columns[1]) if re.fullmatch(r"[0-9]+", columns[1]) else None
    result: dict[str, Any] = {"period_ns": measured, "clocked_registers": count}
    missing = [field for field, value in result.items() if value is None]
    if missing:
        result["reason"] = "OpenSTA did not report " + " and ".join(missing)
    return result


def missing_path_warnings(
    names: Collection[str], *streams: str
) -> dict[str, list[str]]:
    """Each generated clock's distinct STA-1062 diagnostics (first-seen order
    across every stream) from one engine session, keyed by clock name.

    OpenSTA emits the code when a propagated master clock never reaches a
    generated clock's source pin, so the master's tree and the divider's
    CLK->Q arc are absent from the generated clock's arrival; an ideal master
    never triggers it, and the warning stays when an explicit source latency
    is set. Both output streams are scanned because OpenROAD builds differ in
    which one carries the logger's warnings; a diagnostic repeated across
    them, or repeated within one, is kept once. A line is scoped to the clock
    OpenSTA names after ``generated clock``; a message whose shape is not
    that sentence falls back to the clocks it names as whole words.
    """
    found: dict[str, list[str]] = {}
    seen: set[str] = set()
    for stream in streams:
        for line in stream.splitlines():
            match = _MISSING_PATH_RE.search(line)
            if match is None:
                continue
            message = match.group(1).strip()
            if message in seen:
                continue
            seen.add(message)
            named = _MISSING_PATH_CLOCK_RE.search(message)
            clocks = (
                [named.group(1)]
                if named
                else [
                    name
                    for name in names
                    if re.search(rf"\b{re.escape(name)}\b", message)
                ]
            )
            for clock in clocks:
                if clock in names:
                    found.setdefault(clock, []).append(message)
    return found


def response(
    extras: dict[str, Any] | None, stdout: str, stderr: str = ""
) -> dict[str, Any]:
    rows = (extras or {}).get("generated_clocks", [])
    if not rows:
        return {}
    evidence = {}
    for line in (extract_block(stdout, _BEGIN, _END) or "").splitlines():
        columns = line.split("\t")
        if len(columns) == 3:
            evidence[columns[0]] = columns[1:]
    missing = missing_path_warnings([row["name"] for row in rows], stdout, stderr)
    return {
        "generated_clocks": [
            {
                **row,
                **_measurement(evidence.get(row["name"], ["", ""])),
                "warnings": [
                    {"code": _MISSING_PATH_CODE, "message": message}
                    for message in missing.get(row["name"], [])
                ],
            }
            for row in rows
        ]
    }


def link_error(rows: list[tuple[str, str, str]]) -> str | None:
    side, key, message = rows[0]
    if side != "generated_clock":
        return None
    index, field = key.split(".", 1)
    return f"constraints.generated_clocks[{index}].{field}: {message}"
