"""Limit census for the ``klt sta`` ``electrical_checks`` block (issue #11278).

``report_check_types -violators`` says which pins broke a Liberty limit; it
says nothing about how many pins *had* a limit to break. An empty violators
table read as ``coverage: "checked"``, ``violation_count: 0`` whether the
design was clean or the Liberty declared no limit of that class anywhere
(sky130 declares no ``min_period``). This module adds, per class and corner,
the engine's own count of the checks it compared, and of the pins it could
have compared but had no limit for.

The engine output is a second ``report_check_types <flag> -max_count <all>``
report per class: the same table without ``-violators`` lists every check
that exists, passing or failing. It is counted inside the session, so only
the summary and a bounded sample reach stdout (a whole table per class would
add megabytes on a large design). Each class is counted against the
population the engine itself evaluates, established on OpenROAD
``26Q3-1510-g6cb3f2b704``:

- ``max_transition`` / ``max_capacitance`` (unit ``pins``): every instance
  pin and port of the linked design, less the pins ``sta::is_ideal_clock``
  marks. The engine leaves the fanout of an ideal clock out of both checks,
  so those pins are ``skipped_count``, never compared.
- ``min_pulse_width`` (unit ``checks``: one per register clock pin and
  edge): the ``low`` and ``high`` edge of every register clock pin a clock
  reaches. A register clock pin without a clock is skipped (no waveform to
  measure). A data pin carrying a ``min_pulse_width`` arc, such as a flop's
  ``RESET_B``, is not in the population: the engine evaluates this check at
  register clock pins only.
- ``min_period`` (unit ``pins``): register clock pins a clock reaches,
  skipped as above.

Every member but ``count_unit`` is ``null`` when the census did not run or
could not be read -- never ``0`` -- and the violator tables are parsed
independently of it, so a failed census changes no existing field.
"""

from __future__ import annotations

import re
from typing import Any

from ._sta_request_diag import extract_block as _extract_block

#: One census marker pair per limit class, after that class's violator block.
#: See :func:`_limit_census_lines` / :func:`_parse_limit_census`.
_MAX_SLEW_CENSUS_BEGIN = "===KLT_STA_MAX_SLEW_CENSUS_BEGIN==="
_MAX_SLEW_CENSUS_END = "===KLT_STA_MAX_SLEW_CENSUS_END==="
_MAX_CAP_CENSUS_BEGIN = "===KLT_STA_MAX_CAP_CENSUS_BEGIN==="
_MAX_CAP_CENSUS_END = "===KLT_STA_MAX_CAP_CENSUS_END==="
_MIN_PULSE_CENSUS_BEGIN = "===KLT_STA_MIN_PULSE_CENSUS_BEGIN==="
_MIN_PULSE_CENSUS_END = "===KLT_STA_MIN_PULSE_CENSUS_END==="
_MIN_PERIOD_CENSUS_BEGIN = "===KLT_STA_MIN_PERIOD_CENSUS_BEGIN==="
_MIN_PERIOD_CENSUS_END = "===KLT_STA_MIN_PERIOD_CENSUS_END==="
#: The census protocol: one summary row, up to :data:`_UNLIMITED_SAMPLE_SIZE`
#: sample rows, and a closing sentinel. ``KLT_LIMIT_CENSUS_UNSUPPORTED``
#: replaces all three when the census raised, so a partial census can never
#: read as a complete one.
_LIMIT_CENSUS = "KLT_LIMIT_CENSUS"
_LIMIT_UNLIMITED = "KLT_LIMIT_UNLIMITED"
_LIMIT_CENSUS_OK = "KLT_LIMIT_CENSUS_OK"
_LIMIT_CENSUS_UNSUPPORTED = "KLT_LIMIT_CENSUS_UNSUPPORTED"
#: ``report_check_types`` caps its table at ``-max_count`` rows (one without
#: ``-violators``), so the census asks for more rows than any design has
#: pins.
_CENSUS_MAX_COUNT = 2147483647
#: Population members of the summary row, in the order the session prints
#: them. ``population == limited + unlimited + skipped`` or the census is
#: not reported at all.
_CENSUS_FIELDS = ("population", "limited", "unlimited", "skipped")
_UNLIMITED_SAMPLE_SIZE = 5
#: An over-long sample entry is truncated, like ``unparsed_sample``.
_CENSUS_MEMBER_CHARS = 200
_CENSUS_SUMMARY_RE = re.compile(
    r"^" + r"\s+".join(rf"{name}=(?P<{name}>\d+)" for name in _CENSUS_FIELDS) + r"$"
)


def _empty_census(unit: str) -> dict[str, Any]:
    """The ``limit_census`` of a class whose census is unknown: every
    measured member ``null``, so an absent census never reads as zero."""
    return {
        "count_unit": unit,
        "population": None,
        "limited_count": None,
        "unlimited_count": None,
        "unlimited_sample": None,
        "skipped_count": None,
    }


def _limit_census_table_lines(edges: bool) -> list[str]:
    """Collect the keys of every check the engine reported: the first token
    of each ``(MET)`` / ``(VIOLATED)`` row, plus the ``(low)`` / ``(high)``
    edge qualifier for the pulse-width class, whose unit is the check rather
    than the pin. ``split`` builds the field list, never ``lindex`` on the
    raw row: a pin name with an unbalanced brace must not raise here
    (issue #9599)."""
    lines = [
        "  unset -nocomplain klt_limited",
        "  array set klt_limited {}",
        '  foreach klt_line [split $klt_census_rep "\\n"] {',
        "    set klt_line [string trim $klt_line]",
        '    if {![string match "*(MET)" $klt_line] && '
        '![string match "*(VIOLATED)" $klt_line]} {',
        "      continue",
        "    }",
        "    set klt_fields [split $klt_line]",
        "    set klt_key [lindex $klt_fields 0]",
    ]
    if edges:
        lines += [
            '    if {[lindex $klt_fields 1] eq "(low)" '
            '|| [lindex $klt_fields 1] eq "(high)"} {',
            '      set klt_key "$klt_key [lindex $klt_fields 1]"',
            "    }",
        ]
    lines += [
        "    set klt_limited($klt_key) 1",
        "  }",
    ]
    return lines


def _limit_census_population_lines(population: str) -> list[str]:
    """Count the population against the reported checks.

    ``population`` counts every member before any skip, so the four
    printed counts satisfy ``limited + unlimited + skipped == population``.
    ``pins``: every instance pin and port, with the ideal-clock fanout
    skipped. ``register_pins``: register clock pins, unclocked ones skipped.
    ``register_edges``: the ``low`` and ``high`` edge of each of those
    pins, so a pin is two checks and an unclocked one is skipped twice."""
    lines = [
        "  set klt_population 0",
        "  set klt_unlimited 0",
        "  set klt_skipped 0",
        "  set klt_unlimited_sample {}",
    ]
    if population == "pins":
        lines += [
            "  foreach klt_pin [concat [get_pins -hierarchical *] "
            "[::sta::get_ports_or_pins *]] {",
            "    set klt_name [get_full_name $klt_pin]",
            "    incr klt_population",
            "    if {[::sta::is_ideal_clock $klt_pin]} {",
            "      incr klt_skipped",
            "      continue",
            "    }",
        ]
    else:
        lines += [
            "  foreach klt_pin [get_pins -hierarchical *] {",
            "    if {![get_property $klt_pin is_register_clock]} {",
            "      continue",
            "    }",
        ]
        per_pin = "2" if population == "register_edges" else "1"
        lines += [
            f"    incr klt_population {per_pin}",
            "    if {![llength [get_property $klt_pin clocks]]} {",
            f"      incr klt_skipped {per_pin}",
            "      continue",
            "    }",
            "    set klt_name [get_full_name $klt_pin]",
        ]
        if population == "register_edges":
            lines += ["    foreach klt_edge {low high} {"]
    sample = "lappend klt_unlimited_sample $klt_name"
    if population == "register_edges":
        lines += [
            '      set klt_key "$klt_name ($klt_edge)"',
        ]
        sample = 'lappend klt_unlimited_sample "$klt_name ($klt_edge)"'
    pad = "      " if population == "register_edges" else "    "
    key = "klt_key" if population == "register_edges" else "klt_name"
    lines += [
        pad + f"if {{![info exists klt_limited(${key})]}} {{",
        pad + "  incr klt_unlimited",
        pad + f"  if {{[llength $klt_unlimited_sample] < {_UNLIMITED_SAMPLE_SIZE}}} {{",
        pad + "    " + sample.strip(),
        pad + "  }",
        pad + "}",
    ]
    if population == "register_edges":
        lines += ["    }"]
    lines += ["  }"]
    return lines


def _limit_census_lines(begin: str, end: str, flag: str, population: str) -> list[str]:
    """One marker-delimited census block: ``report_check_types <flag>`` with
    every check listed, captured through ``sta::redirect_string_begin`` /
    ``_end`` like the violator report, then counted inside the session so
    only the summary and the sample are printed. Any raise inside the block
    -- a rejected command, an unknown pin property, a census that does not
    add up -- ends the redirect and prints ``KLT_LIMIT_CENSUS_UNSUPPORTED``
    instead; the closing ``KLT_LIMIT_CENSUS_OK`` sits outside the ``catch``
    so it is printed for a complete census only."""
    return [
        f'puts "{begin}"',
        "set klt_census_rep {}",
        "if {[catch {",
        "  sta::redirect_string_begin",
        f"  report_check_types {flag} -max_count {_CENSUS_MAX_COUNT} "
        "-no_line_splits -digits 5",
        "  set klt_census_rep [sta::redirect_string_end]",
        *_limit_census_table_lines(population == "register_edges"),
        *_limit_census_population_lines(population),
        "  set klt_limited_count [array size klt_limited]",
        "  if {$klt_limited_count + $klt_unlimited + $klt_skipped "
        "!= $klt_population} {",
        '    error "limit census does not add up: $klt_limited_count '
        '+ $klt_unlimited + $klt_skipped != $klt_population"',
        "  }",
        f'  puts "{_LIMIT_CENSUS} population=$klt_population '
        "limited=$klt_limited_count unlimited=$klt_unlimited "
        'skipped=$klt_skipped"',
        f"  foreach klt_name $klt_unlimited_sample {{ puts "
        f'"{_LIMIT_UNLIMITED} $klt_name" }}',
        "} klt_census_msg]} {",
        # A throw after redirect_string_begin leaves the redirect active
        # and would swallow every later puts (issue #9589).
        "  catch {sta::redirect_string_end}",
        f'  puts "{_LIMIT_CENSUS_UNSUPPORTED}"',
        "} else {",
        f'  puts "{_LIMIT_CENSUS_OK}"',
        "}",
        f'puts "{end}"',
    ]


def _parse_census_summary(line: str) -> dict[str, int] | None:
    """The four population counts of one ``KLT_LIMIT_CENSUS`` row, or
    ``None`` unless the row is exactly those four ``name=value`` pairs."""
    match = _CENSUS_SUMMARY_RE.fullmatch(line[len(_LIMIT_CENSUS) + 1 :].strip())
    if match is None:
        return None
    return {name: int(match.group(name)) for name in _CENSUS_FIELDS}


def _parse_limit_census(stdout: str, begin: str, end: str, unit: str) -> dict[str, Any]:
    """The ``limit_census`` member of one class.

    ``not_run``-like states -- no markers, a raised census
    (``KLT_LIMIT_CENSUS_UNSUPPORTED``), a block the sentinel did not close,
    a malformed summary, a sample that does not match ``unlimited``, or
    counts that do not add up to ``population`` -- all give the
    :func:`_empty_census` members (``null``, never ``0``)."""
    result = _empty_census(unit)
    block = _extract_block(stdout, begin, end)
    if block is None:
        return result
    summary: dict[str, int] | None = None
    sample: list[str] = []
    closed = False
    for raw in block.splitlines():
        line = raw.strip()
        if _LIMIT_CENSUS_UNSUPPORTED in line:
            return result
        if line == _LIMIT_CENSUS_OK:
            closed = True
        elif line.startswith(_LIMIT_CENSUS + " "):
            summary = _parse_census_summary(line)
        elif line.startswith(_LIMIT_UNLIMITED + " "):
            sample.append(line[len(_LIMIT_UNLIMITED) + 1 :][:_CENSUS_MEMBER_CHARS])
    if not closed or summary is None:
        return result
    population = summary["population"]
    if summary["limited"] + summary["unlimited"] + summary["skipped"] != population:
        return result
    if len(sample) != min(summary["unlimited"], _UNLIMITED_SAMPLE_SIZE):
        return result
    return {
        "count_unit": unit,
        "population": population,
        "limited_count": summary["limited"],
        "unlimited_count": summary["unlimited"],
        "unlimited_sample": sample,
        "skipped_count": summary["skipped"],
    }


def _limit_census_by_class(stdout: str) -> dict[str, dict[str, Any]]:
    """The ``limit_census`` member of each of the four ``electrical_checks``
    classes, parsed from that corner session's own census blocks."""
    return {
        "max_transition": _parse_limit_census(
            stdout, _MAX_SLEW_CENSUS_BEGIN, _MAX_SLEW_CENSUS_END, "pins"
        ),
        "max_capacitance": _parse_limit_census(
            stdout, _MAX_CAP_CENSUS_BEGIN, _MAX_CAP_CENSUS_END, "pins"
        ),
        "min_pulse_width": _parse_limit_census(
            stdout, _MIN_PULSE_CENSUS_BEGIN, _MIN_PULSE_CENSUS_END, "checks"
        ),
        "min_period": _parse_limit_census(
            stdout, _MIN_PERIOD_CENSUS_BEGIN, _MIN_PERIOD_CENSUS_END, "pins"
        ),
    }
