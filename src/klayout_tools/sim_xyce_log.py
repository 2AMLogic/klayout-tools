"""Read the Xyce log: version banner, ``.measure`` scalars and diagnostics.

The ``engine: "xyce"`` branch of ``klt sim`` (issue #2016) writes a deck,
runs ``sim.XYCE_BINARY -b <deck> -l <log>`` and then reads the engine's
verdict back out of that plain-text log -- Xyce stamps its version banner
into the log rather than stdout. This module is that reader. The runner
(``sim._run_corner``) keeps deck generation, dispatch and corner grading,
and calls :func:`extract_version`, :func:`parse_measurements` and
:func:`classify_diagnostics` per corner, so a change to what Xyce prints
is reviewed and tested apart from corner scheduling and subprocess
execution.
"""

from __future__ import annotations

import re

from ._text import line_containing

#: Xyce stamps ``***** This is version XyceNF Release 7.10.0`` (the NF/NORAD
#: distribution labels itself ``XyceNF``; the open-source build reads
#: ``Xyce Release ...``) into the log file ``-l`` writes -- unlike ngspice,
#: whose banner lands on stdout. Version is read from the log for exactly
#: that reason; see ``sim._run_corner``.
VERSION_RE = re.compile(
    r"^\*+ This is version Xyce(?:NF)? Release ([\w.]+)", re.MULTILINE
)

#: Xyce's own "this run never completed" trailer (``Simulation aborted due
#: to error. There are N MSG_FATAL ...``). One pattern serves both readers:
#: it is the abort marker ``sim._recovered_from_stepping`` and
#: ``sim._analysis_aborted_diagnostic`` check for this engine, and the
#: ``unknown`` entry of :data:`DIAGNOSTIC_PATTERNS` classifies it.
SIMULATION_ABORTED_RE = re.compile(r"Simulation aborted due to error", re.IGNORECASE)

#: A successful Xyce ``.measure`` scalar line, in the "Measure Functions"
#: log section. Xyce upper-cases the measurement name and appends
#: analysis-specific trailers after the value, all of which are ignored:
#: ::
#:
#:     VMAX = 9.691320e-01 at time = 6.544640e-09
#:     VOUT_MID = 5.000000e-01 for AT = 2.500000e+00
#:     TPHL = 1.391548e-09 with targ = 3.641548e-09 and trig = 2.250000e-09
#:     VOUT_FINAL = 9.000024e-03
_MEAS_VALUE_RE = re.compile(
    r"^([A-Za-z_]\w*)\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    r"(?:\s|$)"
)

#: A failed Xyce ``.measure`` line: ``TPHL = FAILED with targ = not found
#: and trig = not found``. Like ngspice's ``... failed!``, the failed name
#: is excluded from the parsed values (the caller treats an absent name as
#: "no value" -> ``status: "error"``).
_MEAS_FAILED_RE = re.compile(r"^([A-Za-z_]\w*)\s*=\s*FAILED\b", re.IGNORECASE)


def extract_version(log_text: str) -> str | None:
    match = VERSION_RE.search(log_text or "")
    return match.group(1) if match else None


def _measure_section(log_text: str) -> str:
    """The text of Xyce's ``***** Measure Functions *****`` log section, or
    ``""`` when the run produced none (a section-scoped parse, rather than
    scanning the whole log, so unrelated ``name = value``-shaped lines
    elsewhere in Xyce's verbose output can never masquerade as a
    measurement). The section ends at the next ``*****`` banner.
    """
    marker = log_text.find("Measure Functions")
    if marker < 0:
        return ""
    rest = log_text[marker:]
    banner = rest.find("\n*****")
    return rest[:banner] if banner >= 0 else rest


def parse_measurements(log_text: str) -> dict[str, float]:
    """Parse ``.measure`` scalar results from the Xyce log's "Measure
    Functions" section.

    Xyce upper-cases measurement names in its own output; the returned
    dict's keys are lower-cased so the caller's case-insensitive lookup
    (see ``sim._run_corner``) can match the request's ``measurements[].name``
    verbatim. A failed measurement (``NAME = FAILED ...``) is excluded, the
    same "absent means error" convention ``sim._parse_measurements`` follows
    for ngspice's ``... failed!`` lines.
    """
    values: dict[str, float] = {}
    failed: set[str] = set()
    for raw_line in _measure_section(log_text).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        failed_match = _MEAS_FAILED_RE.match(line)
        if failed_match:
            failed.add(failed_match.group(1).lower())
            continue
        value_match = _MEAS_VALUE_RE.match(line)
        if value_match:
            name, value = value_match.groups()
            values[name.lower()] = float(value)
    for name in failed:
        values.pop(name, None)
    return values


#: Ordered diagnostic classifiers for the Xyce log -- the Xyce-native
#: counterpart of ``sim._DIAGNOSTIC_PATTERNS``, matched against what XyceNF
#: 7.10.0 actually emits (not transcriptions of ngspice's text). Order
#: matters, most specific first: a fatal netlist parse error usually also
#: produces a trailing abort banner, and the more specific code should win.
#:
#: - ``Netlist error``: Xyce's fatal parse/topology failures (e.g. the
#:   bare-``.endl`` library syntax divergence this engine's docs record).
#: - ``Numerically singular matrix found by Amesos``: Xyce's singular-matrix
#:   narration (it "returns zero solution to nonlinear solver!" and
#:   continues) -- downgradeable per ``sim._recovered_from_stepping`` when
#:   every requested measurement still came back.
#: - ``Time step too small``: the classic transient nonconvergence death.
#: - ``Simulation aborted due to error``: the generic fatal trailer
#:   (:data:`SIMULATION_ABORTED_RE`, the same pattern the recovery check
#:   reads), for solver/method failures none of the more specific patterns
#:   caught.
DIAGNOSTIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("netlist", re.compile(r"^\s*Netlist error", re.IGNORECASE | re.MULTILINE)),
    (
        "singular_matrix",
        re.compile(r"Numerically singular matrix", re.IGNORECASE),
    ),
    (
        "nonconvergence",
        re.compile(r"Time step too small|failed to converge", re.IGNORECASE),
    ),
    ("unknown", SIMULATION_ABORTED_RE),
)


def classify_diagnostics(log_text: str) -> list[dict[str, str]]:
    """Classify structured diagnostics from a Xyce log, per
    :data:`DIAGNOSTIC_PATTERNS` (one match per code, same shape and
    severity conventions as ``sim._classify_diagnostics``).
    """
    diagnostics: list[dict[str, str]] = []
    for code, pattern in DIAGNOSTIC_PATTERNS:
        match = pattern.search(log_text)
        if match is None:
            continue
        diagnostics.append(
            {
                "severity": "error",
                "code": code,
                "message": line_containing(log_text, match.start()),
            }
        )
    return diagnostics
