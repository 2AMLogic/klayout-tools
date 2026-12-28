"""Report manifest ``evidence`` keys that no graded row reads (issue #9617).

The gap: ``klt signoff`` grades an ``evidence`` entry only through
:func:`~.signoff_disclosed_evidence._lookup_evidence`, which tries
``"<item id>.<partition>"`` for the partition being graded and then the bare
``"<item id>"``. A key that is neither -- a typo, an item id the tiers doc
does not list, a qualifier for the *other* partition of a single-kind block,
or a hoped-for row that does not exist (``"3.top"`` for the combined stream of
a ``mixed-signal`` block) -- was dropped without a trace, so a claimant
believed a report was cited that could never move the verdict.

This module is the diagnostic, not a new graded row. One
``unmatched_evidence_key`` finding is added to the report's top-level
``findings[]`` per such key. It is **reported, never refused**: the verdict,
``tier``, every row and the exit code are exactly what they were without the
key -- the ``justified_gap_without_issue_link`` precedent
(:mod:`.signoff_justified_gap`).

"Matches a graded row" is decided by calling :func:`_lookup_evidence` itself
over the report's own ``(item id, partition)`` rows, not by re-stating its
key grammar, so the diagnostic cannot drift from the grader: a key is
unmatched exactly when grading would never read it. Item 11 (power delivery)
and the spec-row projection both read their entries through that same
function, so their keys are matched by the same rule.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .signoff_disclosed_evidence import _lookup_evidence

#: ``findings[].finding`` token for an ``evidence`` key matching no graded row.
FINDING_UNMATCHED_EVIDENCE_KEY = "unmatched_evidence_key"


def unmatched_evidence_findings(
    evidence: Mapping[str, Any],
    item_ids: Iterable[int],
    partitions: Iterable[str],
) -> list[dict[str, Any]]:
    """One ``{"finding", "key"}`` entry per ``evidence`` key no row reads.

    ``item_ids`` are the T1 item ids the report grades and ``partitions`` the
    partitions graded for each (``("analog", "digital")`` for a
    ``mixed-signal`` manifest, ``(kind,)`` otherwise) -- the same pair the
    report's own row loop iterates. Entries follow the manifest's key order,
    so a given manifest always yields the same list. ``[]`` when every key is
    read by some row (the report then carries no ``findings`` change at all).

    The key is reported as given. A non-string key (impossible from the CLI's
    strict JSON reader, possible from a library caller's dict) can never equal
    the string keys ``_lookup_evidence`` builds, so it is reported too, as its
    ``str()``.
    """
    rows = [(item_id, partition) for item_id in item_ids for partition in partitions]
    findings: list[dict[str, Any]] = []
    for key in evidence:
        probe = {key: True}
        if any(_lookup_evidence(probe, item_id, part) for item_id, part in rows):
            continue
        findings.append({"finding": FINDING_UNMATCHED_EVIDENCE_KEY, "key": str(key)})
    return findings
