"""Redacted DRC coverage disclosure for T1 item 3 (issue #11001).

The coverage disclosure of :mod:`.signoff_coverage_disclosure` is made of
names: layer names, rule ids and deck-scope tokens quoted off the cited `klt
drc` report onto the citation, compared by name against the manifest's
``coverage_disclosed`` declaration and, under a ratchet, refused by naming
the ``missing`` and ``extra`` entries. A project whose deck is confidential
may commit none of that -- neither the names in the manifest nor the names a
committed `klt signoff` report prints -- so it had no form of disclosure
that could satisfy item 3 from committed files.

The manifest key ``redact_coverage_names``
(:mod:`.signoff_coverage_ratchet`) opts a block into the form this module
implements (operator ruling, 2026-12-24: it satisfies item 3, and the report
says it is redacted):

- **Declaration.** Each compared field of ``coverage_disclosed`` states a
  count and a salted digest instead of a list of names::

      "rules_skipped": {"count": 1, "sha256": "<64 hex digits>"}

  The digest is SHA-256 over the private salt, the field name and the
  compact JSON array of the field's sorted, unique comparison keys
  (:func:`field_digest`) -- the keys the plain comparison uses, so the two
  forms grade one claim the same way.
- **Grading.** A declared field matches when its count and its digest both
  equal the reported field's (:func:`redacted_refusal`). A disagreement names
  the field and shows both pairs, never an entry, and a missing salt refuses
  the item: what cannot be compared cannot pass.
- **Output.** :func:`redact_item_disclosures` rewrites every place a graded
  item carries a deck name -- a citation's ``coverage``, the ``skipped``
  records of a partial run, a waiver run's
  per-rule counts, an applied foundry-cell exception's rules and a
  cross-check citation's per-engine coverage -- into counts and digests,
  each block marked ``"redacted": true``, on passing and failing paths alike.
  A lapsed exception's per-rule counts become the number of rules.

The salt is read by :func:`.signoff_coverage_ratchet.coverage_salt` and
never reaches a report, a message or an exception. A digest is not secrecy:
whoever holds the salt and a candidate list can confirm a guess, and so can
whoever guesses a weak salt. ``docs/cli/signoff.md`` states the limits.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from ._jsonnum import is_int
from .signoff_coverage_ratchet import (
    COVERAGE_UNDISCLOSED,
    FULL_COVERAGE_FIELDS,
    CoverageRatchet,
    entry_key,
    malformed_coverage_fields,
)

#: The marker a redacted block carries: ``"redacted": true`` on a citation's
#: ``coverage`` and ``waived``, and on a refused item's
#: ``detail.coverage_undisclosed``.
REDACTED = "redacted"

#: The two keys of a redacted field, in a declaration and in a report.
COUNT = "count"
DIGEST = "sha256"

#: ``detail.coverage_undisclosed.reason`` when a redacting manifest was
#: graded without a usable salt.
SALT_MISSING = "salt_missing"

_DIGEST_RE = re.compile(r"[0-9a-f]{64}")

#: How many digest digits the text rendering shows. The JSON carries all 64.
_DIGEST_PREVIEW = 12

_UNREADABLE_REASON = "malformed_coverage_field"


def field_digest(salt: str, field: str, keys: Iterable[str]) -> str:
    """The salted SHA-256 hex digest of one field's comparison ``keys``:
    over the UTF-8 salt, the field name and the compact JSON array
    (``ensure_ascii=False``) of the keys sorted and deduplicated, each part
    followed by a NUL so no two inputs concatenate into a third. Order and
    repetition do not change it; an empty list is a digest like any other.
    """
    canonical = json.dumps(sorted(set(keys)), ensure_ascii=False, separators=(",", ":"))
    parts = b"".join(
        part.encode("utf-8") + b"\x00" for part in (salt, field, canonical)
    )
    return hashlib.sha256(parts).hexdigest()


def redacted_field(
    salt: str | None, field: str, entries: Iterable[Any]
) -> dict[str, Any]:
    """``{"count", "sha256"}`` for one reported field's ``entries``, compared
    as the plain comparison compares them (:func:`.signoff_coverage_ratchet.
    entry_key`, so ``approximated_rules`` counts rule ids). ``sha256`` is
    ``None`` when no salt was supplied -- the count still states the size of
    the gap, which is no secret."""
    keys = sorted({entry_key(field, entry) for entry in entries})
    return {
        COUNT: len(keys),
        DIGEST: field_digest(salt, field, keys) if salt is not None else None,
    }


def _key_list(fields: tuple[str, ...]) -> str:
    return ", ".join(fields[:-1]) + " or " + fields[-1]


def _is_declared_value(value: Any) -> bool:
    """Whether one declared field reads as written: exactly ``count`` (a
    non-negative JSON integer) and ``sha256`` (64 lowercase hex digits)."""
    return (
        isinstance(value, dict)
        and set(value) == {COUNT, DIGEST}
        and is_int(value[COUNT])
        and value[COUNT] >= 0
        and isinstance(value[DIGEST], str)
        and _DIGEST_RE.fullmatch(value[DIGEST]) is not None
    )


def normalize_redacted(
    raw: Any, fields: tuple[str, ...]
) -> tuple[dict[str, dict[str, Any]], bool]:
    """``(declared, malformed)`` for a redacting manifest's
    ``coverage_disclosed`` -- the twin of :func:`.signoff_coverage_disclosure.
    normalize_declared`. Absent or ``null`` declares nothing. Anything that
    is not an object of ``{count, sha256}`` values under ``fields`` is
    malformed, a list of names included: a claimant who wrote the plain form
    under redaction must be refused, never published."""
    if raw is None:
        return {}, False
    if not isinstance(raw, dict):
        return {}, True
    declared: dict[str, dict[str, Any]] = {}
    for field, value in raw.items():
        if field not in fields or not _is_declared_value(value):
            return {}, True
        declared[field] = {COUNT: value[COUNT], DIGEST: value[DIGEST]}
    return declared, False


def redacted_problem(spec: dict[str, Any], fields: tuple[str, ...]) -> dict | None:
    """The ``detail`` of item 3's ``invalid_evidence`` for a malformed
    redacted declaration, or ``None``. Names the keys and the shape, never a
    value -- the value may be the names the claimant meant to hide."""
    if normalize_redacted(spec.get("coverage_disclosed"), fields)[1]:
        return {
            "problem": (
                "'coverage_disclosed' must be an object whose keys are "
                f"{_key_list(fields)} and whose values are {{count, sha256}} "
                "objects"
            )
        }
    return None


def _unreadable(
    citation: dict[str, Any],
    envelope: Mapping[str, Any] | None,
    ratchet: CoverageRatchet,
) -> dict[str, Any] | None:
    """The ``reason`` refusal for a cited report whose coverage cannot be
    compared at all, marked redacted -- or ``None`` when it can."""
    reported = citation.get("coverage")
    if not isinstance(reported, dict):
        return {REDACTED: True, "reason": "no_coverage_block"}
    unreadable = malformed_coverage_fields(envelope, ratchet.fields)
    if unreadable:
        return {REDACTED: True, "reason": _UNREADABLE_REASON, "fields": unreadable}
    return None


def redacted_refusal(
    spec: dict[str, Any],
    citation: dict[str, Any],
    ratchet: CoverageRatchet,
    envelope: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """:func:`.signoff_coverage_disclosure.coverage_refusal` under redaction:
    the ``detail.coverage_undisclosed`` of a would-be-``met`` item 3 whose
    redacted declaration does not match the cited report, or ``None`` when
    it does. The caller has already refused a malformed declaration.

    A cited report that states no comparable coverage is refused as the
    plain comparison refuses it. Then a missing salt is
    :data:`SALT_MISSING`: the declaration cannot be checked, so it cannot
    pass. Otherwise each field's reported pair is compared whole with the
    declared one -- count *and* digest, so a right digest over the wrong
    number of entries is still a disagreement -- and a disagreeing field
    appears with both pairs under ``reported`` and ``claimed``. An undeclared
    field is the empty declaration, as in the plain form.
    """
    declared, malformed = normalize_redacted(
        spec.get("coverage_disclosed"), ratchet.fields
    )
    if malformed:
        return None
    unreadable = _unreadable(citation, envelope, ratchet)
    if unreadable is not None:
        return {COVERAGE_UNDISCLOSED: unreadable}
    salt = ratchet.salt
    if salt is None:
        return {COVERAGE_UNDISCLOSED: {REDACTED: True, "reason": SALT_MISSING}}
    reported = citation["coverage"]
    fields: dict[str, Any] = {}
    for field in ratchet.fields:
        was = redacted_field(salt, field, reported.get(field) or [])
        claimed = declared.get(field) or redacted_field(salt, field, [])
        if was != claimed:
            fields[field] = {"reported": was, "claimed": claimed}
    return {COVERAGE_UNDISCLOSED: {REDACTED: True, **fields}} if fields else None


def redact_coverage(coverage: Mapping[str, Any], salt: str | None) -> dict[str, Any]:
    """A citation's plain ``coverage`` block as a redacting report carries
    it: ``{"redacted": true}`` then every field as :func:`redacted_field`."""
    return {
        REDACTED: True,
        **{
            field: redacted_field(salt, field, entries)
            for field, entries in coverage.items()
        },
    }


def redact_waived(waived: Mapping[str, Any]) -> dict[str, Any]:
    """A waiver run's ``waived`` block without its rule ids: the per-rule
    map becomes how many rules it named. The marker count and the pin stay;
    neither is a deck name."""
    return {
        REDACTED: True,
        "waived_count": waived.get("waived_count"),
        "waived_rule_count": len(waived.get("waived_rule_counts") or {}),
        "waivers_content_hash": waived.get("waivers_content_hash"),
    }


def redact_exception(applied: Mapping[str, Any]) -> dict[str, Any]:
    """An applied foundry-cell exception without its rule ids: ``rules``
    becomes ``rule_count``. The cell and its hashes stay."""
    return {
        **{key: value for key, value in applied.items() if key != "rules"},
        "rule_count": len(applied.get("rules") or {}),
    }


def redact_lapse(lapse: Mapping[str, Any]) -> dict[str, Any]:
    """A lapsed foundry-cell exception's detail without its rule ids:
    ``unaccounted_rule_counts``, if present, becomes
    ``unaccounted_rule_count``."""
    redacted = dict(lapse)
    counts = redacted.pop("unaccounted_rule_counts", None)
    if counts is not None:
        redacted["unaccounted_rule_count"] = len(counts)
    return redacted


def redact_qualification(partial: Mapping[str, Any]) -> dict[str, Any]:
    """A citation's ``coverage_qualification`` without its ``skipped``
    records, each of which names a rule: the reason stays, and the records
    become how many units they stood for."""
    return {
        REDACTED: True,
        "reason": partial.get("reason"),
        "skipped_total": partial.get(
            "skipped_total", len(partial.get("skipped") or [])
        ),
    }


def _redact_engines(crosscheck: dict[str, Any], salt: str | None) -> None:
    engines = crosscheck.get("engines")
    for engine in (engines if isinstance(engines, dict) else {}).values():
        coverage = (engine or {}).get("coverage")
        if isinstance(coverage, dict):
            engine["coverage"] = redact_coverage(coverage, salt)


def redact_citation(citation: dict[str, Any], salt: str | None) -> None:
    """Redact, in place, every name-carrying block of one ``drc`` citation:
    ``coverage``, ``coverage_qualification``, ``waived``,
    ``foundry_cell_exceptions`` and the per-engine coverage of
    ``drc_crosscheck`` -- and of each part of a compound one.
    Other keys, and every other kind of citation, are left alone."""
    coverage = citation.get("coverage")
    if isinstance(coverage, dict):
        citation["coverage"] = redact_coverage(coverage, salt)
    partial = citation.get("coverage_qualification")
    if isinstance(partial, dict):
        citation["coverage_qualification"] = redact_qualification(partial)
    waived = citation.get("waived")
    if isinstance(waived, dict):
        citation["waived"] = redact_waived(waived)
    exceptions = citation.get("foundry_cell_exceptions")
    if isinstance(exceptions, list):
        citation["foundry_cell_exceptions"] = [
            redact_exception(applied) for applied in exceptions
        ]
    crosscheck = citation.get("drc_crosscheck")
    if isinstance(crosscheck, dict):
        _redact_engines(crosscheck, salt)
    for part in citation.get("parts") or []:
        redact_citation(part, salt)


def redact_item_disclosures(
    citation: dict[str, Any] | None,
    detail: dict[str, Any],
    extra: dict[str, Any],
    ratchet: CoverageRatchet,
) -> None:
    """Redact, in place, every citation one graded item's row carries -- the
    ``met`` citation, the members of a per-cell list, the ``cited_evidence``
    a refusal echoes -- and its applied or lapsed foundry-cell exceptions.
    The one hook :func:`.signoff._build_tier_item` needs, so a report is
    redacted on every path, whatever refused the item. A no-op unless
    ``ratchet.redact``.

    A citation reached twice (a list's first member is also its row's
    ``citation``) is redacted once: the blocks are not shaped to be read
    back as names.
    """
    if not ratchet.redact:
        return
    seen: set[int] = set()
    for block in (
        citation,
        detail.get("cited_evidence"),
        *(extra.get("citations") or []),
    ):
        if isinstance(block, dict) and id(block) not in seen:
            seen.add(id(block))
            redact_citation(block, ratchet.salt)
    exceptions = detail.get("foundry_cell_exceptions")
    if isinstance(exceptions, list):
        detail["foundry_cell_exceptions"] = [
            redact_exception(applied) for applied in exceptions
        ]
    elif isinstance(exceptions, dict):
        detail["foundry_cell_exceptions"] = redact_lapse(exceptions)


def _shown(pair: Mapping[str, Any]) -> str:
    digest = pair.get(DIGEST)
    suffix = (
        f" (sha256 {digest[:_DIGEST_PREVIEW]}…)"
        if isinstance(digest, str)
        else " (no digest)"
    )
    return f"{pair.get(COUNT)}{suffix}"


def format_coverage(coverage: Mapping[str, Any]) -> str:
    """The text after ``coverage: `` for a redacted block: each field's count
    and the head of its digest, never an entry."""
    listed = ", ".join(
        f"{field}={_shown(coverage[field])}"
        for field in FULL_COVERAGE_FIELDS
        if isinstance(coverage.get(field), dict)
    )
    return f"[redacted] {listed}"


def format_waived(waived: Mapping[str, Any]) -> str:
    """The text after ``waived: `` for a redacted block: the marker count,
    how many rules were waived under, and the pin."""
    pin = waived.get("waivers_content_hash")
    pinned = pin if isinstance(pin, str) else "unrecorded"
    return (
        f"[redacted] waived_count={waived.get('waived_count')}, "
        f"waived_rule_count={waived.get('waived_rule_count')}, "
        f"waivers_content_hash={pinned}"
    )


def format_undisclosed(refusal: Mapping[str, Any]) -> str:
    """The text after ``coverage undisclosed: `` for a redacted refusal: why
    a ``reason`` refusal cannot be graded, or each disagreeing field's
    reported and claimed pair."""
    if refusal.get("reason") == SALT_MISSING:
        return "redacted disclosure cannot be graded: no private salt was provided"
    parts = [
        f"{field}: reported {_shown(diff['reported'])}, "
        f"claimed {_shown(diff['claimed'])}"
        for field, diff in refusal.items()
        if field != REDACTED and isinstance(diff, dict)
    ]
    return "[redacted] " + "; ".join(parts)
