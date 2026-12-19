"""The ``hints.rejected`` classification of every ``same_nets(...,
must_match=True)`` assertion, split out of ``lvs_mismatch.py`` to keep that
file under its size-ratchet ceiling (issue #9146).

Four sources assert a net pair on the comparer before ``compare()`` runs: the
request's own ``hints.same_nets`` declarations (issue #499), the automatic
top-level-pin anchors (issue #2692), the caller's ``hints.constant_nets``
bindings (issue #3014) and the connectivity-derived anchors (issue #9146).
:func:`klayout_tools.lvs_mismatch._build_mismatches` hands every one of them
here, learns which the comparer confirmed (:func:`_same_nets_hint_outcomes`,
so a refused pair is not also reported as a generic ``topology`` entry), and
reports each refused pair once, with ``details`` telling the sources apart.
The refused anchor of a pin that is open on the layout side is re-worded
after the compare, once the two circuits have been read for open pins
(:func:`_mark_open_pin_anchor_refusals`, issue #9928).
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, NamedTuple

from .lvs_base import CATEGORY_HINTS_REJECTED, DERIVED_NET_ANCHOR_METHOD
from .lvs_mismatch import _mismatch, _NetKey
from .lvs_net_identity import NULL_NET_ANCHORS, lookup


def _same_nets_assertion_pairs(
    same_nets_hints: Sequence[tuple[str, str]] | None,
    anchored_pins: Sequence[tuple[str, str, str]] | None,
    constant_bindings: Sequence[tuple[str, str, str]] | None = None,
    derived_pairs: Sequence[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    """Every ``(layout net, reference net)`` pair this run asserted with
    ``same_nets(..., must_match=True)`` -- the request's own
    ``hints.same_nets`` pairs (issue #499), the automatic top-level-pin
    anchors (issue #2692), the caller's ``hints.constant_nets`` bindings
    (issue #3014) and the connectivity-derived anchors (issue #9146), whose
    third element (the pin / constant name, the derivation provenance) is
    dropped here."""
    return [
        (layout_name, reference_name)
        for layout_name, reference_name, _ in _same_nets_assertions(
            same_nets_hints, anchored_pins, constant_bindings, derived_pairs
        )
    ]


def _same_nets_assertions(
    same_nets_hints: Sequence[tuple[str, str]] | None,
    anchored_pins: Sequence[tuple[str, str, str]] | None,
    constant_bindings: Sequence[tuple[str, str, str]] | None = None,
    derived_pairs: Sequence[tuple[str, str]] | None = None,
) -> Iterator[tuple[str, str, dict[str, str] | None]]:
    """:func:`_same_nets_assertion_pairs` with provenance kept: each pair
    yielded as ``(layout net, reference net, details or None)``, where
    ``details`` is ``{"anchored_top_level_pin": <pin>}`` for an automatic
    anchor (issue #2692), ``{"declared_constant_net": <constant>}`` for a
    ``hints.constant_nets`` binding (issue #3014; ``constant_bindings`` is
    ``(constant, layout net, reference net)``), ``{"derived_net_anchor":
    <method>}`` for a connectivity-derived anchor (issue #9146), and ``None``
    marks a pair the request declared by hand."""
    for layout_name, reference_name in same_nets_hints or ():
        yield layout_name, reference_name, None
    for layout_name, reference_name, pin_name in anchored_pins or ():
        yield layout_name, reference_name, {"anchored_top_level_pin": pin_name}
    for constant, layout_name, reference_name in constant_bindings or ():
        yield layout_name, reference_name, {"declared_constant_net": constant}
    for layout_name, reference_name in derived_pairs or ():
        yield (
            layout_name,
            reference_name,
            {"derived_net_anchor": DERIVED_NET_ANCHOR_METHOD},
        )


def _same_nets_rejection_description(
    provenance: dict[str, str] | None, refused_after_pairing: bool
) -> str:
    """The ``hints.rejected`` description for one refused
    ``same_nets(..., must_match=True)`` assertion.

    Issue #1484 distinguishes the two ways an assertion is refused. A pair the
    comparer associated and then flagged (a both-sided ``net_mismatch``) is
    refused *because the two nets are not topologically identical* -- the real
    difference is reported elsewhere in the same ``mismatches[]``, and no hint
    can paper over it. Saying so is the difference between an actionable report
    and a caller re-declaring the hint expecting a different answer.

    Issue #2692 adds the second axis: whether the assertion was the request's
    own ``hints.same_nets`` entry or an automatic top-level-pin anchor. An
    anchor's refusal is not a malformed request -- it is the finding the
    anchoring exists to produce (typically a permuted boundary bus) -- so it
    names the pin and points at the option rather than at the hint.

    Issue #9146 adds the connectivity-derived anchor, which points at
    ``options.derive_net_anchors`` the same way and keeps the two refusal
    shapes above.

    An anchor's text is written for a pin whose two sides disagree about
    what it is wired to. The anchor of a pin that is *open* on the layout
    side is refused too, and that pin's entry is re-worded after the compare
    (:func:`_mark_open_pin_anchor_refusals`, issue #9928): the refusal is
    then a consequence of the open pin, which its ``pin.open`` entry
    diagnoses, and the permuted-bus text and its advice to switch anchoring
    off would point away from the defect.
    """
    if provenance is None:
        if refused_after_pairing:
            return (
                "hints.same_nets declared this pairing, but the comparer "
                "associated the two nets and found them not identical "
                "topologically -- the underlying structural difference is "
                "reported separately in this same mismatches[]; a "
                "hints.same_nets entry cannot resolve it (see "
                'docs/cli/lvs.md, "hints.rejected")'
            )
        return (
            "hints.same_nets declared this pairing, but the comparer "
            "did not confirm it as a topological match"
        )
    if "derived_net_anchor" in provenance:
        if refused_after_pairing:
            return (
                "options.derive_net_anchors derived this pairing from "
                "connectivity, but the comparer associated the two nets and "
                "found them not identical topologically -- the underlying "
                "structural difference is reported separately in this same "
                "mismatches[]; the derived anchors cannot resolve it (see "
                'docs/cli/lvs.md, "Derived net anchors")'
            )
        return (
            "options.derive_net_anchors derived this pairing from "
            "connectivity, but the comparer did not confirm it as a "
            'topological match (see docs/cli/lvs.md, "Derived net anchors")'
        )
    if "declared_constant_net" in provenance:
        return (
            f"hints.constant_nets declared this layout net as the node that "
            f"carries the reference constant '{provenance['declared_constant_net']}'"
            ", and the comparer did not confirm that pairing. The layout net "
            "is wired differently from the reference constant (a swapped or "
            "mis-tied constant is the ordinary cause) -- the underlying "
            "structural difference is reported separately in this same "
            'mismatches[] (see docs/cli/lvs.md, "hints.constant_nets")'
        )
    pin_name = provenance["anchored_top_level_pin"]
    return (
        f"top-level pin '{pin_name}' is declared on both sides, so "
        "options.anchor_top_level_pins asserted that its layout net and its "
        "reference net are the same node -- and the comparer did not confirm "
        "that pairing. The two sides disagree about what this boundary pin is "
        "wired to (a permuted bus on a black-box macro is the ordinary cause: "
        "every bit wired straight through is topologically interchangeable "
        "with its neighbours, so only the pin names can tell them apart). Set "
        "options.anchor_top_level_pins: false to compare on topology alone "
        '(see docs/cli/lvs.md, "Top-level pin anchoring")'
    )


def _open_pin_anchor_rejection_description(pin_name: str) -> str:
    """The ``hints.rejected`` description for the refused anchor of a
    top-level pin that is open on the layout side (issue #9928). The
    ``pin.open`` entry for the same pin in the same ``mismatches[]`` is the
    diagnosis, so this one names the open pin as the reason the pairing
    could not be confirmed, blames no permuted bus and does not point at
    switching anchoring off: on a large regular array that is the compare
    which reaches no verdict, and it would not wire the pin anyway."""
    return (
        f"top-level pin '{pin_name}' is declared on both sides, so "
        "options.anchor_top_level_pins asserted that its layout net and its "
        "reference net are the same node -- and the comparer could not "
        "confirm that pairing because the layout pin is open: its layout net "
        "touches no device terminal and no subcircuit pin. The pin.open "
        "entry for this pin in the same mismatches[] is the diagnosis (a cut "
        "in the pin's top-level wire is the ordinary cause); the refusal "
        "follows from the open pin, and switching anchoring off would not "
        'wire it (see docs/cli/lvs.md, "pin.open")'
    )


def _mark_open_pin_anchor_refusals(
    mismatches: Sequence[dict[str, Any]],
    open_pin_findings: Sequence[dict[str, Any]],
) -> None:
    """Issue #9928: mark in place, in ``mismatches``, every refused
    automatic top-level-pin anchor whose pin an entry of
    ``open_pin_findings`` -- the ``pin.open`` entries
    :func:`~klayout_tools.lvs_pin_interface._open_top_level_pin_findings`
    returned for the same compare -- names as open.

    The refusal is classified here before the compared circuits are read
    for open pins, so it is built with the permuted-bus text; a marked
    entry gains ``details.pin_open: true`` and the
    :func:`_open_pin_anchor_rejection_description` text, so a reader can
    tell an open pin from a swapped one from the report. Pin names pair by
    their upper-cased spelling, the one an anchor carries (``pin.open``
    spells the pin as the reference does). An anchor refused for any other
    reason, a hand-written refusal (``details`` is ``null``) and a derived
    anchor's refusal are left exactly as built, as is everything when no
    pin is open."""
    open_pins = {str(entry["details"]["pin"]).upper() for entry in open_pin_findings}
    for entry in mismatches:
        details = entry.get("details")
        if (
            not open_pins
            or entry["category"] != CATEGORY_HINTS_REJECTED
            or not isinstance(details, dict)
            or details.get("anchored_top_level_pin") not in open_pins
        ):
            continue
        details["pin_open"] = True
        entry["description"] = _open_pin_anchor_rejection_description(
            details["anchored_top_level_pin"]
        )


def _same_nets_rejections(
    logger: Any,
    hint_outcomes: _SameNetsHintOutcomes,
    same_nets_hints: Sequence[tuple[str, str]] | None,
    anchored_pins: Sequence[tuple[str, str, str]] | None,
    constant_bindings: Sequence[tuple[str, str, str]] | None = None,
    derived_pairs: Sequence[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """One ``hints.rejected`` entry per ``same_nets(..., must_match=True)``
    assertion the comparer did not confirm (issue #499 / #1484 / #2692).

    Detected structurally (declared pair vs. the comparer's own pairing
    events, both keyed by the top circuit's ``top_scope`` -- see
    :func:`_same_nets_hint_outcomes`), never by parsing the comparer's own
    ``log_entry`` text: that field's contract (``docs/cli/lvs.md``,
    ``mismatches[].description``) requires a curated description, never raw
    ``NetlistComparer`` log text.

    An automatically anchored pin's refusal (issue #2692) carries
    ``details.anchored_top_level_pin`` naming the pin, a refused
    ``hints.constant_nets`` binding (issue #3014) carries
    ``details.declared_constant_net`` naming the constant, and a refused
    connectivity-derived anchor (issue #9146) carries
    ``details.derived_net_anchor`` naming the method, so a reader can always
    tell each apart from a hand-written ``hints.same_nets`` refusal (whose
    ``details`` stays ``null``, exactly as before this distinction existed).
    """

    net_ids = getattr(logger, "net_ids", None)
    top_scope = getattr(logger, "top_scope", None)
    entries: list[dict[str, Any]] = []
    for layout_name, reference_name, provenance in _same_nets_assertions(
        same_nets_hints, anchored_pins, constant_bindings, derived_pairs
    ):
        declared_pair = ((top_scope, layout_name), (top_scope, reference_name))
        if declared_pair in hint_outcomes.confirmed:
            continue
        entries.append(
            _mismatch(
                CATEGORY_HINTS_REJECTED,
                "error",
                _same_nets_rejection_description(
                    provenance, declared_pair in hint_outcomes.refused_after_pairing
                ),
                "both",
                net={
                    "layout": layout_name,
                    "layout_id": lookup(
                        net_ids,
                        "layout",
                        None if top_scope is None else (top_scope, layout_name),
                    ),
                    # Issue #9342: the hint names nets, it hands over no net
                    # object to read terminals off -- null, never omitted.
                    "layout_structural_id": None,
                    "reference": reference_name,
                    "reference_id": lookup(
                        net_ids,
                        "reference",
                        None if top_scope is None else (top_scope, reference_name),
                    ),
                    "reference_structural_id": None,
                    # Issue #9810: nor does it name a circuit or a drawn
                    # shape -- the same four nulls every name-only net has.
                    **NULL_NET_ANCHORS,
                },
                details=provenance,
            )
        )
    return entries


class _SameNetsHintOutcomes(NamedTuple):
    """How the comparer answered each declared ``hints.same_nets`` assertion,
    in :data:`_NetKey` pair terms (issue #499 / issue #1484).

    ``confirmed`` -- the comparer paired the two nets cleanly
    (``match_nets``/``match_ambiguous_nets``). The assertion was honored;
    nothing is reported.

    ``refused_after_pairing`` -- the comparer associated the declared pair but
    reported it as a **both-sided** ``net_mismatch``. Empirically (KLayout
    0.30.x) that is exactly the shape a *refused* ``same_nets(...,
    must_match=True)`` assertion takes: ``NetlistComparer`` logs "Nets A vs. B
    are paired explicitly, but are not identical topologically" and emits the
    pair as a net mismatch. It is still a ``hints.rejected`` finding -- but the
    same event *also* drives :func:`_classify_net_mismatches`'s ``topology``
    "nets were paired despite a name/identity conflict" entry, so reporting
    both would describe one comparer event twice and make declaring the hint
    strictly worse than not declaring it (issue #1484). The narrower,
    caller-attributed ``hints.rejected`` entry wins; the ``topology``
    duplicate is suppressed.
    """

    confirmed: frozenset[tuple[_NetKey, _NetKey]]
    refused_after_pairing: frozenset[tuple[_NetKey, _NetKey]]


def _same_nets_hint_outcomes(
    logger: Any,
    same_nets_hints: list[tuple[str, str]] | None,
) -> _SameNetsHintOutcomes:
    """Classify each declared ``hints.same_nets`` pair -- see
    :class:`_SameNetsHintOutcomes`.

    Both buckets are empty when the top circuit pair was never compared
    (``top_scope is None``), so every declared pair is then reported
    ``hints.rejected`` with the generic description, exactly as before.
    """
    top_scope = getattr(logger, "top_scope", None)
    if top_scope is None:
        return _SameNetsHintOutcomes(frozenset(), frozenset())
    declared = {
        ((top_scope, layout_name), (top_scope, reference_name))
        for layout_name, reference_name in same_nets_hints or ()
    }
    if not declared:
        return _SameNetsHintOutcomes(frozenset(), frozenset())
    matched = set(getattr(logger, "matched_net_keys", None) or ())
    flagged = {
        (key_a, key_b)
        for key_a, key_b in getattr(logger, "net_mismatch_keys", None) or ()
        if key_a is not None and key_b is not None
    }
    confirmed = declared & matched
    return _SameNetsHintOutcomes(
        frozenset(confirmed),
        frozenset((declared & flagged) - confirmed),
    )
