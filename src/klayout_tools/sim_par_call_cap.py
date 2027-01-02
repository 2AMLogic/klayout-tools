"""ngspice par() diagnostics for the batch client and the corner runner."""

from __future__ import annotations

import re
from typing import Any

from ._broken_pipe import print_best_effort
from ._spice_text import logical_lines

#: Warn above 99 per file. Some ngspice versions can run 100 (#12419).
_PAR_CALL_CAP = 99
_PAR_CALL_RE = re.compile(r"\bpar\s*\(", re.IGNORECASE)

_PAR_CALL_CAP_WORKAROUND = (
    "expose the quantity as a node voltage (e.g. a 1 ohm CCVS) and measure "
    "`v(node)`, or capture the sweep with `options.waveforms` (+ "
    "`capture_only`) instead of one `.meas` card per point"
)
LOG_MESSAGE = (
    "ngspice aborted at its limit of " + str(_PAR_CALL_CAP) + " par() calls per "
    "input file ({raw}); every measurement then reports no value. To stay "
    "under the cap, " + _PAR_CALL_CAP_WORKAROUND
)


# FIND reports the missing vector without a measurement name. Other forms
# (e.g. AVG) quote it in an "Error: measure ..." line. In both cases the
# next line echoes the failed card with the generated vector substituted.
_MISSING_HELPER_RE = re.compile(
    r"^[ \t]*Error:\s*(?:measure\s+\S+\s+\S+\s*:\s*)?"
    r"no such vector as\s+'?(?P<vector>v\(pa_\d+\))'?\.?\s+"
    r"\.meas(?:ure)?\s+\S+\s+(\S+)\s+.*?\b(?P=vector).*\bfailed!\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def missing_helpers(log_text: str, save_mode: str) -> dict[str, str]:
    """Map failed card names to their missing vector under netlist saves.

    Use the full log because the corner's no_such_vector diagnostic retains
    only the first miss, which can belong to a different measurement.
    """
    if save_mode != "netlist":
        return {}
    return {
        name.lower(): vector for vector, name in _MISSING_HELPER_RE.findall(log_text)
    }


def missing_helper_hint(spice: str, helper: str | None) -> str:
    """A user node named pa_NN alone is no evidence of a par() call."""
    if not helper:
        return ""
    card = " ".join(logical_lines(spice))
    if not _PAR_CALL_RE.search(card) or helper.lower() in card.lower():
        return ""
    return (
        ' -- options.save_mode is "netlist", so the netlist\'s .save cards '
        f"left the ngspice par() helper vector {helper} unsaved. Saving the "
        "inputs alone misses this helper, whose name depends on deck order. "
        "Put the expression on a named behavioral B source "
        "(Bscaled scaled 0 V = '<expression>'), add .save v(scaled) to the "
        "netlist and measure v(scaled) directly "
        'in place of par(), or omit options.save_mode (default "all")'
    )


def deck_preflight(text: str) -> list[dict[str, str]]:
    """Check the entire deck just before the worker invokes ngspice."""
    count = len(_PAR_CALL_RE.findall(text))
    if count <= _PAR_CALL_CAP:
        return []
    return [
        {
            "severity": "warning",
            "code": "par_call_cap",
            "message": f"the corner deck contains {count} par() calls; ngspice "
            f"allows at most {_PAR_CALL_CAP} per input file and aborts the run "
            "beyond that. To stay under the cap, " + _PAR_CALL_CAP_WORKAROUND,
        }
    ]


def batch_preflight(
    measurements: list[dict[str, Any]], *, dry_run: bool
) -> list[dict[str, str]]:
    """Report once in a dry run or on stderr before submission (#12419).

    Every corner gets the same cards, even when split across jobs.
    """
    count = sum(
        len(_PAR_CALL_RE.findall(spec["spice"]))
        for spec in measurements
        if spec.get("spice") is not None
    )
    if count <= _PAR_CALL_CAP:
        return []
    message = (
        f"measurements[].spice adds {count} par() calls to each corner deck, "
        f"above the warning threshold of {_PAR_CALL_CAP} per input file. "
        "ngspice may abort even if the sweep is split across jobs. "
        "To stay under the cap, " + _PAR_CALL_CAP_WORKAROUND
    )
    if dry_run:
        return [{"severity": "warning", "code": "par_call_cap", "message": message}]
    # A deferred warning would reach a JSON caller only after the jobs finish.
    print_best_effort(f"klt sim: warning: par_call_cap - {message}")
    return []
