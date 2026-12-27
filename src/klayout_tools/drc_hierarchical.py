"""Opt-in hierarchical execution for the curated engine's slow spacing rules
(issue #11248).

The curated engine checks every rule against the whole layout flattened per
top cell (``docs/cli/drc.md``, "Limitation: whole-layout, flattened"), so a
rule's cost scales with the geometry on its layer, not with the hierarchy.
On a large hierarchical macro the plain spacing rules are the slowest steps
of the run: ``poly.space.1``, ``li1.space.1`` and ``met1.space.1`` each ran
for minutes on the layout reported in #11242, and ``li1.space.1`` alone took
about 30 s on ``user_proj_example.gds`` on one thread ("Cost on dense ``li1``").

``klt drc --hierarchical`` (request field ``hierarchical``) evaluates the
rules in :data:`HIERARCHICAL_RULE_IDS` over a **deep** region instead: one
built by :func:`deep_region` from a ``RecursiveShapeIterator`` on a
``DeepShapeStore`` is checked by KLayout's hierarchical processor, which
checks each cell once and resolves the interactions between instances, so
cost follows the hierarchy. The edge pairs come back in top-cell
coordinates and are recorded exactly as the flat path records them.

**Why it is opt-in.** The two paths agree on the verdict -- whether the
rule reports anything at all -- but not on the edge-pair count (#8312; see
"Hierarchical execution" in ``docs/cli/drc.md``): one flat edge pair can
come back as overlapping pieces from the cell contexts it spans, so a
hierarchical report's ``violation_count`` is not comparable with a flat
one. The report names the rules that ran hierarchically (``hierarchical``)
and ``--check --rerun`` replays the mode.

:func:`is_hierarchical_rule` is the single gate: a registered id whose
definition is still the plain single-layer ``space`` check the path was
validated on -- no derived or second layer, no selection, no text exemption
and none of the special specs, since the deep region build covers only the
raw drawn layer. A rule that fails the gate runs flat under the flag and is
absent from ``hierarchical.rules``.

The store is created per rule by :func:`new_store`, single-threaded so the
edge pairs are reproducible (``--check --rerun`` diffs them), and must outlive
the deep region and every edge pair derived from it: the rule's evaluation
keeps it on the run's setup until the last top cell is recorded.
"""

from __future__ import annotations

from typing import Any

#: The curated SKY130 rules ``--hierarchical`` evaluates through the deep
#: path: the three plain spacing rules that dominated the run reported in
#: #11242. Each is a ``check="space"`` rule on one drawn layer.
HIERARCHICAL_RULE_IDS = frozenset({"poly.space.1", "li1.space.1", "met1.space.1"})


def is_hierarchical_rule(rule: Any) -> bool:
    """Whether ``rule`` may take the hierarchical path: a registered id
    (:data:`HIERARCHICAL_RULE_IDS`) whose definition is still the plain
    single-layer ``space`` check. Every other shape of rule -- a derived
    region, a second layer, a selection, a text exemption, a special spec or
    an upper-bound term -- is read from the flat region and never routed
    here."""
    if rule.id not in HIERARCHICAL_RULE_IDS:
        return False
    return (
        rule.check == "space"
        and rule.derived_layer is None
        and rule.other_layer is None
        and rule.other_derived_layer is None
        and rule.layer_selection is None
        and rule.other_layer_selection is None
        and rule.text_exempt is None
        and rule.region_spec is None
        and rule.net_spec is None
        and rule.extension_spec is None
        and rule.band_spec is None
        and rule.butted_spec is None
        and rule.via_side_overlap_spec is None
        and rule.threshold_max_dbu is None
        and not rule.require_containment
    )


def new_store() -> Any:
    """A fresh single-threaded ``kdb.DeepShapeStore``, the heap the deep
    regions and edge pairs of one rule's evaluation live in."""
    import klayout.db as kdb

    store = kdb.DeepShapeStore()
    store.threads = 1
    return store


def deep_region(cell: Any, layer_index: int, store: Any) -> Any:
    """A deep ``kdb.Region`` over ``layer_index`` below ``cell``: the same
    recursive iterator the flat path flattens, kept hierarchical on
    ``store`` so KLayout's checks resolve it per cell."""
    import klayout.db as kdb

    return kdb.Region(
        kdb.RecursiveShapeIterator(cell.layout(), cell, layer_index), store
    )


def hierarchical_block(enabled: bool, rules: set[str]) -> dict[str, Any]:
    """The report's additive ``hierarchical`` block (issue #11248): the
    sorted ids of the rules that ran through the deep path. Empty for a
    default run, so its report is byte-identical to before the flag."""
    if not enabled:
        return {}
    return {"hierarchical": {"rules": sorted(rules)}}
