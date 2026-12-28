"""Where T1 item 3's DRC coverage disclosure lives: what a cited `klt drc`
report states about its deck's coverage, how that is quoted onto a citation,
and how an opted-in claim that disagrees with it is refused.

Moved out of :mod:`.signoff` to keep that module under its size ratchet,
beside the waiver disclosure that completes the picture (#9549). The
manifest keys that turn the disclosure into a requirement, and the fields
each of them compares, are the leaf vocabulary of
:mod:`.signoff_coverage_ratchet` (issues #5789 and #10182) -- its docstring
has the keys, the declaration shape and the set-equality rule.

``drc_coverage_disclosure`` (issue #2002)
    The ``coverage`` fields ``docs/design-evidence-tiers.md`` item 3
    requires a DRC claim to disclose, quoted verbatim off the cited
    envelope. Reported on the citation, in ``checks[].detail`` and in the
    fleet roll-up -- and, under a ratchet, also *graded*.

``item3_coverage_verdict`` (issue #5789)
    The one gate :func:`.signoff._build_tier_item`'s per-citation path
    calls: the ratchet's ``coverage_undisclosed`` or ``invalid_evidence``
    refusal of a would-be-``met`` item 3.

``drc_waiver_disclosure`` (issue #9549)
    The sibling disclosure for the one evidence kind where ``"clean"`` has
    a second meaning: a `klt drc --waivers` run moved its waived markers out
    of the verdict (#3483). It lives in :mod:`.signoff_drc_waiver`, beside
    the text rendering of both disclosures (:func:`drc_citation_lines`).

``redact_coverage_names`` (issue #11001)
    The manifest key that replaces every name above with a count and a
    salted digest. Its forms, its comparison and its output live in
    :mod:`.signoff_coverage_redaction`; the functions here dispatch to it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import signoff_coverage_redaction as redaction
from .signoff_coverage_ratchet import (
    APPROXIMATED_RULES,
    COVERAGE_DISCLOSURE_ITEM_ID,
    COVERAGE_FIELDS,
    COVERAGE_UNDISCLOSED,
    FULL_COVERAGE_FIELDS,
    CoverageRatchet,
    entry_key,
    malformed_coverage_fields,
)
from .signoff_drc_waiver import format_waived

#: How many entries of each list the text rendering names before
#: summarising the rest as ``+N more``. The JSON output always carries
#: every entry -- this cap only keeps a terminal line readable for a deck
#: with dozens of rule-free layers.
COVERAGE_PREVIEW = 4


def normalize_declared(
    raw: Any, fields: tuple[str, ...] = COVERAGE_FIELDS
) -> tuple[dict[str, list[str]], bool]:
    """``(declared, malformed)`` for an evidence entry's optional
    ``coverage_disclosed`` declaration, read against ``fields`` -- the keys
    the ratchet's mode accepts.

    Absent or ``null`` is ``({}, False)`` -- nothing was declared, which
    under the ratchet is itself a gradeable omission (every reported entry
    is then ``missing``), never a malformed entry. A value that is not an
    object, names a field outside ``fields``, or carries a list holding a
    non-string is malformed: this is an opt-in disclosure ratchet, so a key
    that cannot be read as written must fail closed rather than silently
    read as "off". Every field is a list of strings -- ``approximated_rules``
    included, by rule id.
    """
    if raw is None:
        return {}, False
    if not isinstance(raw, dict):
        return {}, True
    declared: dict[str, list[str]] = {}
    for field, entries in raw.items():
        if field not in fields:
            return {}, True
        if not isinstance(entries, list) or not all(
            isinstance(entry, str) for entry in entries
        ):
            return {}, True
        declared[field] = entries
    return declared, False


def _key_list(fields: tuple[str, ...]) -> str:
    """``a, b or c`` -- the prose list of the keys a mode accepts."""
    return ", ".join(fields[:-1]) + " or " + fields[-1]


def declared_problem(
    spec: dict[str, Any],
    fields: tuple[str, ...] = COVERAGE_FIELDS,
    *,
    redact: bool = False,
) -> dict[str, Any] | None:
    """The ``detail`` for item 3's ``invalid_evidence`` when the entry's
    ``coverage_disclosed`` declaration is malformed against ``fields``, or
    ``None`` when it reads as written (including when it is absent). The
    message names the keys that mode accepts. Under ``redact`` (issue
    #11001) the accepted shape is the redacted one."""
    if redact:
        return redaction.redacted_problem(spec, fields)
    if normalize_declared(spec.get("coverage_disclosed"), fields)[1]:
        return {
            "problem": (
                "'coverage_disclosed' must be an object whose keys are "
                f"{_key_list(fields)} and whose values are lists of strings"
            )
        }
    return None


def coverage_refusal(
    spec: dict[str, Any],
    citation: dict[str, Any],
    ratchet: CoverageRatchet,
    envelope: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The ``detail.coverage_undisclosed`` for a would-be-``met`` item 3
    citation under the ratchet, or ``None`` when the declaration is
    set-equal to the coverage the citation reports (the item stays ``met``
    and emits no new ``detail`` key).

    A citation carrying no ``coverage`` block at all (evidence committed
    before `klt drc` reported coverage) is refused with
    ``reason: "no_coverage_block"``: a project that opts in asserts every
    item-3 claim states its gaps, and evidence that states none cannot
    satisfy that -- the alternative lets a claimant escape the ratchet by
    downgrading evidence. Comparison is verbatim string set-equality per
    field, order-insensitive, so a non-layer ``deck_scope`` token (the
    curated sg13g2 ``"x"``, #5723) compares exactly like a chapter name.
    Under the full ratchet ``approximated_rules`` compares by rule id
    (:func:`~.signoff_coverage_ratchet.entry_key`): one rule that declares
    two approximation classes is one entry to declare, and one to name as
    ``missing``. A malformed declaration is :data:`None` here --
    ``declared_problem`` reports it as ``invalid_evidence`` instead.

    A compared field that is not a list in ``envelope``, the cited report, is
    refused whatever the declaration says (issue #10243). Under a redacting
    manifest (issue #11001) the whole comparison is
    :func:`~.signoff_coverage_redaction.redacted_refusal`'s.
    """
    if ratchet.redact:
        return redaction.redacted_refusal(spec, citation, ratchet, envelope)
    declared, malformed = normalize_declared(
        spec.get("coverage_disclosed"), ratchet.fields
    )
    if malformed:
        return None
    reported = citation.get("coverage")
    if not isinstance(reported, dict):
        return {"coverage_undisclosed": {"reason": "no_coverage_block"}}
    unreadable = malformed_coverage_fields(envelope, ratchet.fields)
    if unreadable:
        detail = {"reason": "malformed_coverage_field", "fields": unreadable}
        return {"coverage_undisclosed": detail}
    fields: dict[str, Any] = {}
    for field in ratchet.fields:
        actual = {entry_key(field, entry) for entry in reported.get(field) or []}
        claimed = set(declared.get(field) or [])
        if actual == claimed:
            continue
        fields[field] = {
            "missing": sorted(actual - claimed),
            "extra": sorted(claimed - actual),
        }
    if fields:
        return {"coverage_undisclosed": fields}
    return None


#: The ``reason`` of the malformed-key verdicts below -- ``signoff.py``'s
#: ``_REASON_INVALID_EVIDENCE`` contract token, repeated here rather than
#: imported because this module must not depend on the module it was split
#: out of.
_INVALID_EVIDENCE = "invalid_evidence"


def _widened_citation(
    citation: dict[str, Any],
    envelope: Mapping[str, Any] | None,
    ratchet: CoverageRatchet,
) -> dict[str, Any]:
    """The citation with its ``coverage`` re-quoted on the ratchet's fields
    -- the citation itself under the three-field ratchet, which quoted all
    it compares when it was built. The full ratchet's two extra fields reach
    the comparison this way, and the citation beside the claim.

    An envelope that cannot be read, or that states no ``coverage`` block,
    yields a citation with no ``coverage`` at all, so :func:`coverage_refusal`
    refuses it as ``no_coverage_block`` rather than reading the two fields
    as empty and passing a claim that states nothing.
    """
    if ratchet.fields == COVERAGE_FIELDS:
        return citation
    coverage = (
        None
        if envelope is None
        else drc_coverage_disclosure("drc", envelope, ratchet.fields)
    )
    if coverage is None:
        return {key: value for key, value in citation.items() if key != "coverage"}
    return {**citation, "coverage": coverage}


def item3_coverage_verdict(
    item_id: int,
    ratchet: CoverageRatchet,
    spec: dict[str, Any],
    graded: tuple[str, str | None, dict[str, Any] | None, dict[str, Any]],
    envelope: Mapping[str, Any] | None,
) -> tuple[str, str | None, dict[str, Any] | None, dict[str, Any]]:
    """The ``(status, reason, citation, detail)`` a per-citation grading
    should return -- ``graded`` (the ordinary verdict) unchanged, or item
    3's refusal under the ``coverage`` ratchet. The whole gate
    :mod:`.signoff`'s per-citation path needs, kept here so the wiring
    there is one call.

    ``envelope`` is the one this citation was just graded off (the member
    ``grade_spec`` collected in its ``envelope_sink``), or ``None`` when none
    was; it is read for a non-list field, and to quote the full ratchet's two.

    For any item other than :data:`COVERAGE_DISCLOSURE_ITEM_ID`, and with the
    ratchet off, ``graded`` is returned untouched (default grading is
    unchanged, whatever the entry declares). With it on, in order:

    - a malformed ``coverage_disclosed`` is ``unmet`` / ``invalid_evidence``
      with ``detail.problem`` naming the keys ``ratchet.fields`` accepts,
      whatever the envelope said -- an opt-in requirement must never fail
      open, so the check runs before the ``met`` gate, not only on a
      would-be pass;
    - a ``met`` ``drc`` citation that :func:`coverage_refusal` refuses is
      ``unmet`` / :data:`COVERAGE_UNDISCLOSED` with
      ``detail.coverage_undisclosed`` from :func:`coverage_refusal`, plus
      ``detail.cited_evidence`` -- the citation itself, verbatim, in the
      same shape a ``met`` item's would have carried (the
      ``nothing_checked`` precedent, #5479): ``citation`` is documented as
      present only on a ``met`` item, so the unmet item names what was read
      additively instead. Every other verdict (a failing envelope, a
      ``wrong_kind``, no evidence at all) passes through unchanged.

    A ``met`` citation is returned widened by :func:`_widened_citation`, so
    the citation a full-ratchet manifest commits carries the two extra
    fields whether the claim agreed or not.
    """
    status, reason, citation, detail = graded
    if not ratchet.on or item_id != COVERAGE_DISCLOSURE_ITEM_ID:
        return graded
    problem = declared_problem(spec, ratchet.fields, redact=ratchet.redact)
    if problem is not None:
        return "unmet", _INVALID_EVIDENCE, None, problem
    if status != "met" or citation is None or citation.get("kind") != "drc":
        return graded
    citation = _widened_citation(citation, envelope, ratchet)
    refusal = coverage_refusal(spec, citation, ratchet, envelope)
    if refusal is None:
        return status, reason, citation, detail
    return "unmet", COVERAGE_UNDISCLOSED, None, {**refusal, "cited_evidence": citation}


def format_undisclosed(refusal: Mapping[str, Any]) -> str:
    """The text after ``coverage undisclosed: `` -- one ``field: missing …;
    extra …`` clause per disagreeing field, each list capped at
    :data:`COVERAGE_PREVIEW` entries then summarised as ``+N more`` (the
    JSON carries every entry; this cap only keeps a terminal line readable
    for a deck with dozens of rule-free layers). A ``no_coverage_block``
    refusal says that instead -- there are no entries to name."""
    if refusal.get("reason") == "no_coverage_block":
        return "cited evidence reports no coverage block"
    if refusal.get("reason") == "malformed_coverage_field":
        fields = ", ".join(refusal["fields"])
        return "cited evidence reports coverage fields that are not lists: " + fields

    def shown(entries: list[Any]) -> str:
        names = [str(entry) for entry in entries[:COVERAGE_PREVIEW]]
        if len(entries) > COVERAGE_PREVIEW:
            names.append(f"+{len(entries) - COVERAGE_PREVIEW} more")
        return ", ".join(names)

    parts = []
    if refusal.get(redaction.REDACTED):
        return redaction.format_undisclosed(refusal)
    for field, diff in refusal.items():
        named = []
        if diff.get("missing"):
            named.append(f"missing {shown(diff['missing'])}")
        if diff.get("extra"):
            named.append(f"extra {shown(diff['extra'])}")
        parts.append(f"{field}: {'; '.join(named)}")
    return "; ".join(parts)


def drc_coverage_disclosure(
    kind: str,
    envelope: Mapping[str, Any],
    fields: tuple[str, ...] = COVERAGE_FIELDS,
) -> dict[str, Any] | None:
    """The ``coverage`` fields a DRC claim must disclose, quoted verbatim
    off the cited envelope (issue #2002) -- or ``None`` when there is
    nothing to quote.

    ``fields`` is :data:`~.signoff_coverage_ratchet.COVERAGE_FIELDS` by
    default -- the three fields ``docs/design-evidence-tiers.md`` item 3
    requires a DRC claim to disclose -- and
    :data:`~.signoff_coverage_ratchet.FULL_COVERAGE_FIELDS` for the full
    ratchet's citation (issue #10182), whose comparison reads the two extra
    fields off it. Only there: every current `klt drc` report carries
    ``unmodeled_rules``, so quoting them on every citation would make every
    committed tier report read ``drifted`` on an upgrade alone.

    ``None`` in exactly two cases, and they mean the same thing to a reader
    ("this artifact makes no coverage statement"), never "the deck has no
    gaps":

    - ``kind != "drc"``. No other envelope kind carries a ``coverage`` block
      of this shape, and item 3 is the only item whose doc text names these
      fields. (`klt lvs`'s own coverage-shaped disclosures are deliberately
      out of scope -- see `docs/cli/signoff.md`'s "DRC coverage is reported,
      not graded" section.)
    - The envelope has no ``coverage`` key at all, or a non-object one:
      evidence committed before `klt drc` reported coverage. Back-compat is
      the whole reason this is ``None`` rather than a dict of empty lists --
      an old envelope must not read as a deck that checked everything.

    Individual fields are normalised to a list (``[]`` for a missing or
    non-list value) so a consumer never has to re-do that check; this is a
    *shape* normalisation of a present ``coverage`` block, not a fabricated
    coverage claim for an absent one. ``approximated_rules`` -- which
    `klt drc` omits when no checked rule declares an approximation --
    thereby compares as the empty set, nothing to declare.
    """
    if kind != "drc":
        return None
    coverage = envelope.get("coverage")
    if not isinstance(coverage, dict):
        return None

    def _field(name: str) -> list[Any]:
        value = coverage.get(name)
        return list(value) if isinstance(value, list) else []

    return {field: _field(field) for field in fields}


def _coverage_keys(field: str, entries: list[Any]) -> list[str]:
    """The comparison keys of one reported field's entries, in order:
    verbatim strings, or -- for ``approximated_rules``, which one rule may
    enter under several classes -- each rule id once."""
    keys = [entry_key(field, entry) for entry in entries]
    return list(dict.fromkeys(keys)) if field == APPROXIMATED_RULES else keys


def format_coverage(coverage: dict) -> str:
    """One line summarising a `drc` citation's disclosed `coverage` fields
    (issue #2002): each field's entry count, plus the first few entries by
    name.

    Counts first so a non-zero gap is visible without reading the names, and
    every field is always shown -- including a `0` -- because "this deck
    skipped no rules" is exactly the statement item 3 asks a claim to make,
    and it must not be indistinguishable from a field that went unreported
    (an envelope with no `coverage` block at all prints no coverage line at
    all; see the call site).

    The two fields only ``require_full_coverage_disclosure`` puts on a
    citation (issue #10182) render when present and only then, so a
    three-field citation's line is exactly what it always was;
    ``approximated_rules`` counts distinct rule ids -- the entries a
    declaration names -- not the report's per-class notes. A redacting
    manifest's block (issue #11001) renders through
    :func:`~.signoff_coverage_redaction.format_coverage`.
    """
    if coverage.get(redaction.REDACTED):
        return redaction.format_coverage(coverage)
    parts = []
    for field in FULL_COVERAGE_FIELDS:
        if field not in coverage and field not in COVERAGE_FIELDS:
            continue
        keys = _coverage_keys(field, coverage.get(field) or [])
        shown = ", ".join(keys[:COVERAGE_PREVIEW])
        if len(keys) > COVERAGE_PREVIEW:
            shown += f", +{len(keys) - COVERAGE_PREVIEW} more"
        suffix = f" ({shown})" if keys else ""
        parts.append(f"{field}={len(keys)}{suffix}")
    return ", ".join(parts)


def drc_citation_lines(citation: Mapping[str, Any]) -> list[str]:
    """The lines a `drc` citation's own disclosures render as under
    ``cite:`` in ``--format text`` -- ``coverage:`` then ``waived:``
    (issues #2002, #9549), whichever the citation carries -- or ``[]`` when
    it carries neither.

    One function for both print sites in :mod:`.cli.signoff_cmd`: a
    ``"met"`` item's citation, and the ``detail.cited_evidence`` echo a
    ``require_coverage_disclosure`` refusal prints, so the two can never
    drift -- and so the second line reached a caller sitting at both its
    file-size and its complexity-ratchet ceiling as one branch-free loop.
    Returned without the indentation, like
    :func:`.signoff_details._pex_citation_lines`.
    """
    lines = []
    coverage = citation.get("coverage")
    if coverage:
        lines.append(f"coverage: {format_coverage(coverage)}")
    waived = citation.get("waived")
    if waived:
        lines.append(f"waived: {format_waived(waived)}")
    return lines
