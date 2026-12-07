"""Name the phase of ngspice's ``Timestep too small`` transient abort.

``Timestep too small`` ends two different failures: a transient that ran and
then could not shrink its timestep any further, and a transient that never
started because ngspice could not find its initial operating point. Both are
classified as ``timestep_too_small`` (issue #2918), always at ``severity:
"error"``, and neither is recoverable, so the code, the severity and the
structured fields cannot tell them apart -- only the ``message`` can (issue
#9182).

The startup evidence is a pair of lines from the same analysis:
``Warning: source stepping failed``, the last operating-point stepping method
ngspice tries, and then the terminal ``Error: Transient op failed, timestep
too small``. ngspice prints them in that order because it falls back to the
plain operating-point iteration (``Note: Transient op started``) once every
stepping method has failed. That fallback can still converge, so the stepping
line alone says nothing: a transient that recovered may abort later at a
positive time, with no ``Transient op failed`` line at all.

Split out of sim.py to keep it under its per-file size ceiling.
"""

from __future__ import annotations

import re

from ._text import line_containing

#: ngspice's terminal line when an analysis could not find its operating
#: point (issue #9182): the transient then never starts. Consumed to the end
#: of its line so a ``Timestep too small`` match can be located inside it.
_TRANSIENT_OP_FAILED_RE = re.compile(
    r"^[ \t]*(?:Error|Warning):\s*Transient op failed\b[^\r\n]*",
    re.IGNORECASE | re.MULTILINE,
)

#: ngspice's own line when its last operating-point stepping method gives up.
#: On its own it is not evidence of anything: the fallback iteration may
#: still converge.
_SOURCE_STEPPING_FAILED_RE = re.compile(
    r"^[ \t]*(?:Error|Warning|Note):\s*source stepping failed\b[^\r\n]*",
    re.IGNORECASE | re.MULTILINE,
)

#: Where one analysis ends and the next one's narration begins: the banner a
#: run prints (once per deck-card run, again for each control-script analysis)
#: and the line ngspice prints once an operating point was found. Stepping
#: narration before the last of these belongs to an earlier analysis and must
#: not explain a later startup failure.
_ANALYSIS_END_RE = re.compile(
    r"^[ \t]*Doing analysis at TEMP ="
    r"|^[ \t]*Note:\s*Transient op finished successfully",
    re.IGNORECASE | re.MULTILINE,
)


def startup_failure(log_text: str, abort_start: int) -> tuple[str, str] | None:
    """``(stepping_line, failure_line)`` when the ``Timestep too small`` match
    at ``abort_start`` is ngspice's terminal ``Transient op failed`` line and
    the same analysis logged ``source stepping failed`` before it (issue
    #9182), else ``None``.

    The two lines together are the evidence that the transient never
    started. A ``Timestep too small`` at a positive time has no such line,
    and an earlier analysis's stepping narration is scoped out by the last
    :data:`_ANALYSIS_END_RE` boundary, so neither is read as a startup
    failure.
    """
    failure = next(
        (
            candidate
            for candidate in _TRANSIENT_OP_FAILED_RE.finditer(log_text)
            if candidate.start() <= abort_start < candidate.end()
        ),
        None,
    )
    if failure is None:
        return None
    analysis_start = 0
    for boundary in _ANALYSIS_END_RE.finditer(log_text, 0, failure.start()):
        analysis_start = boundary.start()
    stepping = None
    for attempt in _SOURCE_STEPPING_FAILED_RE.finditer(
        log_text, analysis_start, failure.start()
    ):
        stepping = attempt
    if stepping is None:
        return None
    return (
        line_containing(log_text, stepping.start()),
        line_containing(log_text, failure.start()),
    )


def abort_message(
    log_text: str,
    match: re.Match[str] | None,
    raw_line: str,
    *,
    where: str,
    culprit: str,
    hint: str,
) -> str:
    """The ``timestep_too_small`` ``message`` (issue #2918) for ``match``, the
    first ``Timestep too small`` line of ``log_text``.

    ``where``/``culprit`` repeat that match's structured ``time_s``/``node``
    evidence and ``hint`` is the optional ``trnoise`` note. When the matched
    line is the terminal startup failure of an analysis whose source stepping
    failed (issue #9182), the message instead says the transient aborted at
    startup and points at the engine build to compare, without the ``trnoise``
    note: that describes an abort at a positive time. The diagnostic's code,
    severity and structured fields are the same either way.
    """
    startup = None if match is None else startup_failure(log_text, match.start())
    if startup is None:
        return (
            f"ngspice aborted the transient: timestep too small{where}{culprit}; "
            "no results exist past the abort, so measurements beyond it produce "
            f"no value (engine log: {raw_line.strip()}).{hint}"
        )
    stepping_line, failure_line = startup
    return (
        "ngspice aborted the transient at startup: timestep too small"
        f"{where}{culprit}; source stepping failed and the transient's "
        "initial operating point was not found, so the analysis produced no "
        "result past t = 0 (engine log: "
        f"{stepping_line}; {failure_line}). The log establishes the failure "
        "phase, not the fault: before changing the circuit, compare the "
        "engine build reported in `environment.engine_build` (version banner "
        "and binary hash) with a run of the same deck known to start."
    )
