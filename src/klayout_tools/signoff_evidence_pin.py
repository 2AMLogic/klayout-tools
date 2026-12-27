"""The ``provenance.input`` readers for :mod:`.signoff`: the grader's own
re-hash of a file-backed ``functional-verification`` citation and the
unverifiable-pin note (issues #3063, #3747, #4893), the shape-checked read of
a cited envelope's ``provenance`` block (issue #9553), the
``citation.artifact_binding`` disclosure of a met artifact-anchored generic
citation (issue #2718), and the refusal of a citation whose layout stream
drifted (issues #9705, #10181, #10212); extracted for the file-size
ratchet."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._jsonnum import is_int
from ._provenance import sha256_file
from .signoff_attest_binding import attestation_record
from .signoff_base import SignoffError
from .signoff_git_source import git_scoped
from .signoff_input_set import declares_member_binding
from .signoff_unmet_reasons import (
    _REASON_STALE_EVIDENCE,
    _REASON_UNANCHORED_EVIDENCE,
    _REASON_WRONG_ITEM,
)

#: ``citation.content_hash_basis`` when the live hash is the grader's own
#: re-hash of the cited evidence file (``functional-verification``).
CONTENT_HASH_BASIS_EVIDENCE_FILE = "evidence_file"

#: The report kinds that re-hash the layout they ran on and refuse ``met`` on
#: a drifted one wherever an item accepts them (#9705, #10181, #10212); ``sim``
#: and ``pex`` stay disclosure-only, since their ``input_verified`` cannot say so.
LAYOUT_STREAM_KINDS: frozenset[str] = frozenset({"drc", "lvs", "extract", "erc"})


PIN_VERIFIED = "verified"
PIN_STALE = "stale"
PIN_UNVERIFIABLE = "unverifiable"


def provenance_input_block(
    kind: str, envelope: Mapping[str, Any], source: str
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """``(provenance, input)`` -- an envelope recognised as ``kind``: its
    optional ``provenance`` block and the ``input`` block inside it, each
    ``{}`` when the envelope carries none or ``null``.

    Raises :class:`SignoffError` when either is present but is not an object
    (issue #9553). Every declared shape types ``provenance``
    ``dict[str, Any] | None`` and ``docs/json-contract.md`` types its
    ``input`` ``{content_hash, role}`` or ``null``, so a string, array or
    number there is a malformed envelope exactly as a mistyped required field
    is. Envelope validation leaves optional fields to their readers; this is
    the read every grading path that dereferences the block goes through
    first, so none of them calls ``.get`` on it unchecked or reads a
    malformed block as an absent one.
    """
    provenance = _object_or_empty(
        envelope.get("provenance"), kind, "provenance", source
    )
    if not provenance:
        return {}, {}
    return provenance, _object_or_empty(
        provenance.get("input"), kind, "provenance.input", source
    )


def _object_or_empty(
    value: Any, kind: str, label: str, source: str
) -> Mapping[str, Any]:
    """``value`` when it is an object, ``{}`` when it is ``None``, and a
    :class:`SignoffError` naming the field otherwise."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SignoffError(
            f"envelope '{source}' matches the klt {kind} shape but its "
            f"'{label}' is {type(value).__name__}, expected an object or "
            "null -- a malformed envelope is rejected rather than graded (see "
            "docs/cli/signoff.md)"
        )
    return value


def common_input_hash(value: Any) -> str | None:
    """The digest shared by every shard of a merged sim report.

    Only a *list* reduces to ``None`` (empty or non-uniform). A scalar comes
    back untouched, ``""`` included: a declared empty-string ``content_hash``
    is echoed verbatim (#6403)."""
    if isinstance(value, list):
        if not value or not all(member == value[0] for member in value):
            return None
        return value[0]
    return value


def content_hash_pin_state(
    expected_hash: str | None, live_hash: str | None
) -> str | None:
    """Compare a manifest-pinned ``content_hash`` to the resolved live one.

    ``None`` when the entry pins nothing; otherwise ``"verified"`` (equal),
    ``"unverifiable"`` (no live hash to compare) or ``"stale"`` (differs).
    Shared by the staleness gate and the issue #3063 disclosure on the
    ``yield`` refusals so the two cannot drift.
    """
    if expected_hash is None:
        return None
    if live_hash is None:
        return PIN_UNVERIFIABLE
    return PIN_VERIFIED if live_hash == expected_hash else PIN_STALE


def unverifiable_pin_note(check_kind: str, resolution: Mapping[str, Any]) -> str:
    """Why a pinned ``content_hash`` cannot be compared (issues #3747, #4893,
    #5550)."""
    if check_kind == "sim":
        provenance = (resolution.get("envelope") or {}).get("provenance") or {}
        if isinstance((provenance.get("input") or {}).get("content_hash"), list):
            return (
                "The merged sim report has mixed or missing per-shard input hashes. "
                "A single netlist digest is required to compare this pin."
            )
    if check_kind == "functional-verification":
        provenance = (resolution.get("envelope") or {}).get("provenance") or {}
        if provenance.get("input") is not None:
            # A report from the klt that added the block (issue #5550): the
            # pin *has* a field to compare against, but this run's digest is
            # null -- a source could not be hashed.
            return (
                "functional-verification provenance.input.content_hash is "
                "null (a source could not be hashed); the pin cannot be "
                "compared"
            )
        # No digest to compare, for one of two reasons: a report from a klt
        # predating the block (no ``provenance`` key), or an
        # ``options.from_synthesize`` run from this klt (a block whose
        # ``input`` is null by design -- its design input is the netlist).
        subject = (
            "this options.from_synthesize functional-verification envelope "
            "(its design input is the synthesized netlist, pinned by "
            "from_synthesize.netlist_sha256, so provenance.input is null)"
            if provenance
            else "this legacy functional-verification envelope (from a klt "
            "predating the provenance block)"
        )
        if resolution.get("command") is not None:
            return (
                f"{subject} carries no provenance.input.content_hash, and a "
                "command-backed citation's stdout is not a stable file the "
                "grader can re-hash; cite the envelope as a file to pin its "
                "bytes"
            )
        return (
            f"{subject} carries no provenance.input.content_hash, and the "
            "cited evidence file could not be re-hashed; the pin cannot be "
            "compared"
        )
    return (
        f"{check_kind} envelopes carry no "
        "provenance.input.content_hash; the pin cannot be compared"
    )


def pin_disclosure(
    spec: Mapping[str, Any],
    resolution: Mapping[str, Any],
    *,
    check_kind: str | None = None,
) -> dict[str, Any]:
    """The manifest ``content_hash`` pin state, disclosed beside a refusal
    that does not itself grade the pin (issues #3063, #3747, #5598).

    ``{}`` when the manifest entry pins nothing -- no staleness claim was
    made, so none is answered. Otherwise ``content_hash_pin`` from
    :func:`content_hash_pin_state`, plus, when ``check_kind`` is given and
    the pin is uncomparable, the :func:`unverifiable_pin_note` saying why.

    Issue #5963: a pinned entry whose resolution also carries
    ``content_hash_unresolved`` (a `klt yield` samples document that could
    not be hashed from disk *and* whose declared store pin could not resolve
    it) has that disclosure folded in beside the pin state, so an unmet
    item's ``detail`` names why -- the same field the ``met`` citation
    carries -- instead of only the generic note. An entry that pins nothing
    is untouched, exactly as before.

    The single implementation behind every site that surfaces a pin without
    letting it move the verdict, so those sites cannot drift.
    """
    pin_state = content_hash_pin_state(
        spec.get("content_hash"), resolution["content_hash"]
    )
    if pin_state is None:
        return {}
    detail: dict[str, Any] = {"content_hash_pin": pin_state}
    if pin_state == PIN_UNVERIFIABLE and check_kind is not None:
        detail["content_hash_pin_note"] = unverifiable_pin_note(check_kind, resolution)
    unresolved = resolution.get("content_hash_unresolved")
    if unresolved is not None:
        detail["content_hash_unresolved"] = unresolved
    return detail


#: ``citation.input_verified_note`` for a ``generic``/``model-run``
#: envelope that declares ``provenance.input.content_hash`` naming
#: nothing verification answers -- no usable ``provenance.input.path``,
#: and no ``paths`` set that answered through its members (issue #6403):
#: the declared hash is silently
#: never re-hashed, and ``input_verified: null`` also means "nothing to
#: hash", so it cannot say "declared, never checked" on its own.
DECLARED_HASH_UNBOUND = "declared_hash_unbound"

#: The ``--`` gloss each ``input_verified_note`` token renders with in
#: ``klt signoff --format text`` (issue #6403), keyed by token so a second
#: token can never inherit this one's explanation; unmapped tokens render
#: bare.
INPUT_VERIFIED_NOTE_GLOSSES = {
    DECLARED_HASH_UNBOUND: "declared hash binds nothing -- never re-hashed",
}


def _usable_input_path(path: Any) -> bool:
    """Whether a ``provenance.input.path`` value is a shape the opt-in
    branch (issue #2403) can even attempt: a non-empty string, or a
    ``{path, scope: "repo"}`` object -- the same shapes
    ``signoff._generic_binding_path`` accepts, so this note cannot fire on
    a declaration the resolution machinery treats as a real (if
    unsuccessful) attempt."""
    if isinstance(path, str) and path:
        return True
    return isinstance(path, Mapping) and path.get("scope") == "repo"


def declared_hash_unbound_disclosure(
    resolution: Mapping[str, Any],
) -> dict[str, str]:
    """Issue #6403: a ``generic``/``model-run`` envelope that declares
    ``provenance.input.content_hash`` (non-empty string) naming nothing
    verification answers has that hash silently never re-hashed -- the
    citation renders ``input_verified: null`` exactly like one declaring
    no hash at all. That is: no usable ``provenance.input.path``, or a
    ``provenance.input.paths`` set that never answered (malformed, empty,
    or on a ``model-run`` envelope, whose set is never member-verified) --
    a well-formed ``generic`` set answers through its members and is not
    unbound. Returns ``{"input_verified_note": DECLARED_HASH_UNBOUND}`` so
    the declared-but-never-checked case is visible beside the unchanged
    ``null``; ``{}`` (no key) for every envelope the note does not
    describe. Disclosure only, like every citation field -- never
    consulted by any grading rule."""
    if resolution["kind"] not in ("generic", "model-run"):
        return {}
    provenance = resolution["envelope"].get("provenance")
    input_block = provenance.get("input") if isinstance(provenance, Mapping) else None
    if not isinstance(input_block, Mapping):
        return {}
    if "paths" in input_block:
        # A `paths` set binds through its members, not `input.path`: the
        # note stays off it exactly while the set answered (members were
        # verified -- `input_verified` settled or members rendered). A
        # malformed or empty set re-hashes nothing
        # (`fold_input_set` forces `input_verified: null`), and a
        # `model-run` envelope's set is never folded at all, so in both
        # the declared hash binds nothing with no disclosure -- the exact
        # gap this note exists to close -- and it fires.
        if resolution.get("input_verified") is not None or resolution.get(
            "input_members"
        ):
            return {}
    elif _usable_input_path(input_block.get("path")):
        return {}
    declared = input_block.get("content_hash")
    if not isinstance(declared, str) or not declared:
        return {}
    return {"input_verified_note": DECLARED_HASH_UNBOUND}


def generic_artifact_binding(
    envelope: Mapping[str, Any], resolution: Mapping[str, Any]
) -> dict[str, Any]:
    """The ``citation.artifact_binding`` disclosure for a ``"met"``
    artifact-anchored generic citation (issue #2718): which item the
    attestation declared, which artifact it is bound to (``path`` exactly as
    the envelope names it -- a string or a ``{path, scope}`` object), and the
    hash that artifact re-hashed to. ``summary``/``source`` are echoed when
    the envelope carries them, so a reader sees what was audited without
    opening the envelope; they are never graded. A graded, matching
    regeneration claim (items 1/2, issue #2887) is added by
    :func:`~klayout_tools.signoff._bind_anchored_citation`, not here.

    A ``provenance`` block, or an ``input`` inside it, that is present but
    not an object raises :class:`SignoffError` (issue #9553) -- a resolution
    :func:`~klayout_tools.signoff._resolve_evidence` produced has already
    refused that shape, so this guard only keeps the read itself safe.
    """
    _, input_block = provenance_input_block(
        "generic",
        envelope,
        resolution.get("file") or resolution.get("command") or "<evidence>",
    )
    binding: dict[str, Any] = {
        "t1_item": envelope.get("t1_item"),
        "path": input_block.get("path"),
        "content_hash": resolution["content_hash"],
        "input_verified": resolution.get("input_verified"),
    }
    if resolution.get("input_members"):
        binding["members"] = resolution["input_members"]
    for field in ("summary", "source"):
        value = envelope.get(field)
        if isinstance(value, str):
            binding[field] = value
    # Issue #2844: an envelope produced by `klt signoff --attest` names the
    # producer and how many item-specific checks backed its status, so a
    # reader (or a fleet roll-up) can tell a derived pass from a hand-written
    # one. Disclosure only -- never graded, and absent for any envelope that
    # carries no `attestation` block.
    attestation = envelope.get("attestation")
    if isinstance(attestation, Mapping) and isinstance(
        attestation.get("producer"), str
    ):
        binding["attestation"] = attestation_record(attestation)
    return binding


def rehash_evidence_file(
    check_kind: str,
    spec: Mapping[str, Any],
    file_label: str | None,
    actual_hash: str | None,
    input_verified: bool | None,
    provenance: Mapping[str, Any],
) -> tuple[str | None, str | None, bool | None]:
    """Issue #4893: a ``functional-verification`` envelope records no input
    hash, so a file-backed citation that the manifest pins is re-hashed and the
    pin binds the evidence file's own bytes. Hashed only when pinned, so an
    unpinned entry's output is unchanged. Returns ``(actual_hash, basis,
    input_verified)``.

    Since issue #5550 an envelope whose ``provenance.input`` is present pins
    its *RTL* digest instead (``provenance.input.content_hash``), so the
    re-hash applies only where the envelope has no ``input`` to compare: a
    report committed by an older ``klt`` (no block, ``{}`` here) and an
    ``options.from_synthesize`` report (a block whose ``input`` is ``null`` by
    design -- its design input is the netlist). A present ``input`` -- even a
    null-digest one (a source that could not be hashed) -- suppresses it,
    keeping the pin's meaning from silently flipping back to the report's own
    bytes."""
    if (
        actual_hash is None
        and provenance.get("input") is None
        and check_kind == "functional-verification"
        and file_label is not None
        and spec.get("content_hash") is not None
    ):
        evidence_digest = sha256_file(file_label)
        if evidence_digest is not None:
            return (
                f"sha256:{evidence_digest}",
                CONTENT_HASH_BASIS_EVIDENCE_FILE,
                True,
            )
    return actual_hash, None, input_verified


#: ``detail.missing`` vocabulary for an ``unanchored_evidence`` binding
#: refusal (issue #5124).
MISSING_T1_ITEM = "t1_item"
MISSING_INPUT_PATH = "provenance.input.path"
MISSING_CONTENT_HASH = "manifest content_hash"

#: Refusal for an item-1 envelope that enumerates attested members it does
#: not bind (issue #5640): a pre-0.9.0 producer wrote only the
#: inventory-file binding, so the envelope's own ``attestation.checks[]``
#: prove it knew about sources and derived files it pinned nothing for.
REASON_PROVENANCE_NARROWER = "provenance_narrower_than_attested"

#: ``detail.missing`` entry for that refusal: the binding key a current
#: ``klt signoff --attest 1`` envelope carries.
MISSING_PROVENANCE_PATHS = "provenance.input.paths"


def generic_binding_check(
    item_id: int | None,
    envelope: Mapping[str, Any],
    spec: Mapping[str, Any],
    anchored: bool,
    binding_present: bool,
) -> tuple[str | None, list[str]]:
    """``(refusal, missing)`` for a generic citation bound to T1 ``item_id``
    (issues #2718, #5124). ``refusal`` is ``"wrong_item"`` for a declared
    ``t1_item`` naming another item, ``"unanchored_evidence"`` when a field
    is missing, ``REASON_PROVENANCE_NARROWER`` for an item-1 envelope that
    enumerates attested members it does not bind (issue #5640), else
    ``None``. ``missing`` names the absent fields: a ``t1_item`` absent
    (anchored item only) or not an integer, ``provenance.input.path``
    unusable, no manifest ``content_hash``, or
    ``MISSING_PROVENANCE_PATHS`` for the narrow-binding refusal."""
    declared = envelope.get("t1_item")
    if is_int(declared) and declared != item_id:
        return _REASON_WRONG_ITEM, []
    missing: list[str] = []
    if (declared is None and anchored) or (
        declared is not None and not is_int(declared)
    ):
        missing.append(MISSING_T1_ITEM)
    if anchored and not binding_present:
        missing.append(MISSING_INPUT_PATH)
    if anchored and not isinstance(spec.get("content_hash"), str):
        missing.append(MISSING_CONTENT_HASH)
    if not missing and item_id == 1 and provenance_narrowing(envelope) is not None:
        return REASON_PROVENANCE_NARROWER, [MISSING_PROVENANCE_PATHS]
    return (_REASON_UNANCHORED_EVIDENCE if missing else None), missing


def attested_present_members(envelope: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The ``attestation.checks[]`` entries recording a ``present`` file with
    a usable path -- the members a ``klt signoff --attest`` envelope
    enumerated (the set issue #4197 re-hashes, counted for #5640's breadth
    floor). ``[]`` for an envelope with no ``attestation.checks[]`` or none
    that enumerates a file."""
    attestation = envelope.get("attestation")
    checks = attestation.get("checks") if isinstance(attestation, Mapping) else None
    if not isinstance(checks, list):
        return []
    return [
        check
        for check in checks
        if isinstance(check, Mapping)
        and check.get("check") == "present"
        and (isinstance(check.get("path"), str) or git_scoped(check.get("path")))
        and check["path"]
    ]


def provenance_narrowing(envelope: Mapping[str, Any]) -> dict[str, Any] | None:
    """The coverage loss an envelope proves about itself (issue #5640), or
    ``None`` when it does not narrow: ``{"attested_members", "bound_paths"}``
    when it enumerates ``present`` checks but declares no per-member binding
    -- neither a ``provenance.input.paths`` set nor a records file (issue
    #5945) -- the pre-0.9.0 producer's shape, binding its inventory alone. A
    malformed declaration is not narrowing: its own refusal applies."""
    present = attested_present_members(envelope)
    if not present:
        return None
    provenance = envelope.get("provenance")
    input_block = provenance.get("input") if isinstance(provenance, Mapping) else None
    if declares_member_binding(input_block):
        return None
    return {"attested_members": len(present), "bound_paths": 0}


def unanchored_detail(
    missing: list[str], spec: Mapping[str, Any], resolution: Mapping[str, Any]
) -> dict[str, Any]:
    """``detail`` for a binding refusal: ``{}`` when nothing is missing, else
    ``missing`` plus, when the pin is what is missing, the manifest entry
    shape to cite, and, for the narrow-binding refusal, the breadth counts
    the record states the loss with (issue #5640)."""
    if not missing:
        return {}
    detail: dict[str, Any] = {"missing": list(missing)}
    if MISSING_PROVENANCE_PATHS in missing:
        counts = provenance_narrowing(resolution.get("envelope") or {})
        if counts is not None:
            detail.update(counts)
    live_hash = resolution["content_hash"]
    if MISSING_CONTENT_HASH in missing and live_hash is not None:
        detail["manifest_entry"] = {
            "file": spec.get("file"),
            "content_hash": live_hash,
        }
    return detail


def layout_stream_refusal(
    resolution: Mapping[str, Any], *, accepted: bool = True
) -> str | None:
    """:data:`_REASON_STALE_EVIDENCE` when ``resolution`` is a
    :data:`LAYOUT_STREAM_KINDS` report naming a layout that no longer re-hashes
    to what the report ran on, else ``None`` (issues #9705, #10181, #10212).

    ``input_verified`` is the existing layout re-hash (issue #2196). Only an
    explicit ``False`` -- a named layout was read and differs -- refuses.
    ``True`` and ``None`` (unverifiable: the layout is missing, unreadable or
    one the git index does not track) keep the grade they always had, unlike
    the artifact-anchored ``generic`` items, which also refuse ``None``. A
    per-citation verdict, so a list-form item names the stale member under
    ``detail.failed_citations`` through the ordinary aggregation.

    The refusal follows the report kind, not the item (#10212); ``accepted``
    is whether the item being graded accepts that kind, so a citation on its
    way to ``wrong_kind`` keeps that reason whatever its layout now hashes to.
    """
    if not accepted or resolution["kind"] not in LAYOUT_STREAM_KINDS:
        return None
    if resolution.get("input_verified") is False:
        return _REASON_STALE_EVIDENCE
    return None
