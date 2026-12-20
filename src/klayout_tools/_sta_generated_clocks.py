"""Validate, constrain and measure generated clocks in standalone linked STA."""

from __future__ import annotations

import math
import re
from collections.abc import Collection
from typing import Any

from ._jsonnum import require_finite_number
from ._sta_request_diag import extract_block
from ._tcl import tcl_literal
from .post_route_sta_errors import PostRouteStaError

_BEGIN = "===KLT_STA_GENERATED_CLOCKS_BEGIN==="
_END = "===KLT_STA_GENERATED_CLOCKS_END==="
# Numeric indices are literal pin-name characters. Other bracket expressions
# would be selectors, and the request names exactly one linked pin.
_PIN = re.compile(r'(?:[^\s\x00-\x1f\x7f\\{};$"*?\[\]]|\[[0-9]+\])+')
_KEYS = {"source", "pin", "divide_by", "edges", "source_latency_ns"}

_MISSING_PATH_CODE = "STA-1062"
_MISSING_PATH_RE = re.compile(r"\[WARNING STA-1062\]\s*(.*)")
_MISSING_PATH_CLOCK_RE = re.compile(r"generated clock (\S+) source pin ")


def _ratio(entry: dict[str, Any], where: str) -> dict[str, Any]:
    if ("divide_by" in entry) == ("edges" in entry):
        raise PostRouteStaError(f"{where} requires exactly one of divide_by or edges")
    if "divide_by" in entry:
        n = entry["divide_by"]
        if type(n) is not int or n < 2:
            raise PostRouteStaError(f"{where}.divide_by must be an integer >= 2")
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


def _entry(value: Any, index: int, declared: Collection[object]) -> dict[str, Any]:
    """One declaration as its response row. An optional ``source_latency_ns``
    is any finite number, stored as a float and absent when omitted; the
    engine applies a negative insertion exactly as ``set_clock_latency
    -source`` writes it."""
    where = f"request.constraints.generated_clocks[{index}]"
    if not isinstance(value, dict):
        raise PostRouteStaError(f"{where} must be an object")
    unknown = value.keys() - _KEYS
    if unknown:
        raise PostRouteStaError(
            f"{where} has unknown keys: {', '.join(sorted(unknown))}"
        )
    source = value.get("source")
    if not isinstance(source, str) or source not in declared:
        raise PostRouteStaError(f"{where}.source must name a declared clock port")
    pin = value.get("pin")
    if not isinstance(pin, str) or pin.startswith("-") or not _PIN.fullmatch(pin):
        raise PostRouteStaError(f"{where}.pin must name a single literal linked pin")
    name = f"klt_gen_clk_{index}"
    if name in declared:
        raise PostRouteStaError(f"{where}: generated name '{name}' is a declared clock")
    entry: dict[str, Any] = {
        "index": index,
        "name": name,
        "source": source,
        "pin": pin,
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
    constraints: dict[str, Any], declared: Collection[object]
) -> list[dict[str, Any]]:
    raw = constraints.get("generated_clocks", [])
    if not isinstance(raw, list):
        raise PostRouteStaError("request.constraints.generated_clocks must be an array")
    rows = []
    seen = set()
    for index, value in enumerate(raw):
        row = _entry(value, index, declared)
        if row["pin"] in seen:
            raise PostRouteStaError(
                f"request.constraints.generated_clocks[{index}].pin "
                f"'{row['pin']}' is duplicated"
            )
        seen.add(row["pin"])
        rows.append(row)
    return rows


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
        for field, kind in (("source", "ports"), ("pin", "pins")):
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
        ratio = (
            f"-divide_by {row['divide_by']}"
            if "divide_by" in row
            else "-edges {" + " ".join(map(str, row["edges"])) + "}"
        )
        lines.append(
            f"create_generated_clock -name {row['name']} "
            f"-source $klt_gen_source_{index} {ratio} $klt_gen_pin_{index}"
        )
        if "source_latency_ns" in row:
            lines.append(
                f"set_clock_latency -source {row['source_latency_ns']} "
                f"[get_clocks {row['name']}]"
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
