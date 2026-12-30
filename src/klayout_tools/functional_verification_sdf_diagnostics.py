"""The post-run SDF transcript scan of ``klt functional-verification``:
:func:`_scan_sdf_diagnostics`, the one function both ``options.sdf`` report
paths (the cocotb regression and the Verilog-bench gate) run through
:func:`functional_verification_sdf_pipeline.verify_sdf_diagnostics` before
accepting a verdict.

Split out of ``functional_verification_sdf`` (issue #10067, following that
module's own #1909 split of ``functional_verification`` and the
``functional_verification_sdf_pipeline`` #8280 split): a leaf that reads only
the diagnostic settings ``functional_verification_base`` defines beside the
verification exception, never any SDF-text or netlist helper. The
``<file>:<line>:`` attribution of a ``Could not find intermodpath!`` refusal
(:func:`functional_verification_sdf_steps._sdf_intermodpath_hint`) reads the
diagnostics this scan returns and keys on that ``SDF ERROR`` line alone, so
the ``VPI error:`` record beside it changes no attribution.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from .functional_verification_base import (
    SDF_BENIGN_DIAGNOSTIC_CLASSES,
    SDF_DIAGNOSTIC_LINE_RE,
    SDF_DIAGNOSTIC_MARKERS,
    SDF_OMITTED_ANNOTATION_MARKER,
    SDF_SPLICED_LOG_HEADER_RE,
    FunctionalVerificationError,
)

#: The other line without an ``SDF`` prefix that means an annotation did not
#: apply (issue #10067). When ``$sdf_annotate`` resolves both ends of an
#: ``INTERCONNECT`` entry but cannot insert the interconnect modpath between
#: them, Icarus writes this line to **stderr** and carries on: that entry's
#: net delay is never applied and `vvp` still exits ``0``. Its usual companion
#: on **stdout** is ``SDF ERROR: <file>:<line>: Could not find
#: intermodpath!``, which :data:`SDF_DIAGNOSTIC_MARKERS` already catches, but
#: the two travel on different streams (measured live on Icarus 13.0) and the
#: issue's transcript carried this one alone: one rejected entry in a
#: ~310k-entry ``INTERCONNECT`` annotation, reported ``annotated: true`` with
#: no ``dropped`` class. The scan treats this line as an actionable
#: diagnostic by itself. It is matched as a whole stripped line, or at the end
#: of one when Icarus's ``port1`` detail line comes later
#: (:func:`_is_vpi_intermodpath_head`): a test's own output that quotes the
#: string is not the simulator's line and stays ordinary output.
SDF_VPI_INTERMODPATH_REJECTED_LINE = "VPI error: Could not insert intermodpath!"

#: The lines Icarus writes directly after
#: :data:`SDF_VPI_INTERMODPATH_REJECTED_LINE`, one per endpoint and
#: tab-indented (``port1 = Y, port1_has_index = 0, port1_bit_index = 0``;
#: a bit-selected port reads ``port1 = a, port1_has_index = 1,
#: port1_bit_index = 0``), naming the two pins whose net delay was not
#: applied. They carry no marker of their own, so the scan attaches them to
#: the rejection by position and by this shape; a missing or spliced one
#: leaves the head line as the diagnostic on its own.
SDF_VPI_INTERMODPATH_PORT_DETAIL_RE = re.compile(
    r"^port([12]) = \S+, port\1_has_index = \d+, port\1_bit_index = \d+$"
)


#: The first of those detail lines at the end of whatever line it is on. Icarus
#: writes it, tab included, in one call, so another writer can only get in front.
SDF_VPI_INTERMODPATH_PORT1_TAIL_RE = re.compile(
    r"\tport1 = \S+, port1_has_index = \d+, port1_bit_index = \d+$"
)


def _is_vpi_intermodpath_head(lines: list[str], index: int) -> bool:
    """Whether ``lines[index]`` heads one of Icarus's rejection records.

    Icarus writes the head and its newline in one call, so a real head always
    ends its line. It normally has the line to itself. Another writer (``$write``,
    ``print(end="")``, a helper process) can put text in front of it, and then
    the ``port1`` line Icarus writes next is what says the head is not a
    quotation. A concurrent writer can put any amount of output between the two,
    its own newline included (issue #11810), so that line is looked for at the
    end of every later line, up to the next head.
    """
    stripped = lines[index].strip()
    if not stripped.endswith(SDF_VPI_INTERMODPATH_REJECTED_LINE):
        return False
    if stripped == SDF_VPI_INTERMODPATH_REJECTED_LINE:
        return True
    for later in range(index + 1, len(lines)):
        following = lines[later].rstrip()
        if following.endswith(SDF_VPI_INTERMODPATH_REJECTED_LINE):
            break
        if SDF_VPI_INTERMODPATH_PORT1_TAIL_RE.search(following):
            return True
    return False


def _own_diagnostic_head_re(own_paths: Sequence[str]) -> re.Pattern[str]:
    """The head (``SDF WARNING|ERROR: <file>:<line>:``) of a diagnostic that
    names one of this run's own files, ``own_paths``: what ``$sdf_annotate`` was
    given, and the generated module that calls it (its argument warnings).

    Such a head is read wherever it sits in a line (issue #11810). Every writer
    of the transcript can leave a line open in front of it: ``$write``,
    ``print(end="")``, a helper process the bench started, whose ``print``
    writes its text and newline separately. Icarus writes the head in one call,
    so nothing lands inside it. Only the exact paths count: SDF-like text a bench
    quotes mid-line names another file, if perhaps one of the same name, and
    stays ordinary output. With no ``own_paths`` nothing matches.
    """
    files = "|".join(re.escape(path) for path in own_paths) or "(?!)"
    return re.compile(rf"SDF (?:WARNING|ERROR): (?:{files}):\d+:")


def _diagnostic_on(line: str, own_head: re.Pattern[str]) -> str | None:
    """The diagnostic the marker-bearing stripped ``line`` carries, or ``None``
    when it carries no trustworthy one.
    """
    own = list(own_head.finditer(line))
    if own:
        return line[own[-1].start() :]
    if not SDF_DIAGNOSTIC_LINE_RE.match(line):
        # Marker present, Icarus's own shape absent: a stdout splice, not a
        # diagnostic (issue #1136). Untrustworthy in both directions, so it
        # is counted in neither.
        return None
    if SDF_SPLICED_LOG_HEADER_RE.search(line):
        # Well-formed head, but a cocotb log header is embedded in it: the
        # same splice landing after the locator (issue #2996).
        return None
    return line


def _vpi_intermodpath_record(lines: list[str], head: int) -> str:
    """The actionable diagnostic for the ``VPI error: Could not insert
    intermodpath!`` line at ``lines[head]``: that line, then in parentheses
    the endpoint detail lines Icarus writes directly after it
    (:data:`SDF_VPI_INTERMODPATH_PORT_DETAIL_RE`), ``; ``-separated -- or the
    head line alone when none follows.

    The detail lines carry no marker, so the scan skips them on their own
    once it has looked ahead here: they are part of this one diagnostic, not
    independent lines. Look ahead at most two lines and stop at the first
    line that does not match the endpoint format. A flush splice that cuts
    the first detail line (issues #1136, #2996) leaves the rejection intact.
    """
    details: list[str] = []
    for line in lines[head + 1 : head + 3]:
        stripped = line.strip()
        if SDF_VPI_INTERMODPATH_PORT_DETAIL_RE.match(stripped) is None:
            break
        details.append(stripped)
    if not details:
        return SDF_VPI_INTERMODPATH_REJECTED_LINE
    return f"{SDF_VPI_INTERMODPATH_REJECTED_LINE} ({'; '.join(details)})"


def _sdf_located_first(diagnostics: list[str]) -> list[str]:
    """``diagnostics`` with the ``SDF WARNING:``/``SDF ERROR:`` lines first
    and the ``VPI error:`` records after them, each group kept in transcript
    order.

    A refusal message quotes only the first few diagnostics. In a merged
    transcript each ``VPI error:`` record precedes its companion ``SDF
    ERROR`` line, and names bare port names, which in a large netlist
    thousands of pins share; the ``<file>:<line>:`` locator on the
    conventional line is what finds the entry in the SDF, so the sample stays
    made of those (issue #10067). The count a message reports is of
    ``diagnostics`` itself, which this does not change.
    """
    return sorted(
        diagnostics,
        key=lambda diagnostic: diagnostic.startswith(
            SDF_VPI_INTERMODPATH_REJECTED_LINE
        ),
    )


def _scan_sdf_diagnostics(
    *log_paths: str, own_paths: Sequence[str] = ()
) -> tuple[list[str], dict[str, int]]:
    """Every *actionable* SDF diagnostic Icarus emitted across ``log_paths``,
    plus a per-class count of the *benign* diagnostics filtered out alongside
    them.

    Non-empty ``actionable`` means the annotation did not fully apply --
    regardless of the run's own pass/fail verdict, which is exactly the trap:
    `vvp` exits ``0`` in every SDF failure mode (spike §3.3).

    The second element counts diagnostics that matched
    :data:`SDF_BENIGN_DIAGNOSTIC_CLASSES` and were therefore excluded from
    ``actionable``, under the class each maps to: a real ``write_sdf`` emits
    ``TIMINGCHECK`` sections Icarus does not implement, and under ``-sdf-warn``
    it prints ``COND not supported.`` for each ``iopath_cond_unsupported``
    entry (issue #9917); rejecting the former would reject every real
    post-route SDF. Counting them rather than silently discarding them (as
    this function did before issue #1102) lets a caller tell a scan that
    observed dropped TIMINGCHECKs from one that did not, though both report
    ``annotated: true``; the counts establish no coverage themselves.

    One rejection is not ``SDF``-prefixed and never reaches the marker
    classification below: ``VPI error: Could not insert intermodpath!``
    (:data:`SDF_VPI_INTERMODPATH_REJECTED_LINE`), which ``$sdf_annotate``
    writes to stderr for an ``INTERCONNECT`` entry whose interconnect modpath
    it could not insert (issue #10067). Its usual companion on stdout,
    ``SDF ERROR: <file>:<line>: Could not find intermodpath!``, is caught by
    that marker scan, but the two lines travel on different streams, so a
    transcript can carry the ``VPI error:`` record without it. The head line
    is therefore actionable by itself -- recognised by
    :func:`_is_vpi_intermodpath_head`, so a test's own output that quotes the
    string stays ordinary output -- and is reported once with the
    ``port1``/``port2`` detail lines Icarus writes after it
    (:func:`_vpi_intermodpath_record`).

    A diagnostic naming a file in ``own_paths`` (what ``$sdf_annotate`` was
    given, and the generated annotation module) is read from its head, the last
    one on the line, whatever precedes it (:func:`_own_diagnostic_head_re`), and
    then classified as below.

    Any other marker-bearing line is classified at all only once it matches
    :data:`SDF_DIAGNOSTIC_LINE_RE` -- the ``SDF WARNING:``/``SDF ERROR:``
    ``<file>:<line>:`` shape Icarus gives every diagnostic it writes. One
    that carries the marker but not the shape is a *corrupted* line, not a
    diagnostic (issue #1136), and is dropped from *both* buckets rather than
    counted in either: nothing after the marker survived, so it is no more
    evidence of a real problem than of a benign one. The same applies to a
    line that matches the shape but also contains an embedded cocotb log-line
    header (:data:`SDF_SPLICED_LOG_HEADER_RE`, issue #2996): the cut landed
    after the locator -- inside the message, or inside the path with the
    other line's own locator -- so the message is cut (``TIM`` rather than
    ``TIMINGCHECK``) and equally untrustworthy. Its orphaned tail
    (``INGCHECK not supported.``) carries no marker and is already ignored.

    Those two rules are a guard; they are not what keeps the gate sound.
    Ignoring a split line is harmless only where a failure arrives in volume
    (spike §3.3's 50-flop netlist annotated 0 flops and logged 50 ``SDF
    ERROR`` lines). A single rejected entry has no sibling. So Icarus runs
    write the transcript unbuffered (issue #11810,
    :func:`functional_verification_base._unbuffered_test_kwargs`), which
    keeps each diagnostic in one piece -- before that, block-buffered stdout
    was flushed mid-line -- and the own-file rule reads it behind whatever
    another writer left open. ``klt`` adds no output of its own to separate
    them: that would split a bench's ``pass_marker``/``fail_marker`` text.

    The reported ``timingcheck`` count does not rest on this scan (issue
    #10257): it is read from the SDF text the simulator was given
    (``functional_verification_sdf_timingcheck._reconcile_sdf_dropped``), and
    this scan's count is only a floor on it.

    Every supplied transcript must be successfully read. Missing, unreadable,
    or incompletely read logs raise ``FunctionalVerificationError``: this scan
    gates affirmative annotation credit, so unavailable observation cannot be
    treated as an observed clean result (issue #2130). An empty, successfully
    read log contains no observed diagnostic; it is not proof of complete
    annotation coverage.
    """
    own_head = _own_diagnostic_head_re(own_paths)
    actionable: list[str] = []
    dropped: dict[str, int] = {}
    for log_path in log_paths:
        try:
            with open(log_path, encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()
        except OSError as exc:
            raise FunctionalVerificationError(
                f"could not read required SDF annotation transcript '{log_path}': "
                f"{exc} -- annotation diagnostics are unavailable; this run "
                "cannot qualify as SDF-annotated evidence"
            ) from exc
        for index, line in enumerate(lines):
            stripped = line.strip()
            if _is_vpi_intermodpath_head(lines, index):
                actionable.append(_vpi_intermodpath_record(lines, index))
                continue
            if SDF_OMITTED_ANNOTATION_MARKER in stripped:
                actionable.append(stripped)
                continue
            if not any(marker in stripped for marker in SDF_DIAGNOSTIC_MARKERS):
                continue
            diagnostic = _diagnostic_on(stripped, own_head)
            if diagnostic is None:
                continue
            benign_class = next(
                (
                    klass
                    for marker, klass in SDF_BENIGN_DIAGNOSTIC_CLASSES.items()
                    if marker in diagnostic
                ),
                None,
            )
            if benign_class is not None:
                dropped[benign_class] = dropped.get(benign_class, 0) + 1
                continue
            actionable.append(diagnostic)
    return actionable, dropped
