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
#: diagnostic by itself. It is matched as a whole stripped line: a test's own
#: output that quotes the string inside a longer line is not the simulator's
#: line and stays ordinary output.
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
    transcript the ``VPI error:`` records come first -- ``vvp``'s stderr is
    unbuffered where its stdout is not -- and name bare port names, which in
    a large netlist thousands of pins share; the ``<file>:<line>:`` locator
    on the conventional line is what finds the entry in the SDF, so the
    sample stays made of those (issue #10067). The count a message reports
    is of ``diagnostics`` itself, which this does not change.
    """
    return sorted(
        diagnostics,
        key=lambda diagnostic: diagnostic.startswith(
            SDF_VPI_INTERMODPATH_REJECTED_LINE
        ),
    )


def _scan_sdf_diagnostics(*log_paths: str) -> tuple[list[str], dict[str, int]]:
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
    is therefore actionable by itself -- matched as a whole stripped line, so
    a test's own output that quotes the string stays ordinary output -- and
    is reported once with the ``port1``/``port2`` detail lines Icarus writes
    after it (:func:`_vpi_intermodpath_record`).

    A marker-bearing line is classified at all only once it matches
    :data:`SDF_DIAGNOSTIC_LINE_RE` -- the ``SDF WARNING:``/``SDF ERROR:``
    ``<file>:<line>:`` shape Icarus gives every diagnostic it writes. One
    that carries the marker but not the shape is a *corrupted* line, not a
    diagnostic (issue #1136): Icarus's own C-level ``printf`` output and
    cocotb's Python logging share one stdout fd, and under a non-tty capture
    both are commonly fully- rather than line-buffered, so a flush from one
    can land mid-line inside a not-yet-flushed line from the other. The
    observed splice ate the tail of a benign ``TIMINGCHECK`` warning -- and
    with it the very substring the benign exemption keys on -- turning a
    fully-applied annotation into a reported failure.

    Such a line is dropped from *both* buckets rather than counted in
    either: nothing after the marker survived the splice, so it is no more
    evidence of a real problem than of a benign one. That cannot mask a real
    failure in practice, because Icarus emits one diagnostic **per failing
    SDF entry** -- the failure modes this gate exists to catch arrive in the
    dozens-to-hundreds (spike §3.3's 50-flop netlist annotated 0 flops and
    logged 50 ``SDF ERROR`` lines), while a splice corrupts only the single
    line an interleaved flush lands in, leaving every sibling intact and the
    gate firing on those.

    Dropping the line from ``dropped`` too did cost the reported
    ``timingcheck`` count one per splice, so a run could report 299 of 300
    sections depending on the length of its directory (issue #10257). That
    count is now read from the SDF text the simulator was given
    (``functional_verification_sdf_timingcheck._reconcile_sdf_dropped``) and
    this scan's is only a floor on it; the classification here is unchanged,
    and a spliced line still counts in neither bucket.

    The same applies to a line that matches the shape but also contains an
    embedded cocotb log-line header (:data:`SDF_SPLICED_LOG_HEADER_RE`,
    issue #2996): the splice landed after the locator -- inside the message,
    or inside the path with the spliced-in line's own locator -- so the
    message is cut (``TIM`` rather than ``TIMINGCHECK``) and equally
    untrustworthy. Its orphaned tail (``INGCHECK not supported.``) carries no
    marker and is already ignored.

    Every supplied transcript must be successfully read. Missing, unreadable,
    or incompletely read logs raise ``FunctionalVerificationError``: this scan
    gates affirmative annotation credit, so unavailable observation cannot be
    treated as an observed clean result (issue #2130). An empty, successfully
    read log contains no observed diagnostic; it is not proof of complete
    annotation coverage.
    """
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
            if stripped == SDF_VPI_INTERMODPATH_REJECTED_LINE:
                actionable.append(_vpi_intermodpath_record(lines, index))
                continue
            if SDF_OMITTED_ANNOTATION_MARKER in stripped:
                actionable.append(stripped)
                continue
            if not any(marker in stripped for marker in SDF_DIAGNOSTIC_MARKERS):
                continue
            if not SDF_DIAGNOSTIC_LINE_RE.match(stripped):
                # Marker present, Icarus's own shape absent: a stdout splice,
                # not a diagnostic (issue #1136). Untrustworthy in both
                # directions, so it is counted in neither.
                continue
            if SDF_SPLICED_LOG_HEADER_RE.search(stripped):
                # Well-formed head, but a cocotb log header is embedded in
                # it: the same splice landing after the locator (issue
                # #2996). Dropped from both buckets, as above.
                continue
            benign_class = next(
                (
                    klass
                    for marker, klass in SDF_BENIGN_DIAGNOSTIC_CLASSES.items()
                    if marker in stripped
                ),
                None,
            )
            if benign_class is not None:
                dropped[benign_class] = dropped.get(benign_class, 0) + 1
                continue
            actionable.append(stripped)
    return actionable, dropped
