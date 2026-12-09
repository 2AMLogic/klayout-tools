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

#: Marker pairs and sentinels for the per-corner ``electrical_checks`` block
#: (issue #3005): one ``report_check_types -violators`` region per limit class.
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
#: One violator row of ``report_check_types``: ``<pin> <limit> <value> <slack>
#: (VIOLATED)``. Anchored from the right so a pin name is taken verbatim.
_ELECTRICAL_ROW_RE = re.compile(
    r"^(?P<pin>\S.*?)\s+(?P<limit>-?[\d.]+(?:e[-+]?\d+)?)\s+"
    r"(?P<value>-?[\d.]+(?:e[-+]?\d+)?)\s+(?P<slack>-?[\d.]+(?:e[-+]?\d+)?)"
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


def _electrical_check_lines() -> list[str]:
    """Marker-delimited max-transition / max-capacitance / min-pulse-width /
    min-period violator reports (issues #3005, #5241), run in the same
    session that already did ``read_spef`` so the numbers are against the
    extracted parasitics when a ``spef`` was given.

    Units are pinned with ``set_cmd_units`` (``ns`` / ``pF``) so the report
    is in the units the response states regardless of the Liberty's own.
    Each report runs through ``sta::redirect_string_begin``/``_end`` inside a
    ``catch``: a clean design prints nothing from ``report_check_types``, so
    the explicit ``KLT_ELECTRICAL_OK`` sentinel is what distinguishes
    "checked, zero violations" from a command that never ran
    (``KLT_ELECTRICAL_UNSUPPORTED`` when the ``catch`` fired, after ending the
    redirect so later output is not swallowed; a missing
    block is ``not_run``). For every violating pin a ``KLT_ELECTRICAL_NET``
    row maps it to its net (ports are their own net) so distinct nets can be
    counted."""
    lines = ["set_cmd_units -time ns -capacitance pF"]
    for flag, begin, end in (
        ("-max_slew", _MAX_SLEW_BEGIN, _MAX_SLEW_END),
        ("-max_capacitance", _MAX_CAP_BEGIN, _MAX_CAP_END),
        ("-min_pulse_width", _MIN_PULSE_BEGIN, _MIN_PULSE_END),
        ("-min_period", _MIN_PERIOD_BEGIN, _MIN_PERIOD_END),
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
            "  puts $klt_elec_rep",
            '  foreach klt_elec_line [split $klt_elec_rep "\\n"] {',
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
    return lines


def _electrical_class(
    coverage: str, unit: str, rows: list[tuple[str, float, float]], nets: set[str]
) -> dict[str, Any]:
    """One limit class of the ``electrical_checks`` block. Counts, excess and
    pin are ``null`` unless ``coverage == "checked"``."""
    checked = coverage == "checked"
    worst = max(rows, key=lambda row: row[2], default=None) if checked else None
    return {
        "coverage": coverage,
        "limit_source": "liberty",
        "unit": unit,
        "violation_count": len(rows) if checked else None,
        "net_count": len(nets) if checked else None,
        "worst_excess": round(worst[2], 5) if worst is not None else None,
        "worst_pin": worst[0] if worst is not None else None,
    }


def _electrical_slack_class(
    coverage: str, rows: list[tuple[str, float]]
) -> dict[str, Any]:
    """One slack-reported limit class (``min_pulse_width`` / ``min_period``,
    issue #5241). Counts, slack and pin are ``null`` unless
    ``coverage == "checked"``."""
    checked = coverage == "checked"
    worst = min(rows, key=lambda row: row[1], default=None) if checked else None
    return {
        "coverage": coverage,
        "limit_source": "liberty",
        "unit": "ns",
        "violation_count": len(rows) if checked else None,
        "worst_slack_ns": round(worst[1], 5) if worst is not None else None,
        "worst_pin": worst[0] if worst is not None else None,
    }


def _parse_electrical_slack_check(stdout: str, begin: str, end: str) -> dict[str, Any]:
    """Parse one ``-min_pulse_width`` / ``-min_period`` ``-violators`` block
    (issue #5241); coverage semantics match :func:`_parse_electrical_check`.
    If the sentinel closed the block but a violator line could not be parsed
    into a pin and slack, the class is ``"unsupported"`` rather than a
    guessed count."""
    block = _extract_block(stdout, begin, end)
    if block is None:
        return _electrical_slack_class("not_run", [])
    if _ELECTRICAL_UNSUPPORTED in block or _ELECTRICAL_OK not in block:
        return _electrical_slack_class("unsupported", [])
    rows: list[tuple[str, float]] = []
    violated_lines = 0
    for line in block.splitlines():
        if line.startswith(_ELECTRICAL_NET_PREFIX + " "):
            continue
        if "(VIOLATED)" not in line.upper():
            continue
        violated_lines += 1
        match = _SLACK_ROW_RE.match(line.strip())
        if match:
            rows.append((match.group("pin"), float(match.group("slack"))))
    if violated_lines != len(rows):
        return _electrical_slack_class("unsupported", [])
    return _electrical_slack_class("checked", rows)


def _electrical_limit_row(line: str) -> tuple[str, float, float] | None:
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
    ``worst_excess`` is ``value - limit`` of the worst violator (positive)."""
    block = _extract_block(stdout, begin, end)
    if block is None:
        return _electrical_class("not_run", unit, [], set())
    if _ELECTRICAL_UNSUPPORTED in block or _ELECTRICAL_OK not in block:
        return _electrical_class("unsupported", unit, [], set())
    rows: list[tuple[str, float, float]] = []
    nets: set[str] = set()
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
            return _electrical_class("unsupported", unit, [], set())
        rows.append(row)
    return _electrical_class("checked", unit, rows, nets)


def _electrical_checks_block(stdout: str, has_spef: bool) -> dict[str, Any]:
    """The per-corner ``electrical_checks`` response block (issue #3005).
    ``parasitics_source`` says whether the numbers are against the
    caller-supplied extracted SPEF or LEF/DEF-only wire models."""
    return {
        "parasitics_source": "spef" if has_spef else "none",
        "max_transition": _parse_electrical_check(
            stdout, _MAX_SLEW_BEGIN, _MAX_SLEW_END, "ns"
        ),
        "max_capacitance": _parse_electrical_check(
            stdout, _MAX_CAP_BEGIN, _MAX_CAP_END, "pF"
        ),
        "min_pulse_width": _parse_electrical_slack_check(
            stdout, _MIN_PULSE_BEGIN, _MIN_PULSE_END
        ),
        "min_period": _parse_electrical_slack_check(
            stdout, _MIN_PERIOD_BEGIN, _MIN_PERIOD_END
        ),
    }
