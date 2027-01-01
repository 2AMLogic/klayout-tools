"""`klt signoff --manifest`'s ``malformed_coverage`` gate and its disclosure
(issue #5643).

A cited envelope's versioned ``coverage`` block can be present yet
structurally invalid -- hand-edited, mis-trimmed, written by a producer
against a different schema. Envelope aggregation mode already reports that
(``checks[].detail.coverage_state``/``coverage_error``), and the
single-envelope grading route already refuses it
(:func:`~klayout_tools.signoff._kind_gated_refusal`); what issue #5643
closed is the other half. T1 item 11's compound citation
(:func:`~klayout_tools.signoff_power_delivery._grade_power_delivery`)
resolves several parts and applied **no** coverage gate to any of them, so
a malformed block on any part was silently omitted from the citation while
the item rendered ``met`` on the producer's own status token -- a row whose
honesty rests on its coverage disclosure carrying no coverage statement at
all, indistinguishable from an envelope that never had a ``coverage``
block.

Both halves of the fix live here together so the two grading routes cannot
drift apart about the gate or about what a refusal says:

- :func:`malformed_coverage_refusal` -- the hard gate, read through
  :func:`~klayout_tools.coverage.coverage_refusal_reason` and narrowed to
  the malformed row alone. Deliberately *not*
  :func:`~klayout_tools.signoff._coverage_refusal`: that function's `klt
  erc` widening (issue #2179) drops a refusal whenever a valid
  ``erc_coverage`` connectivity scope stands beside the antenna one, which
  is right for the vacuous-verdict question it answers ("does this artifact
  say anything at all") and wrong for this one -- a block that *claims*
  coverage it cannot validate does not become valid because a different
  scope ran. Item 11's per-part gate must fire identically whether or not
  the ``erc`` part carries an ``erc_coverage`` scope. The zero and unknown
  rows are out of scope here (issue #5643): a part whose block is coherent
  but empty keeps grading exactly as before this module existed.
- :func:`malformed_coverage_item_detail` -- the disclosure a refusal row
  owes its reader, in the shape issue #5479 established for
  ``nothing_checked``: ``cited_evidence`` (the same block a ``"met"``
  citation would have carried, naming *which* artifact was read) plus
  ``coverage_error``, the validator's own message for what was invalid,
  read through :func:`~klayout_tools.coverage.coverage_validation_error`
  rather than re-derived. The existing single-envelope route rendered this
  reason with no ``detail`` at all, so a refusal that named neither the
  artifact nor the defect is replaced by one that names both.

Issue #12500 extends item 11's gate to the ERC part's **second** block. A
`klt erc` envelope carries two versioned blocks: ``coverage`` describes the
antenna checks and ``erc_coverage`` the connectivity checks, which are the
ones item 11 grades. The gate read only the first, so an ``erc_coverage``
block the common validator rejects -- a ``skipped`` list trimmed by hand,
``null`` -- left the item ``met``. :func:`erc_connectivity_coverage_error`
validates it and :func:`power_delivery_part_refusal` refuses on it, after the
``coverage`` blocks so those refusals stay as they were.
:func:`erc_work_records` is how the verdicts graded *before* this gate read
that block without raising on a list that is not one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast

from .coverage import (
    RESULT_MALFORMED,
    ROLLUP_TABLE,
    coverage_refusal_reason,
    coverage_validation_error,
)

#: The stable reason code for a structurally invalid versioned ``coverage``
#: block, derived from the rollup table rather than spelled out -- the same
#: derive-don't-duplicate rule ``signoff_nothing_checked``'s
#: ``ZERO_COVERAGE_STATUS`` follows -- so this gate and the coverage
#: contract cannot drift apart about the token.
MALFORMED_COVERAGE_REASON: str = cast(str, ROLLUP_TABLE[RESULT_MALFORMED].reason)

#: The `klt erc` envelope key of its connectivity scope (issue #2179), the
#: second versioned block an ERC report carries beside ``coverage``.
ERC_CONNECTIVITY_BLOCK = "erc_coverage"


def malformed_coverage_refusal(envelope: Mapping[str, Any]) -> str | None:
    """:data:`MALFORMED_COVERAGE_REASON` when ``envelope``'s versioned
    ``coverage`` block is present and structurally invalid -- ``None``
    otherwise.

    The malformed row of :func:`~klayout_tools.coverage.coverage_refusal_reason`
    and nothing else: every other row (zero, unknown, absent, legacy) keeps
    whatever verdict its caller rendered before this module existed, per
    issue #5643's scope.
    """
    reason = coverage_refusal_reason(cast(dict[str, Any], envelope))
    return reason if reason == MALFORMED_COVERAGE_REASON else None


def malformed_coverage_item_detail(
    envelope: Mapping[str, Any], cited_evidence: Mapping[str, Any]
) -> dict[str, Any]:
    """The ``detail`` for a ``malformed_coverage`` **tier item** (issue #5643).

    Two keys, both additive and neither graded on, matching
    :func:`~.signoff_nothing_checked.nothing_checked_item_detail`'s shape:

    - ``cited_evidence`` -- verbatim, the same block a ``"met"`` item's
      ``citation`` would carry (built by
      :func:`~klayout_tools.signoff._citation`), so the reader learns
      *which* artifact's coverage claim failed to validate;
    - ``coverage_error`` -- the validator's own message (what was invalid,
      not just that something was), the same string envelope aggregation
      reports at ``checks[].detail.coverage_error`` so the two modes agree.

    ``citation`` itself stays ``None``: it is documented as present only on
    a ``"met"`` item, and that contract is unchanged.
    """
    return {
        "cited_evidence": dict(cited_evidence),
        "coverage_error": coverage_validation_error(envelope.get("coverage")),
    }


def erc_work_records(envelope: Mapping[str, Any], field: str) -> list[dict[str, Any]]:
    """The object records of a cited `klt erc` envelope's
    ``erc_coverage[field]`` (``skipped``, ``inapplicable``) -- ``[]`` when the
    block is absent or not an object, or the list is not a list (issue #12500).

    Item 11's specific ERC verdicts (a declined tie, an undecidable substrate,
    a disclosed non-declaration) are decided before
    :func:`power_delivery_part_refusal` runs, so they read a block nothing has
    validated yet. Reading it through here means a damaged list supplies no
    record instead of raising, and the item still reaches the gate that names
    the damage. Entries that are not objects are dropped for the same reason;
    the fields of a record are the caller's to check.
    """
    block = envelope.get(ERC_CONNECTIVITY_BLOCK)
    records = block.get(field) if isinstance(block, dict) else None
    if not isinstance(records, list):
        return []
    return [record for record in records if isinstance(record, dict)]


def erc_connectivity_coverage_error(envelope: Mapping[str, Any]) -> str | None:
    """Why a cited `klt erc` envelope's ``erc_coverage`` block does not
    validate, as ``"erc_coverage: <validator message>"`` -- ``None`` when the
    block validates or the envelope has no such key (issue #12500).

    The message is :func:`~klayout_tools.coverage.coverage_validation_error`'s
    own, the validator ``coverage`` is held to, so both blocks of one report
    answer to the same rules. The ``erc_coverage:`` prefix is what tells a
    reader of ``detail.coverage_error`` that the connectivity block was the
    one refused: a bare message is always about ``coverage``.

    Decided on the key, not on the value: a report written before #2179 has
    no ``erc_coverage`` and grades as it always did, while ``erc_coverage:
    null`` states a block that cannot be read and is refused.
    """
    if ERC_CONNECTIVITY_BLOCK not in envelope:
        return None
    error = coverage_validation_error(envelope[ERC_CONNECTIVITY_BLOCK])
    return None if error is None else f"{ERC_CONNECTIVITY_BLOCK}: {error}"


def power_delivery_part_refusal(
    by_kind: Mapping[str, dict[str, Any]],
    citation_of: Callable[[dict[str, Any]], dict[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    """Return the first malformed part's reason and evidence in canonical order.

    Each citation group is graded independently. The caller supplies its normal
    citation builder and retains the group's own parts list on a refusal.

    Every part's ``coverage`` block is checked first. Only then is the ERC
    part's ``erc_coverage`` block checked (issue #12500), so a malformed
    ``coverage`` block on any part keeps the refusal and diagnostic it had
    before the connectivity block was read at all.
    """
    from .signoff_power_delivery import _POWER_DELIVERY_PART_ORDER

    for kind in _POWER_DELIVERY_PART_ORDER:
        part = by_kind.get(kind)
        if part is None:
            continue
        envelope = part["envelope"]
        refusal = malformed_coverage_refusal(envelope)
        if refusal is not None:
            return refusal, malformed_coverage_item_detail(envelope, citation_of(part))

    erc = by_kind.get("erc")
    if erc is None:
        return None
    error = erc_connectivity_coverage_error(erc["envelope"])
    if error is None:
        return None
    return MALFORMED_COVERAGE_REASON, {
        "cited_evidence": dict(citation_of(erc)),
        "coverage_error": error,
    }
