"""``check="butted_enclosed"``: a cut on a butted diffusion is enclosed by its
own implant -- gf180mcu's ``CO.5a``/``CO.5b`` (issue #11309).

``rule_decks/contact.rb`` at open_pdks ``f6eeac7dad``:

    co_5a_ncomp_butted = ncomp.interacting(pcomp).not_overlapping(pcomp)
    co_ncomp_check = contact.interacting(co_5a_ncomp_butted)
    co5a_l1 = co_ncomp_check.enclosed(co_5a_ncomp_butted, 0.1.um, euclidian)

with ``CO.5b`` the same on ``pcomp``, and ``ncomp = comp.and(nplus)``,
``pcomp = comp.and(pplus)`` from ``generic_layers.rb``. A butted pair is
one ``Comp`` split between the two implants: ``interacting`` keeps the
``ncomp`` polygons that reach a ``pcomp`` one and ``not_overlapping`` drops
those sharing area with it, so what remains touches edge to edge. Only whole
``Contact`` polygons touching that region are measured, by euclidian
enclosure; a cut beside the butting edge but on the other implant is the
mirrored rule's to report, and a layout with no butted diffusion has nothing
to measure.

:func:`run_butted_enclosed_rule` is those operations in ``klayout.db`` and
resolves its own layers like the operand checks do
(:mod:`klayout_tools.drc_operand`), since
:class:`~klayout_tools.decks.DerivedLayer` has no third input and the plain
``"enclosed"`` check would measure every cut and add its escape term. The
descriptor, :class:`~klayout_tools.drc_butted_enclosed_spec.ButtedDiffusionSpec`,
is declared apart so that ``DrcRule`` can name its type at runtime.

An absent context layer is an empty region, never a skip: with no ``Comp``,
``Nplus`` or ``Pplus`` there is no butted diffusion, which leaves the rule
nothing to measure and is graded inapplicable. Only an absent cut layer
skips it, like any other rule's missing input.

Split out of :mod:`klayout_tools.drc` to respect its per-file size ratchet.
"""

from __future__ import annotations

from typing import Any

from ._drc_edge_pair_hull import _edge_pair_hull_points
from .drc_butted_enclosed_spec import ButtedDiffusionSpec
from .drc_check_kinds import BUTTED_ENCLOSED
from .drc_edge_band import _foundry_dbu

#: ``DrcRule`` fields that reshape a checked region or its result. The spec
#: alone says what is measured, so setting one is a deck-authoring error
#: rather than something to ignore.
_UNSUPPORTED_FIELDS = (
    "derived_layer",
    "other_derived_layer",
    "layer_selection",
    "other_layer_selection",
    "other_layer_subtract",
    "net_spec",
    "text_exempt",
    "band_spec",
    "butted_spec",
    "extension_spec",
    "via_side_overlap_spec",
    "eol_overlap_spec",
    "opposite_pair_cut_dbu",
    "require_containment",
    "threshold_max_dbu",
)


def spec_of(rule: Any) -> ButtedDiffusionSpec | None:
    """``rule.region_spec`` when it is a :class:`ButtedDiffusionSpec`, else
    ``None`` (the field is shared with the region rules, issue #3587)."""
    spec = rule.region_spec
    return spec if isinstance(spec, ButtedDiffusionSpec) else None


def _reject(rule: Any, problem: str) -> None:
    from .drc import DrcError  # local: `drc` imports this module

    raise DrcError(f"rule '{rule.id}': check '{rule.check}' {problem}")


def validate_butted_enclosed(rule: Any) -> None:
    """Reject a ``"butted_enclosed"`` rule that is malformed or cannot be
    answered as asked. Same "fail loudly with the rule id" contract as
    ``drc._validate_derived_layer``."""
    spec = spec_of(rule)
    if spec is None and rule.check != BUTTED_ENCLOSED:
        return  # not a butted-enclosure rule
    if rule.check != BUTTED_ENCLOSED:
        _reject(rule, "takes no ButtedDiffusionSpec region_spec")
    for name in _UNSUPPORTED_FIELDS:
        if getattr(rule, name):
            _reject(rule, f"rejects {name}")
    if rule.other_layer is not None:
        _reject(rule, "rejects other_layer: the enclosure is the spec's implant")
    if spec is None:
        _reject(rule, "requires a ButtedDiffusionSpec region_spec")


def butted_enclosed_fields(rule: Any, fmt: Any) -> dict[str, Any]:
    """``--list-rules`` JSON for a :class:`ButtedDiffusionSpec`
    ``region_spec``: an object naming its three layers. Empty for a rule
    without one, so no other rule's JSON changes."""
    spec = spec_of(rule)
    if spec is None:
        return {}
    return {
        "butted_diffusion": {
            "diffusion": fmt(spec.diffusion),
            "implant": fmt(spec.implant),
            "other_implant": fmt(spec.other_implant),
        }
    }


def butted_region(cell: Any, layout: Any, spec: ButtedDiffusionSpec) -> Any:
    """The butted ``implant`` polygons under ``cell``: the runset's
    ``ncomp.interacting(pcomp).not_overlapping(pcomp)``."""
    import klayout.db as kdb

    def merged(layer: tuple[int, int]) -> Any:
        index = layout.find_layer(*layer)
        if index is None:
            return kdb.Region()
        return kdb.Region(cell.begin_shapes_rec(index)).merged()

    diffusion = merged(spec.diffusion)
    own = diffusion & merged(spec.implant)
    peer = diffusion & merged(spec.other_implant)
    return own.interacting(peer).not_overlapping(peer)


def run_butted_enclosed_rule(rule: Any, setup: Any, state: Any, record: Any) -> None:
    """Run one ``"butted_enclosed"`` ``rule`` on every top cell, recording
    its violations in ``state``, or record it in ``state.rules_skipped``.

    A rule with no cut on a butted diffusion in any top cell is
    inapplicable (:data:`klayout_tools.drc.INAPPLICABLE_REASON_EMPTY_CHECKED_REGION`).
    ``record`` is ``drc._record_violation``, passed in by the caller.
    """
    import klayout.db as kdb

    validate_butted_enclosed(rule)
    layout = setup.layout
    if layout.find_layer(*rule.layer) is None:
        state.rules_skipped.append(rule.id)  # absent checked layer
        return
    spec = spec_of(rule)
    assert spec is not None  # validated
    distance = _foundry_dbu(rule.threshold_dbu * setup.nominal_dbu_um, layout.dbu)
    label = setup.layer_names.get(rule.layer, f"{rule.layer[0]}/{rule.layer[1]}")
    any_checked = False
    for cell in setup.top_cells:
        butted = butted_region(cell, layout, spec)
        index = layout.find_layer(*rule.layer)
        checked = kdb.Region(cell.begin_shapes_rec(index)).merged().interacting(butted)
        if checked.is_empty():
            continue
        any_checked = True
        pairs = checked.enclosed_check(butted, distance, metrics=kdb.Metrics.Euclidian)
        for pair in pairs.each():
            record(state, rule, label, cell, pair.bbox(), _edge_pair_hull_points(pair))
    if any_checked:
        state.rules_checked.append(rule.id)
    else:
        state.rules_skipped.append(rule.id)
        state.empty_checked_region_ids.add(rule.id)
