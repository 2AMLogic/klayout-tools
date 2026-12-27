"""The `klt drc --waivers` disclosure of a `klt signoff` citation (#9549).

Moved out of :mod:`.signoff_coverage_disclosure` when the redacted coverage
form (issue #11001) needed room under that module's size ceiling. It is the
sibling of the coverage disclosure, quoted beside it on the same citation
and into the same ``checks[].detail``: a `drc` report is the one evidence
kind where ``"clean"`` has a second meaning, because `klt drc --waivers`
moves every waived marker out of the verdict (#3483). What the ``clean``
rests on is reported here, and never graded on.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._jsonnum import is_int
from .signoff_coverage_redaction import REDACTED
from .signoff_coverage_redaction import format_waived as format_redacted

#: How many rule ids the text rendering names before summarising the rest as
#: ``+N more``, the cap :func:`format_coverage` applies to coverage entries.
#: The JSON output always carries every rule.
WAIVER_PREVIEW = 4


def _waiver_pin(envelope: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The ``provenance.waivers`` block of a report that records one -- ``{}``
    when the block is present but not an object -- or ``None`` when the
    report records no waiver file at all.

    The three outcomes are kept apart on purpose: ``None`` says "no waiver
    file was recorded", ``{}`` says "one was, but its pin is unreadable"
    (the hash then discloses as ``None``, never as a fabricated value), and
    a real block carries the hash.
    """
    provenance = envelope.get("provenance")
    if not isinstance(provenance, Mapping) or "waivers" not in provenance:
        return None
    waivers = provenance["waivers"]
    return waivers if isinstance(waivers, Mapping) else {}


def drc_waiver_disclosure(kind: str, envelope: Mapping[str, Any]) -> dict[str, Any]:
    """``{"waived": {...}}`` for a waiver-run ``drc`` envelope (issue #9549)
    -- ``{}``, a no-op update, for every other envelope.

    A ``drc`` report is the one evidence kind where ``"clean"`` has a second
    meaning. `klt drc --waivers` moves every waived marker out of
    ``violations`` -- and out of the verdict with it (#3483) -- so a report
    that is ``clean`` *after* 158 waived markers grades item 3 ``met``
    exactly like an unwaived one. That is the documented rule
    (``docs/cli/signoff.md``, "DRC waivers are reported, not graded"); what
    this adds is the statement of what the ``clean`` rests on, quoted off
    the envelope:

    - ``waived_count`` -- how many markers the waiver file removed;
    - ``waived_rule_counts`` -- under which rule ids, verbatim;
    - ``waivers_content_hash`` -- ``provenance.waivers.content_hash``, the
      pin identifying the reviewed waiver file.

    ``{}`` in exactly two cases: ``kind != "drc"`` (no other kind has a
    waiver run), and an envelope that is not a waiver run -- neither a
    ``waived_count`` key nor a ``provenance.waivers`` block, i.e. every
    default run and every report committed before #3483 -- so old evidence
    renders exactly as it did. A waiver run that waived nothing is *not*
    that case: it discloses ``waived_count: 0``, because "a reviewed file
    was applied and matched nothing" cannot be read off an absent key.

    A present but malformed field is normalised, never raised on (the
    :func:`drc_coverage_disclosure` discipline): a non-integer
    ``waived_count`` reads ``0``, a non-object ``waived_rule_counts`` ``{}``
    and a missing or non-string hash ``None`` -- a hand-edited report must
    degrade to a readable disclosure, not fail the whole report. The
    envelope's own ``waived[]`` remains the record of what was waived.

    A *fragment* rather than the bare block, unlike
    :func:`drc_coverage_disclosure`: both call sites in :mod:`.signoff` sit
    at their complexity-ratchet ceilings, so each hook is one branch-free
    ``update`` -- the ``crosscheck_disclosure`` convention.
    """
    if kind != "drc":
        return {}
    pin = _waiver_pin(envelope)
    if pin is None and "waived_count" not in envelope:
        return {}
    count = envelope.get("waived_count")
    counts = envelope.get("waived_rule_counts")
    content_hash = pin.get("content_hash") if pin else None
    return {
        "waived": {
            "waived_count": count if is_int(count) else 0,
            "waived_rule_counts": dict(counts) if isinstance(counts, Mapping) else {},
            "waivers_content_hash": (
                content_hash if isinstance(content_hash, str) else None
            ),
        }
    }


def format_waived(waived: Mapping[str, Any]) -> str:
    """One line summarising a `drc` citation's ``waived`` block (issue #9549):
    how many markers the waiver file removed, under how many rule ids (the
    first few by name, then ``+N more``, like :func:`format_coverage`), and
    the content hash pinning the reviewed file.

    The count is always shown, including a ``0`` -- "a reviewed waiver file
    was applied and matched nothing" is a statement about the run, and must
    not read like a citation that never carries the block (that one prints
    no waived line at all; see :func:`drc_citation_lines`). A report that
    recorded no usable hash says ``unrecorded`` where the pin belongs rather
    than leaving the line without one. A redacting manifest's block (issue
    #11001) renders through
    :func:`~.signoff_coverage_redaction.format_waived`.
    """
    if REDACTED in waived:
        return format_redacted(waived)
    counts = waived.get("waived_rule_counts") or {}
    shown = ", ".join(
        f"{rule}={count}" for rule, count in list(counts.items())[:WAIVER_PREVIEW]
    )
    if len(counts) > WAIVER_PREVIEW:
        shown += f", +{len(counts) - WAIVER_PREVIEW} more"
    suffix = f" ({shown})" if counts else ""
    pinned = waived.get("waivers_content_hash")
    pin = pinned if isinstance(pinned, str) else "unrecorded"
    return (
        f"waived_count={waived.get('waived_count')}, "
        f"waived_rule_counts={len(counts)}{suffix}, "
        f"waivers_content_hash={pin}"
    )
