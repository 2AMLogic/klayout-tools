"""``DrcRule.via_side_overlap_spec``: a conductor's enclosure of a cut,
conditional on the cut's adjacent edges -- gf180mcu's ``Vn.3d``/``Vn.4c``
(issue #10348).

Split out of :mod:`klayout_tools.drc` to respect its per-file size ratchet,
and following :mod:`klayout_tools.drc_text_exempt` (#5442) in keeping the
deck-owned descriptor (:class:`ViaSideOverlapSpec`) beside its evaluation.

``rule_decks/via.rb``'s ``via_rule_3d`` (``Vn.3d``, the metal below the cut)
and ``via_rule_4c`` (``Vn.4c``, the metal above it) are one statement at
open_pdks ``f6eeac7dad``:

    If metalN overlap viaN by < 0.04um on one side, adjacent metalN edges
    overlap. : 0.06µm

A cut edge that the conductor overlaps by less than
:attr:`ViaSideOverlapSpec.trigger_dbu` puts a floor of
:attr:`~klayout_tools.decks.DrcRule.threshold_dbu` on the cut edges adjacent
to it. Two *adjacent* cut edges that both trigger are a violation outright;
two *opposite* triggering edges are legal, and so is a cut with no
triggering edge, whatever the metal's width. A cut edge with no facing
conductor edge triggers nothing: its escape is the plain ``enclosing`` rule's
to report. No metal-width predicate is involved, which is what sets these two
ids apart from the narrow-line ``Vn.3c``/``Vn.4b``.

:func:`run_via_side_overlap` is the runset's own four edge operations and
reports its markers as the runset's ``l1.or(l2)`` does: one per polygon of
that boolean OR, unmerged, so a violation count here is the native deck's.
The OR joins some side-sharing polygons and leaves others apart -- a cut
whose triggering corner marks the whole cut and whose adjacent side falls
short of the minimum is two markers, the cut and the strip -- so
``drc._check_rule_on_cell`` records this rule's term without the strict
merge every other polygon term gets. gf180mcu's ``CO.6b`` (issue #11309) is
the statement on a contact, written with ``.polygons(0.001.um)``: that
argument enlarges each marker by one database unit, the strip reaches the
cut and the OR makes one marker of them. :class:`ViaSideOverlapSpec` carries
that enlargement; without it the via rules keep ``.polygons``.

sky130's ``"enclosing_adjacent"`` (the ``via.5a`` family,
:func:`_run_enclosing_adjacent_check`, #3316) is the special case with both
thresholds equal and whole-cut markers; it cannot hold two thresholds, and
reusing it with either value misses the mixed-margin cases or over-reports
them. It is evaluated here too, beside the rule it is the special case of,
and ``drc._run_check`` still dispatches it under the same name through
``drc``'s import -- which is what the ``decks/sky130.py`` comments still
point at: that module's bytes are the sky130 deck identity
(``decks.deck_content_hash``), so they are not edited for a pointer.

The first operation is a facing-edge check, the primitive issue #9785 found
expensive on dense routing, so it runs on
:func:`~klayout_tools.drc_enclosing_reduction.enclosing_operands` whenever
:func:`~klayout_tools.drc_enclosing_reduction.reduction_pays` says that is
the faster route. The reduction drops whole polygons that cannot take part
in a pair, so the triggering edges are the same on either route.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .drc_edge_band import _foundry_dbu
from .drc_enclosing_reduction import enclosing_operands, reduction_pays

#: The check kind this module evaluates.
CHECK = "via_side_overlap"

#: The runset's adjacency tolerance: ``via_rule_3d``/``via_rule_4c`` extend
#: each triggering edge inside the cut by this much (``extended_in(0.002.um)``)
#: and take a width of it (``width(0.002.um, angle_limit(135))``) to find
#: where two triggering edges meet.
CORNER_TOLERANCE_UM = 0.002

#: ``angle_limit(135)``: two edges forming an angle of this much or more are
#: not a meeting pair, so a right-angle corner is one and a straight
#: continuation is not.
_MEETING_ANGLE_DEG = 135


@dataclass(frozen=True)
class ViaSideOverlapSpec:
    """Deck-owned inputs for a :class:`~klayout_tools.decks.DrcRule` whose
    ``check`` is ``"via_side_overlap"``.

    A cut edge that ``layer`` (the conductor) overlaps by less than
    ``trigger_dbu`` -- in database units of the deck's own nominal dbu, like
    :attr:`~klayout_tools.decks.DrcRule.threshold_dbu` -- requires
    ``threshold_dbu`` on the cut edges adjacent to it.

    ``marker_enlarge_um`` grows each marker polygon by that many micrometres
    before the two terms are joined, a real distance rescaled against the
    layout's own dbu like :attr:`~klayout_tools.decks.DerivedLayer.sized_by_um`.
    gf180mcu's ``CO.6b`` writes the ``Vn.3d`` statement with
    ``.polygons(0.001.um)``, which the runset applies as a one-database-unit
    enlargement (issue #11309): a strip then reaches the cut it sits against
    and the OR joins them into one marker where ``Vn.3d`` reports two.
    ``0.0`` (the default, every via rule) keeps ``.polygons`` as it is.

    An invalid descriptor raises :class:`ValueError` at construction; how it
    combines with its rule is :func:`validate_via_side_overlap`'s to check.
    """

    trigger_dbu: int
    marker_enlarge_um: float = 0.0

    def __post_init__(self) -> None:
        if self.trigger_dbu <= 0:
            raise ValueError("trigger_dbu must be positive")
        if self.marker_enlarge_um < 0:
            raise ValueError("marker_enlarge_um must not be negative")


def validate_via_side_overlap(rule: Any) -> None:
    """Reject a :class:`~klayout_tools.decks.DrcRule` whose
    ``via_side_overlap_spec`` cannot be applied. Same "fail loudly with the
    rule id" contract as ``drc._validate_derived_layer``, and likewise called
    before any layer-presence shortcut, so a bad declaration fails even on a
    stream that lacks the rule's layers. Also covers
    ``opposite_pair_cut_dbu``, this module's other rule field."""
    validate_opposite_pair(rule)
    spec = rule.via_side_overlap_spec
    if spec is None and rule.check != CHECK:
        return
    from .drc import DrcError  # local: `drc` imports this module

    if spec is None:
        raise DrcError(
            f"rule '{rule.id}': check '{CHECK}' requires via_side_overlap_spec"
        )
    if rule.check != CHECK:
        raise DrcError(
            f"rule '{rule.id}': via_side_overlap_spec is only valid on "
            f"'{CHECK}' checks, not '{rule.check}'"
        )
    if rule.other_layer is None:
        raise DrcError(f"rule '{rule.id}': via_side_overlap_spec requires other_layer")
    if spec.trigger_dbu >= rule.threshold_dbu:
        raise DrcError(
            f"rule '{rule.id}': via_side_overlap_spec trigger_dbu must be below "
            "threshold_dbu"
        )


def via_side_overlap_fields(rule: Any, nominal_dbu_um: float) -> dict[str, Any]:
    """``--list-rules`` JSON for ``rule.via_side_overlap_spec``: a
    ``via_side_overlap`` object naming the trigger distance in um, plus the
    marker enlargement when the spec sets one. Empty for a rule without one,
    so no other rule's JSON changes."""
    spec = rule.via_side_overlap_spec
    if spec is None:
        return {}
    fields: dict[str, Any] = {"trigger_um": round(spec.trigger_dbu * nominal_dbu_um, 9)}
    if spec.marker_enlarge_um:
        fields["marker_enlarge_um"] = spec.marker_enlarge_um
    return {CHECK: fields}


def validate_opposite_pair(rule: Any) -> None:
    """Reject an ``opposite_pair_cut_dbu`` that cannot be applied, with the
    same "fail loudly with the rule id" contract as
    :func:`validate_via_side_overlap`."""
    cut = rule.opposite_pair_cut_dbu
    if cut is None:
        return
    from .drc import DrcError  # local: `drc` imports this module

    if rule.check != "enclosing_adjacent" or cut <= 0:
        raise DrcError(
            f"rule '{rule.id}': opposite_pair_cut_dbu must be positive and is "
            "only valid on 'enclosing_adjacent' checks"
        )


def _run_enclosing_adjacent_check(
    region: Any, other_region: Any, rule: Any, dbu_scale: float
) -> tuple[Any, Any]:
    """``check="enclosing_adjacent"``: sky130's two-adjacent-edges enclosure
    rules (``via.5a``, ``m2.5``, ``via2.5``, ``via3.5``, #3316).

    Mirrors ``sky130A_mr.drc``: the cut edges whose enclosure is below ``d``
    (``rule.threshold_dbu``, scaled by ``dbu_scale`` to the layout's unit)
    (``enclosing_check(...).second_edges``) are tested for a *corner* --
    two short edges meeting at an angle under 100 degrees -- and every cut
    touching such a corner is a violation. So a cut passes when its short
    sides (< ``d``) are at most one side or two opposite sides; it fails
    when two adjacent sides are both short. A cut with no facing edge at
    all yields no edge pair and is not reported here (the sibling
    ``enclosing`` rule already reports an escape).

    With ``rule.opposite_pair_cut_dbu`` (the cut side) the verdict is ``sky130.lydrc``'s
    ``licon.7`` instead: a cut passes only when the edge parts *not* short
    still face each other across the cut somewhere (``projection``). The two
    forms agree while each side's margin is constant. A conductor that steps
    along a side separates them either way, so neither substitutes for the
    other. Only cuts with a short edge are candidates: the source also reports
    an off-size cut with ample margins, or none of this conductor under it,
    which is the size rule's finding rather than an enclosure one. An off-size
    cut with a short edge is reported as the source reports it, since sides
    farther apart than the cut side never pair.

    Returns ``(empty EdgePairs, cuts)``: one polygon per offending cut
    (reported through ``run_drc``'s polygon-term path), not one entry per
    corner, which is the official deck's per-cut counting.
    """
    import klayout.db as kdb

    d = round(rule.threshold_dbu * dbu_scale)
    short_edges = region.enclosing_check(
        other_region, d, metrics=kdb.Metrics.Projection
    ).second_edges()
    if rule.opposite_pair_cut_dbu is not None:
        # `width(cut + 1.dbu, projection)`: far enough to pair a cut's own
        # opposite edges, too near to reach a legally spaced neighbour's.
        clear_pairs = (other_region.edges() - short_edges).width_check(
            round(rule.opposite_pair_cut_dbu * dbu_scale) + 1,
            metrics=kdb.Metrics.Projection,
        )
        candidates = other_region.interacting(short_edges)
        return kdb.EdgePairs(), candidates.not_interacting(clear_pairs.polygons())
    corners = short_edges.width_check(
        1, metrics=kdb.Metrics.Euclidian, ignore_angle=100
    )
    bad_cuts = other_region.interacting(corners.polygons(1))
    return kdb.EdgePairs(), bad_cuts


def run_via_side_overlap(
    setup: Any, rule: Any, region: Any, other_region: Any
) -> tuple[Any, Any]:
    """``(edge_pairs, markers)`` for ``rule`` on one top ``cell``.

    The same shape ``drc._run_check`` returns, so ``_check_rule_on_cell``
    reports the rule like any other: no edge pairs, and the markers as
    polygons -- one per polygon of the runset's ``l1.or(l2)``, the boolean
    OR and not a concatenation, which joins where the runset's does.
    ``region`` is the conductor and ``other_region`` the cut, exactly as the
    rest of the engine resolved them for the rule.
    """
    import klayout.db as kdb

    spec = rule.via_side_overlap_spec
    dbu = setup.layout.dbu
    trigger = _foundry_dbu(spec.trigger_dbu * setup.nominal_dbu_um, dbu)
    minimum = _foundry_dbu(rule.threshold_dbu * setup.nominal_dbu_um, dbu)
    # A database unit coarser than the tolerance still has adjacent edges
    # meeting within one unit.
    tolerance = max(1, _foundry_dbu(CORNER_TOLERANCE_UM, dbu))
    conductor = region.merged()
    cut = other_region.merged()
    cut_edges = cut.edges()

    operands = (conductor, cut)
    if reduction_pays(conductor, cut, trigger):
        operands = enclosing_operands(conductor, cut, trigger)
    facing = operands[0].enclosing_check(
        operands[1], trigger, metrics=kdb.Metrics.Projection
    )

    triggering = cut_edges.not_outside(facing.edges())
    inside = triggering.extended_in(tolerance)
    adjacent = cut_edges.interacting(inside).not_(triggering)
    # `.polygons(0.001.um)`: the runset's argument is an enlargement in the
    # layout's database units, which `polygons` without one does not apply.
    enlarge = _foundry_dbu(spec.marker_enlarge_um, dbu)
    meeting = triggering.width_check(
        tolerance, ignore_angle=_MEETING_ANGLE_DEG
    ).polygons(enlarge)
    markers = adjacent.enclosed_check(
        conductor.edges(), minimum, metrics=kdb.Metrics.Projection
    ).polygons(enlarge)
    return kdb.EdgePairs(), markers | cut.interacting(meeting)
