"""The manifest keys that turn T1 item 3's DRC coverage disclosure from
reported into graded, and the fields each of them compares.

The disclosure itself -- what a `klt drc` report states, how it is quoted
onto a citation and how a disagreeing declaration is refused -- lives in
:mod:`.signoff_coverage_disclosure`. This is the leaf vocabulary that module
and :mod:`.signoff` share, kept free of imports from either so the two can
never form a cycle.

``require_coverage_disclosure`` (issue #5789)
    Item 3's disclosure is claimant-enforced by default: a claim that hides
    every disclosed gap grades ``met`` exactly like a fully-disclosing one,
    because a manifest had no field to state its disclosure in -- the gap
    #2002 left open. A manifest that wants the comparison sets the top-level
    boolean ``"require_coverage_disclosure": true`` and enumerates the gaps
    it claims on item 3's evidence entry, under ``coverage_disclosed``:

    .. code-block:: json

        "3": {
          "file": "drc.json",
          "coverage_disclosed": {
            "layers_in_stream_without_rules": ["70/20", "71/20"],
            "rules_skipped": ["met5.4", "met5.5"],
            "deck_scope": ["5.x", "6.x"]
          }
        }

    Under the ratchet a would-be-``met`` item 3 citation whose declaration
    is not **set-equal** (order-insensitive, per field) to the coverage its
    envelope reports grades ``unmet`` / ``coverage_undisclosed``, with
    ``detail.coverage_undisclosed`` naming the per-field ``missing`` entries
    (reported by the envelope, absent from the claim) and ``extra`` entries
    (claimed, no longer reported -- deck drift is a false claim too). Set
    equality, not subset, for exactly that reason. Off by default, so
    existing manifests grade byte-identically.

``require_full_coverage_disclosure`` (issue #10182)
    The ratchet above compares three fields, and a `klt drc` report's
    ``coverage`` block states two more things a ``clean`` must not be read
    as covering: ``unmodeled_rules`` (foundry rule ids the deck knowingly
    does not transcribe) and ``approximated_rules`` (checked rules whose
    result is an approximation -- the entries where a zero count is most
    likely to be over-read). Neither could be declared, so a claim that said
    nothing about either graded ``met``. The top-level boolean
    ``"require_full_coverage_disclosure": true`` *implies*
    ``require_coverage_disclosure`` and widens the comparison to all five
    fields: the declaration then also carries the two as lists of strings,
    an approximated rule named once by rule id however many approximation
    classes the report lists for it. Only under it does the citation's
    ``coverage`` carry the two fields too -- the comparison reads the
    reported values off the citation -- so a tier report shows beside the
    claim exactly what was compared, and every committed report from a
    manifest that has not opted in still re-checks ``match``.

``redact_coverage_names`` (issue #11001)
    The ratchets above grade a claim that *enumerates* its gaps by name, and
    a project whose deck is confidential may not commit those names. The
    top-level boolean ``"redact_coverage_names": true`` turns the disclosure
    into a form that states no name. It **implies**
    ``require_coverage_disclosure`` (a declaration that cannot be compared
    must never pass), and under it every compared field of
    ``coverage_disclosed`` is ``{"count": N, "sha256": "<64 hex>"}``: the
    number of entries, and a **salted** SHA-256 of their sorted, unique
    comparison keys (operator ruling, 2026-12-24). The salt comes from the
    environment variable :data:`COVERAGE_SALT_ENV` and is never committed or
    printed. :mod:`.signoff_coverage_redaction` computes the digests, grades
    the declaration and replaces every name the report would otherwise
    carry; ``require_full_coverage_disclosure`` widens the redacted
    comparison to all five fields exactly as it widens the plain one.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, NamedTuple

#: The one T1 item whose DRC coverage these ratchets grade. The manifest
#: keys are top-level, but only item 3's doc text names these fields.
COVERAGE_DISCLOSURE_ITEM_ID = 3

#: The reason value an opted-in item 3 renders when the cited report's
#: coverage and the manifest's declaration disagree.
COVERAGE_UNDISCLOSED = "coverage_undisclosed"

#: The three fields item 3's claim must disclose -- the keys a
#: ``coverage_disclosed`` declaration accepts under ``require_coverage_disclosure``
#: alone, and the fields that ratchet compares.
COVERAGE_FIELDS = (
    "layers_in_stream_without_rules",
    "rules_skipped",
    "deck_scope",
)

#: The two further ``coverage`` fields ``require_full_coverage_disclosure``
#: adds to the comparison (issue #10182): foundry rule ids the deck
#: knowingly does not transcribe, and checked rules whose result is an
#: approximation. `klt drc` states both, and under the three-field ratchet a
#: claim that said nothing about either graded ``met``.
EXTENDED_COVERAGE_FIELDS = ("unmodeled_rules", "approximated_rules")

#: Every field the full ratchet compares, in the order a citation quotes them.
FULL_COVERAGE_FIELDS = (*COVERAGE_FIELDS, *EXTENDED_COVERAGE_FIELDS)

#: The one field whose entries are objects rather than strings --
#: ``{rule, class, description}``, one per approximation a checked rule
#: declares, so a single rule may carry several. It compares by rule id.
APPROXIMATED_RULES = "approximated_rules"


class CoverageRatchet(NamedTuple):
    """What a manifest's two coverage-ratchet keys say, read once by
    :func:`read_coverage_ratchet` and handed to the item-3 gate whole.

    ``on`` is whether item 3's declaration is compared at all; ``fields`` is
    what it is compared on -- :data:`COVERAGE_FIELDS`, or
    :data:`FULL_COVERAGE_FIELDS` under ``require_full_coverage_disclosure`;
    ``problem`` is the ``invalid_evidence`` message for a non-boolean key,
    or ``None``. One object rather than three flags so the wiring in
    :mod:`.signoff` stays a single argument at every call site sitting at
    its complexity ceiling.

    ``redact`` (issue #11001) is whether names leave the report as salted
    digests; ``salt`` is the private salt grading needs, ``None`` when none
    was supplied. Both default off, so the ratchet of a manifest naming no
    redaction key is the same three-field object it always was.
    """

    on: bool
    fields: tuple[str, ...]
    problem: str | None
    redact: bool = False
    salt: str | None = None

    def problem_for(self, item_id: int) -> str | None:
        """``problem`` when it is *this* item's ``invalid_evidence``: the
        read is manifest-wide, the ratchet is item 3's, so every other item
        ignores a malformed key entirely."""
        return self.problem if item_id == COVERAGE_DISCLOSURE_ITEM_ID else None


#: The ratchet of a manifest that names neither key: off, three fields, no
#: problem -- the default of every signature that takes a ratchet.
COVERAGE_RATCHET_OFF = CoverageRatchet(False, COVERAGE_FIELDS, None)


def _read_bool_key(manifest: dict[str, Any], key: str) -> tuple[bool, bool]:
    """``(value, invalid)`` for an optional top-level manifest boolean:
    absent, ``null`` or ``false`` is ``(False, False)``; a non-boolean is
    ``(False, True)``."""
    raw = manifest.get(key)
    if raw is None:
        return False, False
    if not isinstance(raw, bool):
        return False, True
    return raw, False


def read_require_coverage_disclosure(manifest: dict[str, Any]) -> tuple[bool, bool]:
    """``(require, invalid)`` for a block manifest's optional top-level
    ``require_coverage_disclosure``.

    Absent, ``null`` or ``false`` is ``(False, False)`` -- grading is
    exactly what it was before the key existed, and no new report key is
    emitted. A non-boolean value is ``(False, True)``, which degrades item
    3 alone to ``invalid_evidence``; like a malformed ``coverage_disclosed``
    it never raises, so one bad key cannot fail the whole report. Mirrors
    :func:`.signoff_derived_rows.read_require_derived_rows`.
    """
    return _read_bool_key(manifest, "require_coverage_disclosure")


#: The manifest keys :func:`read_coverage_ratchet` reads, in the order a
#: malformed one is named: the base ratchet, the full ratchet, redaction.
REQUIRE_COVERAGE_KEY = "require_coverage_disclosure"
REQUIRE_FULL_COVERAGE_KEY = "require_full_coverage_disclosure"
REDACT_COVERAGE_NAMES_KEY = "redact_coverage_names"
_RATCHET_KEYS = (
    REQUIRE_COVERAGE_KEY,
    REQUIRE_FULL_COVERAGE_KEY,
    REDACT_COVERAGE_NAMES_KEY,
)

#: The environment variable carrying the private salt of a redacting
#: manifest (issue #11001). It is read from the environment -- never from
#: the manifest, which is committed -- and never printed.
COVERAGE_SALT_ENV = "KLT_SIGNOFF_COVERAGE_SALT"

#: The shortest salt grading accepts. A one-character salt is brute-forced
#: as easily as an unsalted digest of a short list is guessed -- the attack
#: salting exists to rule out.
COVERAGE_SALT_MIN_CHARS = 16


def coverage_salt(environ: Mapping[str, str] | None = None) -> str | None:
    """The private salt of a redacting manifest, or ``None`` when no usable
    one was supplied (issue #11001): the value of :data:`COVERAGE_SALT_ENV`
    in ``environ`` (``os.environ`` by default), stripped, when it is at
    least :data:`COVERAGE_SALT_MIN_CHARS` characters long."""
    raw = (os.environ if environ is None else environ).get(COVERAGE_SALT_ENV)
    salt = raw.strip() if isinstance(raw, str) else ""
    return salt if len(salt) >= COVERAGE_SALT_MIN_CHARS else None


def read_coverage_ratchet(manifest: dict[str, Any]) -> CoverageRatchet:
    """The :class:`CoverageRatchet` of a block manifest's three optional
    top-level keys, ``require_coverage_disclosure`` (issue #5789),
    ``require_full_coverage_disclosure`` (issue #10182) and
    ``redact_coverage_names`` (issue #11001).

    Any of the three ``true`` turns the ratchet on -- redaction implies the
    comparison, since a declaration that cannot be read is not a disclosure.
    The full key widens the comparison to :data:`FULL_COVERAGE_FIELDS`: a
    manifest that sets only it is ratcheted on all five, and one that sets
    only ``require_coverage_disclosure`` grades exactly as it always has. A
    non-boolean under any key is item 3's ``invalid_evidence`` -- never
    raised, so one bad key cannot fail the whole report -- naming the first
    malformed key, and the ratchet then reads off: an opt-in requirement must
    never fail open, nor half-apply beside a key that could not be read.
    Redaction is the one thing a malformed key does not turn off: a
    ``redact_coverage_names`` that is present but not a boolean reads as on,
    salt included, so no item's citation publishes names.
    """
    read = {key: _read_bool_key(manifest, key) for key in _RATCHET_KEYS}
    malformed = next((key for key in _RATCHET_KEYS if read[key][1]), None)
    require, full, redact = (read[key][0] for key in _RATCHET_KEYS)
    redact = redact or read[REDACT_COVERAGE_NAMES_KEY][1]
    salt = coverage_salt() if redact else None
    if malformed is not None:
        return CoverageRatchet(
            False,
            COVERAGE_FIELDS,
            f"'{malformed}' must be a boolean",
            redact=redact,
            salt=salt,
        )
    return CoverageRatchet(
        require or full or redact,
        FULL_COVERAGE_FIELDS if full else COVERAGE_FIELDS,
        None,
        redact=redact,
        salt=salt,
    )


def malformed_coverage_fields(
    envelope: Mapping[str, Any] | None, fields: tuple[str, ...]
) -> list[str]:
    """The ``fields`` -- those the active ratchet compares -- that the cited
    report's ``coverage`` block carries as a key but not as a list (issue
    #10243); ``[]`` when it carries none, or there is no report or no block.
    Read off the raw report: the quoted citation has normalised every such
    value to ``[]``, which a claim declaring nothing would match. An *absent*
    field is not this case: it compares as the empty set (#10182).
    """
    block = (envelope or {}).get("coverage")
    if not isinstance(block, Mapping):
        return []
    return [f for f in fields if f in block and not isinstance(block[f], list)]


def entry_key(field: str, entry: Any) -> str:
    """The string one reported ``coverage`` entry compares -- and renders --
    as. Every field but :data:`APPROXIMATED_RULES` is a list of strings,
    compared verbatim; an ``approximated_rules`` entry is an object, and
    its ``rule`` id is the key. An entry carrying no readable one (a
    hand-edited report) falls back to its verbatim text, so a reported
    approximation is never silently dropped from the comparison."""
    if (
        field == APPROXIMATED_RULES
        and isinstance(entry, Mapping)
        and isinstance(entry.get("rule"), str)
    ):
        return entry["rule"]
    return str(entry)
