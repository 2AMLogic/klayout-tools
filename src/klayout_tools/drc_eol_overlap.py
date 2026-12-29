"""``DrcRule.eol_overlap_spec``: a conductor's overlap of a cut at the end of
a narrow line -- gf180mcu's ``CO.6a`` (issue #11309).

Split out of :mod:`klayout_tools.drc` to respect its per-file size ratchet,
following :mod:`klayout_tools.drc_via_side_overlap` (#10348), whose
``Vn.3d``/``Vn.4c`` are the same cut's sides at any metal width.

``rule_decks/contact.rb`` at open_pdks ``f6eeac7dad``:

    cont_6a_cond = metal1.width(0.34.um + 1.dbu).with_length(0.24.um, nil, both)
    edge1 = cont_6a_cond.first_edges
    edge2 = cont_6a_cond.second_edges

    cont_6a_eol = metal1.edges.with_length(nil, 0.34.um)
                       .interacting(edge1).interacting(edge2)
                       .not(edge1).not(edge2)

    cont_6a_l1 = contact.edges.enclosed(cont_6a_eol, 0.06.um, projection)

The first two lines find a narrow line: two facing conductor edges at most
0.34 um apart, each at least 0.24 um long. The next two find its ends: a
conductor edge shorter than 0.34 um that joins one edge of each orientation
and is neither of them. The last reports every cut edge an end overlaps by
less than 0.06 um, by projection. A cut side faces no end, so its margin is
``CO.6``'s and ``CO.6b``'s to measure, never this rule's.

:func:`run` is the runset's own edge operations in
``klayout.db``, and its markers are the runset's edge pairs, one per cut
edge that falls short. The exclusive bounds are the runset's: a line more
than 0.34 um wide has no pair, and a line whose end edge is itself 0.34 um
long or more has no end edge. Like ``CO.6`` here, the conductor is its
drawn layer alone (the runset reads Metal1 dummy, 34/4, as well), and
unlike ``CO.6b`` there is no ``SramCore`` exclusion.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .drc_edge_band import _foundry_dbu

#: The check kind this module evaluates.
CHECK = "eol_overlap"


@dataclass(frozen=True)
class EolOverlapSpec:
    """Deck-owned inputs for a :class:`~klayout_tools.decks.DrcRule` whose
    ``check`` is ``"eol_overlap"``.

    The conductor (``DrcRule.layer``) is a narrow line where two facing
    edges are at most ``narrow_width_dbu`` apart and both at least
    ``side_length_dbu`` long. An edge of the conductor shorter than
    ``eol_length_dbu`` that joins such a pair is a line end, and every cut
    edge (``other_layer``) it overlaps by less than
    :attr:`~klayout_tools.decks.DrcRule.threshold_dbu` is a violation. The
    three are in database units of the deck's own nominal dbu, like
    ``threshold_dbu``. An invalid descriptor raises :class:`ValueError` at
    construction; how it combines with its rule is
    :func:`validate`'s to check.
    """

    narrow_width_dbu: int
    side_length_dbu: int
    eol_length_dbu: int

    def __post_init__(self) -> None:
        for name in ("narrow_width_dbu", "side_length_dbu", "eol_length_dbu"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")


def validate(rule: Any) -> None:
    """Reject a :class:`~klayout_tools.decks.DrcRule` whose
    ``eol_overlap_spec`` cannot be applied. Same "fail loudly with the rule
    id" contract as ``drc._validate_derived_layer``, and likewise called
    before any layer-presence shortcut."""
    spec = rule.eol_overlap_spec
    if spec is None and rule.check != CHECK:
        return
    from .drc import DrcError  # local: `drc` imports this module

    if spec is None:
        raise DrcError(f"rule '{rule.id}': check '{CHECK}' requires eol_overlap_spec")
    if rule.check != CHECK:
        raise DrcError(
            f"rule '{rule.id}': eol_overlap_spec is only valid on "
            f"'{CHECK}' checks, not '{rule.check}'"
        )
    if rule.other_layer is None:
        raise DrcError(f"rule '{rule.id}': eol_overlap_spec requires other_layer")


def eol_overlap_fields(rule: Any, nominal_dbu_um: float) -> dict[str, Any]:
    """``--list-rules`` JSON for ``rule.eol_overlap_spec``: an
    ``eol_overlap`` object naming the three lengths in um. Empty for a rule
    without one, so no other rule's JSON changes."""
    spec = rule.eol_overlap_spec
    if spec is None:
        return {}
    return {
        CHECK: {
            "narrow_width_um": round(spec.narrow_width_dbu * nominal_dbu_um, 9),
            "side_length_um": round(spec.side_length_dbu * nominal_dbu_um, 9),
            "eol_length_um": round(spec.eol_length_dbu * nominal_dbu_um, 9),
        }
    }


def run(setup: Any, rule: Any, region: Any, other_region: Any) -> tuple[Any, None]:
    """``(edge_pairs, None)`` for ``rule`` on one top cell's operands.

    The same shape ``drc._run_check`` returns, so ``_check_rule_on_cell``
    reports each edge pair like any other rule's. ``region`` is the
    conductor and ``other_region`` the cut, as the engine resolved them.
    """
    import klayout.db as kdb

    spec = rule.eol_overlap_spec
    layout_dbu = setup.layout.dbu

    def foundry(dbu: int) -> int:
        return _foundry_dbu(dbu * setup.nominal_dbu_um, layout_dbu)

    conductor = region.merged()
    # `width(0.34.um + 1.dbu)`: the check reports what is *less than* its
    # distance, so one database unit makes it "at most" on the layout's grid.
    narrow = conductor.width_check(foundry(spec.narrow_width_dbu) + 1).with_length_both(
        foundry(spec.side_length_dbu), None, False
    )
    sides = (narrow.first_edges(), narrow.second_edges())
    # Three arguments: the two-argument overload is "exactly this length".
    ends = conductor.edges().with_length(None, foundry(spec.eol_length_dbu), False)
    for side in sides:
        ends = ends.interacting(side)
    for side in sides:
        ends = ends.not_(side)
    return (
        other_region.merged()
        .edges()
        .enclosed_check(
            ends, foundry(rule.threshold_dbu), metrics=kdb.Metrics.Projection
        ),
        None,
    )
