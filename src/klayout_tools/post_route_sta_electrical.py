"""Electrical-check (``report_check_types``) Tcl, markers, parsers and the
per-corner ``electrical_checks`` block for ``klt sta``.

Split out of :mod:`klayout_tools.post_route_sta` (issues #3005, #5241) to keep
that module under its file-size ceiling. The Tcl emitter and the report
builder live here with the markers and parsers they share (issue #8709), so
one limit class is read and edited in one place.
"""

from __future__ import annotations

import math
import re
from typing import Any

from ._sta_request_diag import extract_block as _extract_block
from .post_route_sta_limit_census import (
    _MAX_CAP_CENSUS_BEGIN,
    _MAX_CAP_CENSUS_END,
    _MAX_SLEW_CENSUS_BEGIN,
    _MAX_SLEW_CENSUS_END,
    _MIN_PERIOD_CENSUS_BEGIN,
    _MIN_PERIOD_CENSUS_END,
    _MIN_PULSE_CENSUS_BEGIN,
    _MIN_PULSE_CENSUS_END,
    _limit_census_lines,
    _limit_report_fields,
)

#: Marker pairs and sentinels for the per-corner ``electrical_checks`` block
#: (issue #3005): one ``report_check_types -violators`` region per limit class,
#: followed by that class's limit census (issue #11278, see
#: :mod:`klayout_tools.post_route_sta_limit_census`).
#: See :func:`_electrical_check_lines` / :func:`_parse_electrical_check`.
_MAX_SLEW_BEGIN = "===KLT_STA_MAX_SLEW_BEGIN==="
_MAX_SLEW_END = "===KLT_STA_MAX_SLEW_END==="
_MAX_CAP_BEGIN = "===KLT_STA_MAX_CAP_BEGIN==="
_MAX_CAP_END = "===KLT_STA_MAX_CAP_END==="
_MIN_PULSE_BEGIN = "===KLT_STA_MIN_PULSE_BEGIN==="
_MIN_PULSE_END = "===KLT_STA_MIN_PULSE_END==="
_MIN_PERIOD_BEGIN = "===KLT_STA_MIN_PERIOD_BEGIN==="
_MIN_PERIOD_END = "===KLT_STA_MIN_PERIOD_END==="
_ELECTRICAL_OK = "KLT_ELECTRICAL_OK"
_ELECTRICAL_UNSUPPORTED = "KLT_ELECTRICAL_UNSUPPORTED"
_ELECTRICAL_NET_PREFIX = "KLT_ELECTRICAL_NET"
#: One numeric column of a ``report_check_types`` violator row: an optionally
#: signed decimal (``1.50000``, ``-0.97396``, ``.5``) or scientific (``1e+39``)
#: literal, and nothing else -- ``1..47380`` fails here, by pattern, before
#: ``float()`` is consulted (issues #9589, #10054).
_ELECTRICAL_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[-+]?\d+)?"
#: One violator row of ``report_check_types``: ``<pin> <limit> <value> <slack>
#: (VIOLATED)`` -- exactly five whitespace-separated columns. OpenSTA prints a
#: pin unescaped and without whitespace (a bus bit reads ``u0/Y[3]`` on
#: OpenROAD ``26Q3-1510-g6cb3f2b704``), so the pin is one token and a row with
#: surplus or spliced columns is rejected instead of its pin group absorbing
#: them (issue #10054: ``u_x/_09491_/DE 1.50000 2.47396 -0.97396 -0.97396
#: (VIOLATED)`` used to read as the pin ``u_x/_09491_/DE 1.50000``).
_ELECTRICAL_ROW_RE = re.compile(
    rf"^(?P<pin>\S+)\s+(?P<limit>{_ELECTRICAL_NUMBER})\s+"
    rf"(?P<value>{_ELECTRICAL_NUMBER})\s+(?P<slack>{_ELECTRICAL_NUMBER})"
    r"\s+\(VIOLATED\)\s*$",
    re.IGNORECASE,
)
#: One violator row of ``report_check_types -min_pulse_width`` / ``-min_period``
#: (issue #5241): ``<pin> [(low|high)] <required> <actual> <slack> (VIOLATED)``
#: (captured on OpenROAD 26Q3). The optional edge qualifier is dropped from the
#: pin name; the slack is the last numeric column.
_SLACK_ROW_RE = re.compile(
    r"^(?P<pin>\S+)(?:\s+\((?:low|high|rise|fall)\))?\s+"
    r"(?P<required>-?[\d.]+(?:e[-+]?\d+)?)\s+"
    r"(?P<actual>-?[\d.]+(?:e[-+]?\d+)?)\s+"
    r"(?P<slack>-?[\d.]+(?:e[-+]?\d+)?)\s+\(VIOLATED\)\s*$",
    re.IGNORECASE,
)
#: Parse-failure diagnostics (issue #9589). A class with ``(VIOLATED)`` rows
#: ``klt sta`` cannot read stays ``"unsupported"`` (a partial table must never
#: read as ``checked``) but reports how much of the table was readable and a
#: bounded sample of what was not.
_UNPARSED_SAMPLE_ROWS = 5
_UNPARSED_ROW_CHARS = 200


def _unparsed_diagnostics(readable: int, unparsed: list[str]) -> dict[str, Any]:
    """The additive ``readable_violation_count`` / ``unparsed_row_count`` /
    ``unparsed_sample`` members of an ``"unsupported"`` class (issue #9589)."""
    return {
        "readable_violation_count": readable,
        "unparsed_row_count": len(unparsed),
        "unparsed_sample": [
            row[:_UNPARSED_ROW_CHARS] for row in unparsed[:_UNPARSED_SAMPLE_ROWS]
        ],
    }


def _partial_diagnostics(
    rows: list[tuple[str, float, float]], unparsed: list[str]
) -> dict[str, Any]:
    """The partial observations of a maximum-limit class that unreadable rows
    left ``"unsupported"`` (issue #10054): the #9589 members plus
    ``observed_marked_row_count`` (one per ``(VIOLATED)`` data line, readable
    or not; net rows excluded) and the worst of the readable rows alone
    (``readable_worst_excess`` / ``readable_worst_pin``, ``null`` when none
    is readable). A damaged line may carry duplicated or spliced fragments,
    so none of these is the engine's true violator count or its global worst
    violator."""
    worst = max(rows, key=lambda row: row[2], default=None)
    return {
        **_unparsed_diagnostics(len(rows), unparsed),
        "observed_marked_row_count": len(rows) + len(unparsed),
        "readable_worst_excess": round(worst[2], 5) if worst is not None else None,
        "readable_worst_pin": worst[0] if worst is not None else None,
    }


def _electrical_check_lines(*, min_pulse_width_census: bool = True) -> list[str]:
    """Marker-delimited max-transition / max-capacitance / min-pulse-width /
    min-period violator reports (issues #3005, #5241), run in the same
    session as the timing numbers once its parasitics are set up: against
    the extracted parasitics when a ``spef`` was given, otherwise the
    LEF/DEF-only wire models or a netlist session's wire-load estimate
    (issue #9740).

    Units are pinned with ``set_cmd_units`` (``ns`` / ``pF``) so the report
    is in the units the response states regardless of the Liberty's own.
    Each report runs through ``sta::redirect_string_begin``/``_end`` inside a
    ``catch`` and is then printed line by line (issue #9589: one ``puts`` of a
    large table corrupts rows on stdout; the capture itself does not).
    A clean design prints nothing from ``report_check_types``, so
    the explicit ``KLT_ELECTRICAL_OK`` sentinel is what distinguishes
    "checked, zero violations" from a command that never ran
    (``KLT_ELECTRICAL_UNSUPPORTED`` when the ``catch`` fired, after ending the
    redirect so later output is not swallowed; a missing
    block is ``not_run``). For every violating pin a ``KLT_ELECTRICAL_NET``
    row maps it to its net (ports are their own net) so distinct nets can be
    counted. By default each violator block has its own limit-census block
    (issue #11278): the same report with every check listed, counted inside
    the session, after the violator block's end marker so the two are read
    independently. On large clock trees callers can omit the expensive
    pulse-width table while keeping its violator report (#12641)."""
    lines = ["set_cmd_units -time ns -capacitance pF"]
    for flag, begin, end, census_begin, census_end, population in (
        (
            "-max_slew",
            _MAX_SLEW_BEGIN,
            _MAX_SLEW_END,
            _MAX_SLEW_CENSUS_BEGIN,
            _MAX_SLEW_CENSUS_END,
            "slew_pins",
        ),
        (
            "-max_capacitance",
            _MAX_CAP_BEGIN,
            _MAX_CAP_END,
            _MAX_CAP_CENSUS_BEGIN,
            _MAX_CAP_CENSUS_END,
            "cap_pins",
        ),
        (
            "-min_pulse_width",
            _MIN_PULSE_BEGIN,
            _MIN_PULSE_END,
            _MIN_PULSE_CENSUS_BEGIN,
            _MIN_PULSE_CENSUS_END,
            "clock_end_edges",
        ),
        (
            "-min_period",
            _MIN_PERIOD_BEGIN,
            _MIN_PERIOD_END,
            _MIN_PERIOD_CENSUS_BEGIN,
            _MIN_PERIOD_CENSUS_END,
            "clock_end_pins",
        ),
    ):
        lines += [
            f'puts "{begin}"',
            "set klt_elec_rep {}",
            "if {[catch {",
            "  sta::redirect_string_begin",
            f"  report_check_types {flag} -violators -digits 5",
            "  set klt_elec_rep [sta::redirect_string_end]",
            "} klt_elec_msg]} {",
            # A throw after redirect_string_begin leaves the redirect active
            # (verified on OpenROAD 26Q3), swallowing every later puts.
            "  catch {sta::redirect_string_end}",
            f'  puts "{_ELECTRICAL_UNSUPPORTED}"',
            "} else {",
            # One `puts` per line, never one `puts` of the whole table: a
            # single multi-hundred-KB `puts` to stdout splices bytes between
            # neighbouring rows (issue #9589; 102 of 18 000 rows on a 3 000
            # violator set, while `sta::redirect_string` itself and
            # line-at-a-time output were clean over the same rows).
            '  foreach klt_elec_line [split $klt_elec_rep "\\n"] {',
            "    puts $klt_elec_line",
            '    if {[string match "*(VIOLATED)*" $klt_elec_line]} {',
            # `lindex` list-parses the whole row and raises on an unbalanced `{`
            # or `"` (issue #9599); this loop is outside the report `catch`, so
            # an unguarded raise would abort the script and turn every later
            # marker block into `not_run`. Fall back to the first
            # whitespace-delimited field (`split` is a string op and never
            # throws), costing a corrupt row only its list-aware pin parse.
            "      if {[catch {lindex $klt_elec_line 0} klt_elec_pin]} {",
            "        set klt_elec_pin [lindex [split [string trim $klt_elec_line]] 0]",
            "      }",
            "      set klt_elec_obj [get_pins -quiet $klt_elec_pin]",
            "      if {[llength $klt_elec_obj]} {",
            "        set klt_elec_net [get_nets -quiet -of_objects $klt_elec_obj]",
            "        set klt_elec_net_name [expr {[llength $klt_elec_net] ? "
            "[get_full_name $klt_elec_net] : $klt_elec_pin}]",
            "      } else {",
            "        set klt_elec_net_name $klt_elec_pin",
            "      }",
            f'      puts "{_ELECTRICAL_NET_PREFIX} $klt_elec_pin $klt_elec_net_name"',
            "    }",
            "  }",
            f'  puts "{_ELECTRICAL_OK}"',
            "}",
            f'puts "{end}"',
        ]
        if flag != "-min_pulse_width" or min_pulse_width_census:
            lines += _limit_census_lines(census_begin, census_end, flag, population)
    return lines


def _electrical_class(
    coverage: str,
    unit: str,
    rows: list[tuple[str, float, float]],
    nets: set[str],
    unparsed: list[str] | None = None,
) -> dict[str, Any]:
    """One limit class of the ``electrical_checks`` block. Counts, excess and
    pin are ``null`` unless ``coverage == "checked"``. ``unparsed`` (the raw
    rows that could not be read, issue #9589) adds the diagnostics members to
    an ``"unsupported"`` class; ``rows`` is then the readable remainder, whose
    own worst row is reported as a partial observation (issue #10054)."""
    checked = coverage == "checked"
    worst = max(rows, key=lambda row: row[2], default=None) if checked else None
    result = {
        "coverage": coverage,
        "limit_source": "liberty",
        "unit": unit,
        "violation_count": len(rows) if checked else None,
        "net_count": len(nets) if checked else None,
        "worst_excess": round(worst[2], 5) if worst is not None else None,
        "worst_pin": worst[0] if worst is not None else None,
    }
    if unparsed:
        result.update(_partial_diagnostics(rows, unparsed))
    return result


def _electrical_slack_row(line: str) -> tuple[str, float] | None:
    """``(pin, slack)`` of one ``-min_pulse_width`` / ``-min_period`` row, or
    ``None`` unless every numeric column is a finite number (issue #9589: a
    corrupted column such as ``0..07557`` matches the row pattern but is not
    a float, and must be reported as unreadable rather than raise)."""
    match = _SLACK_ROW_RE.match(line)
    if not match:
        return None
    try:
        values = [float(match.group(g)) for g in ("required", "actual", "slack")]
    except ValueError:
        return None
    if not all(map(math.isfinite, values)):
        return None
    return match.group("pin"), values[2]


def _slack_violator_rows(
    stdout: str, begin: str, end: str
) -> tuple[str, list[tuple[str, float]], list[str]]:
    """Coverage, readable pin/slack pairs and malformed rows for one minimum
    limit. A damaged violator table retains its observations for diagnostics
    even when the full violation count is unknown (issue #9589)."""
    block = _extract_block(stdout, begin, end, whole_lines=True)
    if block is None:
        return "not_run", [], []
    if _ELECTRICAL_UNSUPPORTED in block or _ELECTRICAL_OK not in block:
        return "unsupported", [], []
    rows: list[tuple[str, float]] = []
    unparsed: list[str] = []
    for line in block.splitlines():
        if line.startswith(_ELECTRICAL_NET_PREFIX + " "):
            continue
        if "(VIOLATED)" not in line.upper():
            continue
        row = _electrical_slack_row(line.strip())
        if row is None:
            unparsed.append(line.strip())
        else:
            rows.append(row)
    coverage = "unsupported" if unparsed else "checked"
    return coverage, rows, unparsed


def _electrical_slack_check(
    stdout: str,
    begin: str,
    end: str,
    census_begin: str,
    census_end: str,
    count_unit: str,
    *,
    census_enabled: bool = True,
) -> dict[str, Any]:
    """Combine the violators and all-check census for one minimum-limit class."""
    coverage, rows, unparsed = _slack_violator_rows(stdout, begin, end)
    report = _limit_report_fields(
        stdout,
        census_begin,
        census_end,
        count_unit,
        with_slack=True,
        enabled=census_enabled,
    )
    worst = min(rows, key=lambda row: row[1], default=None)
    minimum = report["min_slack_ns"]
    # A missing whole row can pass the census population check as an unlimited
    # pin or edge. Every readable violation bounds the all-check minimum.
    if worst is not None and minimum is not None and minimum > worst[1]:
        report.update(min_slack_ns=None, min_slack_pin=None)
    if unparsed:
        report.update(_unparsed_diagnostics(len(rows), unparsed))
    checked = coverage == "checked"
    return {
        "coverage": coverage,
        "limit_source": "liberty",
        "unit": "ns",
        "violation_count": len(rows) if checked else None,
        "worst_slack_ns": round(worst[1], 5) if checked and worst else None,
        "worst_pin": worst[0] if checked and worst else None,
        **report,
    }


def _electrical_limit_row(line: str) -> tuple[str, float, float] | None:
    """``(pin, limit, excess)`` of one maximum-limit row, or ``None`` unless
    it is exactly ``<pin> <limit> <value> <slack> (VIOLATED)`` with a
    whitespace-free pin and three finite numbers. The pin is never a run of
    surplus columns (issue #10054); a number with two decimal points or an
    overflowing exponent is unreadable rather than an exception (issue
    #9589)."""
    match = _ELECTRICAL_ROW_RE.fullmatch(line)
    if not match:
        return None
    try:
        limit, value, slack = map(float, match.group("limit", "value", "slack"))
    except ValueError:
        return None
    excess = value - limit
    if not all(map(math.isfinite, (limit, value, slack, excess))):
        return None
    return match.group("pin"), limit, excess


def _parse_electrical_check(
    stdout: str, begin: str, end: str, unit: str
) -> dict[str, Any]:
    """Parse one ``report_check_types -violators`` block (issue #3005).

    ``coverage`` is ``"not_run"`` when the markers are absent (the session
    never reached the block), ``"unsupported"`` when the Tcl ``catch`` fired,
    or a marked violator is unreadable, and ``"checked"`` for a complete
    report closed by the ``KLT_ELECTRICAL_OK`` sentinel.
    ``worst_excess`` is ``value - limit`` of the worst violator (positive).
    An ``"unsupported"`` class caused by unreadable rows (not by the ``catch``
    or a missing sentinel) also carries ``readable_violation_count``,
    ``unparsed_row_count`` and a bounded ``unparsed_sample`` (issue #9589),
    plus ``observed_marked_row_count`` and the readable-only
    ``readable_worst_excess`` / ``readable_worst_pin`` (issue #10054); the
    authoritative counts stay ``null`` because a partial table must not read
    as ``checked``."""
    block = _extract_block(stdout, begin, end)
    if block is None:
        return _electrical_class("not_run", unit, [], set())
    if _ELECTRICAL_UNSUPPORTED in block or _ELECTRICAL_OK not in block:
        return _electrical_class("unsupported", unit, [], set())
    rows: list[tuple[str, float, float]] = []
    nets: set[str] = set()
    unparsed: list[str] = []
    for line in block.splitlines():
        if line.startswith(_ELECTRICAL_NET_PREFIX + " "):
            parts = line.split(None, 2)
            if len(parts) == 3:
                nets.add(parts[2].strip())
            continue
        if "(VIOLATED)" not in line.upper():
            continue
        row = _electrical_limit_row(line.strip())
        if row is None:
            unparsed.append(line.strip())
        else:
            rows.append(row)
    if unparsed:
        return _electrical_class("unsupported", unit, rows, nets, unparsed)
    return _electrical_class("checked", unit, rows, nets)


def _electrical_checks_block(
    stdout: str, has_spef: bool, *, min_pulse_width_census: bool = True
) -> dict[str, Any]:
    """The per-corner ``electrical_checks`` response block (issue #3005).

    ``parasitics_source`` is ``"spef"`` when the numbers are against the
    caller-supplied extracted SPEF, and ``"none"`` for LEF/DEF-only wire
    models or a netlist session's wire-load estimate (issue #9740), whose
    effective model the ``wire_load`` block reports.

    Each class also carries ``limit_census`` (issue #11278): how many pins
    or checks had a limit, how many had none, and how many the engine
    skipped, read from that class's own census block independently of the
    violator table. The two minimum-limit classes also report the smallest
    slack and its pin when the all-check report establishes them."""
    return {
        "parasitics_source": "spef" if has_spef else "none",
        "max_transition": {
            **_parse_electrical_check(stdout, _MAX_SLEW_BEGIN, _MAX_SLEW_END, "ns"),
            **_limit_report_fields(
                stdout, _MAX_SLEW_CENSUS_BEGIN, _MAX_SLEW_CENSUS_END, "pins"
            ),
        },
        "max_capacitance": {
            **_parse_electrical_check(stdout, _MAX_CAP_BEGIN, _MAX_CAP_END, "pF"),
            **_limit_report_fields(
                stdout, _MAX_CAP_CENSUS_BEGIN, _MAX_CAP_CENSUS_END, "pins"
            ),
        },
        "min_pulse_width": _electrical_slack_check(
            stdout,
            _MIN_PULSE_BEGIN,
            _MIN_PULSE_END,
            _MIN_PULSE_CENSUS_BEGIN,
            _MIN_PULSE_CENSUS_END,
            "checks",
            census_enabled=min_pulse_width_census,
        ),
        "min_period": _electrical_slack_check(
            stdout,
            _MIN_PERIOD_BEGIN,
            _MIN_PERIOD_END,
            _MIN_PERIOD_CENSUS_BEGIN,
            _MIN_PERIOD_CENSUS_END,
            "pins",
        ),
    }
