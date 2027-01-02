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
the summary (including the minimum slack for pulse width and period) and a
bounded sample reach stdout. A whole table per class would add megabytes
on a large design. Each class is counted against the
population the engine itself evaluates, established on OpenROAD
``26Q3-1510-g6cb3f2b704``:

- ``max_transition`` / ``max_capacitance`` (unit ``pins``): every instance
  pin and port of the linked design. Both checks leave out the pins
  ``sta::is_ideal_clock`` marks. ``max_capacitance`` also leaves out every
  pin that is not a driver (instance inputs, output ports) and every constant
  driver (a tie cell's outputs). Those are ``skipped_count``, never compared.
  The engine's one other skip, ``set_disable_timing``, is a command
  ``klt sta`` never issues.
- ``min_pulse_width`` (unit ``checks``: one per pin and edge) and
  ``min_period`` (unit ``pins``): every *clock end* a clock reaches -- a pin
  or port with no enabled wire or combinational arc out of it, which is
  OpenSTA's own ``isClkEnd``. That is each register clock pin, and also any
  other pin the clock stops at, such as a flop's ``RESET_B`` driven by a
  clock. A register clock pin no clock reaches is skipped (no waveform to
  measure).

Counts and samples are ``null`` when the census did not run or could not
be read. Only a census disabled by request carries ``omitted_reason``
(issue #12641). The violator tables are parsed independently.
"""

from __future__ import annotations

import math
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
#: sample rows, one minimum-slack row for minimum limits with evaluated
#: checks, and a closing sentinel. A raised census emits only the
#: unsupported sentinel.
_LIMIT_CENSUS = "KLT_LIMIT_CENSUS"
_LIMIT_UNLIMITED = "KLT_LIMIT_UNLIMITED"
_LIMIT_MIN_SLACK = "KLT_LIMIT_MIN_SLACK"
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
    r"^"
    + r"\s+".join(rf"{name}=(?P<{name}>\d{{1,18}})" for name in _CENSUS_FIELDS)
    + r"$"
)
# OpenSTA prints decimal or scientific notation. Tcl's native double check
# also accepts hex, Inf and NaN, which are invalid in this table.
_REPORT_NUMBER = r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
_MIN_SLACK_RE = re.compile(rf"{_LIMIT_MIN_SLACK} ({_REPORT_NUMBER}) (\S+)")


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


def _limit_census_table_lines(edges: bool, with_slack: bool) -> list[str]:
    """Collect the keys of every check the engine reported: the pin name of
    each row, plus its ``(low)`` / ``(high)`` edge for the pulse-width class,
    whose unit is the check rather than the pin.

    A non-empty report is a header closed by a dashed rule, then one row per
    check. Every non-blank line after the rule must read as a whole row --
    name, edge (pulse width only), three numbers, ``(MET)`` / ``(VIOLATED)``
    -- or the census raises: a damaged row skipped here would count its pin
    as unlimited. ``split`` builds the field list, never ``lindex`` on the
    raw row: a pin name with an unbalanced brace must not raise here
    (issue #9599)."""
    unreadable = 'error "limit census: unreadable report row"'
    lines = []
    invalid_number = "![string is double -strict $klt_number]"
    if with_slack:
        lines.append("  set klt_min_slack Inf")
        invalid_number = (
            f"![regexp {{^{_REPORT_NUMBER}$}} $klt_number] "
            "|| abs(double($klt_number)) == Inf"
        )
    lines += [
        "  unset -nocomplain klt_limited",
        "  array set klt_limited {}",
        "  set klt_in_rows 0",
        '  foreach klt_line [split $klt_census_rep "\\n"] {',
        "    set klt_line [string trim $klt_line]",
        '    if {$klt_line eq ""} {',
        "      continue",
        "    }",
        "    set klt_fields [lsearch -all -inline -not -exact [split $klt_line] {}]",
        "    set klt_is_row [expr {[lindex $klt_fields end] in {(MET) (VIOLATED)}}]",
        "    if {!$klt_in_rows} {",
        "      if {$klt_is_row} {",
        f"        {unreadable}",
        "      }",
        "      set klt_in_rows [regexp {^-+$} $klt_line]",
        "      continue",
        "    }",
        f"    if {{!$klt_is_row || [llength $klt_fields] != {6 if edges else 5}}} {{",
        f"      {unreadable}",
        "    }",
        "    foreach klt_number [lrange $klt_fields end-3 end-1] {",
        f"      if {{{invalid_number}}} {{",
        f"        {unreadable}",
        "      }",
        "    }",
        "    set klt_key [lindex $klt_fields 0]",
    ]
    if with_slack:
        lines += [
            "    set klt_slack [lindex $klt_fields end-1]",
            "    if {$klt_slack < $klt_min_slack} {",
            "      set klt_min_slack $klt_slack",
            "      set klt_min_pin $klt_key",
            "    }",
        ]
    if edges:
        lines += [
            "    if {[lindex $klt_fields 1] ni {(low) (high)}} {",
            f"      {unreadable}",
            "    }",
            '    append klt_key " " [lindex $klt_fields 1]',
        ]
    lines += [
        "    set klt_limited($klt_key) 1",
        "  }",
        '  if {!$klt_in_rows && [string trim $klt_census_rep] ne ""} {',
        f"    {unreadable}",
        "  }",
    ]
    return lines


#: Sets ``klt_clock_end`` for ``$klt_pin`` the way OpenSTA's ``isClkEnd``
#: does: a pin vertex with no enabled wire or combinational arc out of it.
_CLOCK_END_LINES = (
    "    set klt_clock_end 0",
    "    foreach klt_vertex [$klt_pin vertices] {",
    "      set klt_is_end 1",
    "      set klt_arc_iter [$klt_vertex out_edge_iterator]",
    "      while {[$klt_arc_iter has_next]} {",
    "        set klt_arc [$klt_arc_iter next]",
    "        set klt_role [$klt_arc role]",
    '        if {($klt_role eq "wire" || $klt_role eq "combinational")',
    "            && ![$klt_arc is_disabled_constraint]",
    "            && ![$klt_arc is_disabled_cond_default]",
    "            && ![$klt_arc is_disabled_loop]} {",
    "          set klt_is_end 0",
    "        }",
    "      }",
    "      $klt_arc_iter finish",
    "      if {$klt_is_end} {",
    "        set klt_clock_end 1",
    "      }",
    "    }",
)


def _limit_census_population_lines(population: str) -> list[str]:
    """Count the population against the reported checks.

    ``population`` counts every member before any skip, so the four
    printed counts satisfy ``limited + unlimited + skipped == population``.
    ``slew_pins`` / ``cap_pins``: every instance pin and port, less the ones
    that class's check never looks at. ``clock_end_pins``: clock ends a
    clock reaches, plus unclocked register clock pins (skipped).
    ``clock_end_edges``: the ``low`` and ``high`` edge of each of those, so a
    pin is two checks and an unclocked one is skipped twice."""
    edges = population == "clock_end_edges"
    lines = [
        "  set klt_population 0",
        "  set klt_unlimited 0",
        "  set klt_skipped 0",
        "  set klt_unlimited_sample {}",
        "  foreach klt_pin [concat [get_pins -hierarchical *] "
        "[::sta::get_ports_or_pins *]] {",
    ]
    if population in ("slew_pins", "cap_pins"):
        skip = "[::sta::is_ideal_clock $klt_pin]"
        if population == "cap_pins":
            skip += (
                " || ![$klt_pin is_driver] "
                "|| [::sta::pin_sim_logic_value $klt_pin] in {0 1}"
            )
        lines += [
            "    set klt_name [get_full_name $klt_pin]",
            "    incr klt_population",
            f"    if {{{skip}}} {{",
            "      incr klt_skipped",
            "      continue",
            "    }",
        ]
    else:
        per_pin = "2" if edges else "1"
        lines += [
            "    set klt_has_clock [llength [get_property $klt_pin clocks]]",
            "    if {!$klt_has_clock && ![get_property $klt_pin is_register_clock]} {",
            "      continue",
            "    }",
            *_CLOCK_END_LINES,
            "    if {!$klt_clock_end} {",
            "      continue",
            "    }",
            f"    incr klt_population {per_pin}",
            "    if {!$klt_has_clock} {",
            f"      incr klt_skipped {per_pin}",
            "      continue",
            "    }",
            "    set klt_name [get_full_name $klt_pin]",
        ]
    key = "klt_key" if edges else "klt_name"
    check = [
        f"if {{![info exists klt_limited(${key})]}} {{",
        "  incr klt_unlimited",
        f"  if {{[llength $klt_unlimited_sample] < {_UNLIMITED_SAMPLE_SIZE}}} {{",
        f"    lappend klt_unlimited_sample ${key}",
        "  }",
        "}",
    ]
    if edges:
        lines += [
            "    foreach klt_edge {low high} {",
            '      set klt_key "$klt_name ($klt_edge)"',
            *(f"      {line}" for line in check),
            "    }",
        ]
    else:
        lines += [f"    {line}" for line in check]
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
    with_slack = flag in ("-min_pulse_width", "-min_period")
    margin_lines = []
    if with_slack:
        margin_lines = [
            "  if {$klt_limited_count > 0} {",
            f'    puts "{_LIMIT_MIN_SLACK} $klt_min_slack $klt_min_pin"',
            "  }",
        ]
    return [
        f'puts "{begin}"',
        "set klt_census_rep {}",
        "if {[catch {",
        "  sta::redirect_string_begin",
        f"  report_check_types {flag} -max_count {_CENSUS_MAX_COUNT} "
        "-no_line_splits -digits 5",
        "  set klt_census_rep [sta::redirect_string_end]",
        *_limit_census_table_lines(population == "clock_end_edges", with_slack),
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
        *margin_lines,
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
    ``None`` unless the row is exactly those four ``name=value`` pairs. The
    digit bound keeps ``int`` below Python's conversion limit, so an absurd
    count reads as unknown instead of raising."""
    match = _CENSUS_SUMMARY_RE.fullmatch(line[len(_LIMIT_CENSUS) + 1 :].strip())
    if match is None:
        return None
    return {name: int(match.group(name)) for name in _CENSUS_FIELDS}


def _parse_limit_census(lines: list[str], unit: str) -> dict[str, Any]:
    """The ``limit_census`` member of one class.

    ``not_run``-like states -- no markers, a raised census
    (``KLT_LIMIT_CENSUS_UNSUPPORTED``), a block the sentinel did not close,
    a malformed summary, a sample that does not match ``unlimited``, or
    counts that do not add up to ``population`` -- all give the
    :func:`_empty_census` members (``null``, never ``0``)."""
    result = _empty_census(unit)
    summary: dict[str, int] | None = None
    sample: list[str] = []
    closed = False
    for line in lines:
        # Whole line only: a pin name may contain the sentinel's text.
        if line == _LIMIT_CENSUS_UNSUPPORTED:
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


def _parse_min_slack(
    lines: list[str], sample_size: int
) -> tuple[float | None, str | None]:
    """Expect the validated summary and samples, one margin, then the sentinel."""
    if len(lines) == sample_size + 3 and lines[-1] == _LIMIT_CENSUS_OK:
        match = _MIN_SLACK_RE.fullmatch(lines[-2])
        if match and math.isfinite(slack := float(match[1])):
            return slack, match[2]
    return None, None


def _limit_report_fields(
    stdout: str,
    begin: str,
    end: str,
    unit: str,
    *,
    with_slack: bool = False,
    enabled: bool = True,
) -> dict[str, Any]:
    """The census and (for minimum limits) its optional all-check minimum."""
    if enabled:
        block = _extract_block(stdout, begin, end, whole_lines=True) or ""
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        census = _parse_limit_census(lines, unit)
    else:
        lines = []
        census = {**_empty_census(unit), "omitted_reason": "disabled_by_request"}
    fields: dict[str, Any] = {"limit_census": census}
    if with_slack:
        slack, pin = (
            _parse_min_slack(lines, len(census["unlimited_sample"]))
            if census["limited_count"]
            else (None, None)
        )
        fields.update(min_slack_ns=slack, min_slack_pin=pin)
    return fields
