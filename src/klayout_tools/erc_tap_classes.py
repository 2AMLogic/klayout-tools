"""Tap-class disclosure for the ``ties[]`` of ``klt erc`` that rest on
``tap_is_dedicated`` (issue #10122).

Its own module, following :mod:`klayout_tools.erc_tie_anchor` and
:mod:`klayout_tools.erc_well_regions`, because :mod:`klayout_tools.erc_ties`
sits at the repo's file-size limit.

``tap_is_dedicated`` says the ``tap_layer`` is tap-only, and for a bare
dedicated tie that assertion is the whole basis of its ``erc.missing_tie``
verdict: :func:`~klayout_tools.erc_ties._tie_findings` passes a well as soon
as *any* polygon of the layer inside it reaches the declared ``net``, without
asking what sits under that polygon. The assertion is trusted unchecked. A
PDK that draws **one** tap layer for both tap classes and tells them apart by
implant is tap-only but not single-class, so a foreign-class tap that overlaps
a well satisfies a dedicated tie pointed at the foreign tap's rail: no
``erc.missing_tie``, the tie listed in ``erc_coverage.checked``,
``erc_status: "clean"`` -- and the well's own class was never tied at all.

:func:`_tap_class_coverage` is the missing word. It is an additive,
non-gating ``erc_coverage.tap_class_coverage`` list with one entry per
checked well whose own tap sites carry evidence of more than one tap class.
It emits no finding, moves no skip and changes no ``erc_status``; its
docstring states the evidence and, just as precisely, what is deliberately
*not* inferred.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._layout import region as _region
from .coverage import work_id
from .erc_ties import _declared_same_net_pairs, _same_net_group_ids

#: The stable ``erc_coverage.tap_class_coverage[].reason`` for a well whose
#: tap sites reach two or more declared ``nets[]`` entries that are not
#: ``same_net_as`` aliases of one another. On a genuinely single-class tap
#: layer every tap in a well lands on the one rail that well is tied to, so
#: two rails in one well mean two tap classes -- or a short through the well;
#: either way the dedicated assertion did not hold here.
REASON_DISTINCT_NETS = "distinct_nets"

#: ... for a well whose tap sites overlap two or more *known* tap classes
#: (``_known_tap_classes``) with positive area.
REASON_DISTINCT_TAP_CLASSES = "distinct_tap_classes"

#: ... for a well whose tap sites overlap the class the extraction deck says
#: is foreign inside a well of this kind: p+ diffusion inside the deck's own
#: n-well (an ordinary PMOS body, never a well tie), or n+ outside it. Fires
#: with the intended class absent -- the well the issue reports holds no tap
#: of its own class at all, which is exactly the defect.
REASON_FOREIGN_TAP_CLASS = "foreign_tap_class"


def _relies_on_dedicated_tap(tie: dict[str, Any]) -> bool:
    """Whether a *checked* tie's verdict rests on ``tap_is_dedicated``
    alone: the spec affirmed it, and no declared narrowing removed anything
    from the drawn ``tap_layer`` inside the well (``tap_narrowed``). A tie
    that narrows to its class is graded on that narrowing, not on the
    assertion, and is not this disclosure's subject.
    """
    return bool(tie["tap_is_dedicated"]) and not tie["tap_narrowed"]


def _descriptor(
    source: str, marker: str, layers: Any, tie: str | None = None
) -> dict[str, Any]:
    """How a disclosure names one known tap class: where the tool learned
    it (``deck`` field or spec ``tap_requires``/``tap_excludes`` key), and
    the ``"<layer>/<datatype>"`` markers that carry it."""
    descriptor: dict[str, Any] = {
        "source": source,
        "marker": marker,
        "layers": [f"{layer[0]}/{layer[1]}" for layer in sorted(layers)],
    }
    if tie is not None:
        descriptor["tie"] = tie
    return descriptor


def _deck_tap_roles(tie: dict[str, Any], deck: Any) -> dict[str, Any] | None:
    """The extraction deck's ``(marker, layer)`` pair for the *intended*
    and the *foreign* implant class inside the kind of well this tie grades
    -- the layer ``None`` where the deck declares none -- or ``None``
    outright where the deck's layer model does not apply.

    The deck states one rule (``ExtractionDeck.tap_nplus``): n+ diffusion
    inside its ``nwell`` ties that well, and p+ outside every such well ties
    the substrate. So on the deck's own well layer ``tap_nplus`` is the
    intended class and ``tap_pplus`` is foreign, and on a substrate tie
    declared as the complement of that well layer the two swap. Any other
    well -- another drawn layer, an asserted ``well_boxes`` region -- is not
    something the deck describes, and nothing is inferred for it.
    """
    if deck is None:
        return None
    nwell = deck.nwell
    if tie["well_layer"] == nwell:
        intended: Any = ("tap_nplus", deck.tap_nplus)
        foreign: Any = ("tap_pplus", deck.tap_pplus)
    elif tie["well_layer"] is None and nwell in tie["well_complement_of"]:
        intended = ("tap_pplus", deck.tap_pplus)
        foreign = ("tap_nplus", deck.tap_nplus)
    else:
        return None
    if intended[1] is None and foreign[1] is None:
        return None
    return {"intended": intended, "foreign": foreign}


def _selector_region(layout: Any, top_cell: Any, layers: Any, intersect: bool) -> Any:
    """The region a spec selector's layer list marks: the conjunction for
    ``tap_requires`` (an implant *and* another marker is one class), the
    union for ``tap_excludes`` (the whole set the entry keeps out)."""
    import klayout.db as kdb

    region = kdb.Region()
    for index, layer in enumerate(sorted(layers)):
        part = _region(layout, top_cell, layer)
        if index == 0:
            region = part
        elif intersect:
            region &= part
        else:
            region += part
    return region


# A predicate is an unordered set of marker layers and whether all must match.
# A singleton always uses False because its union and intersection coincide.
_Predicate = tuple[frozenset[tuple[int, int]], bool]
_Descriptors = dict[_Predicate, dict[str, Any]]


def _spec_tap_classes(
    tie: dict[str, Any], tie_layers: list[dict[str, Any]]
) -> _Descriptors:
    """One representative for each predicate declared on this tap layer."""
    classes: _Descriptors = {}
    for other in sorted(tie_layers, key=lambda entry: entry["name"]):
        if other["tap_layer"] != tie["tap_layer"]:
            continue
        for key in ("tap_requires", "tap_excludes"):
            layers = frozenset(other[key])
            predicate = (layers, key == "tap_requires" and len(layers) > 1)
            if layers and predicate not in classes:
                classes[predicate] = _descriptor("spec", key, layers, other["name"])
    return classes


@dataclass
class _TapClasses:
    regions: dict[_Predicate, Any]
    spec: _Descriptors
    combined: _Descriptors
    roles: dict[str, Any]

    def evidence(self, sites: Any) -> tuple[list[dict[str, Any]], bool]:
        """Return the distinct-class evidence and whether a foreign implant hit.

        A polygon intersection excludes edge touches and retains triangles
        whose area in integer database units would round down to zero.
        """
        hits = {
            key
            for key, region in self.regions.items()
            if not (sites & region).is_empty()
        }
        combined = [desc for key, desc in self.combined.items() if key in hits]
        foreign = self.roles.get("foreign") in combined
        if len(combined) >= 2:
            return combined, foreign
        # Distinct spec predicates can also identify classes on their own,
        # even when both refine the same implant named by the deck.
        return [desc for key, desc in self.spec.items() if key in hits], foreign


def _known_tap_classes(
    layout: Any,
    top_cell: Any,
    tie: dict[str, Any],
    tie_layers: list[dict[str, Any]],
    deck: Any,
) -> _TapClasses:
    """Compile each marker predicate once for all the wells of this tie."""
    spec = _spec_tap_classes(tie, tie_layers)
    combined: _Descriptors = {}
    roles: dict[str, Any] = {}
    deck_layers = set()
    for role, (marker, layer) in (_deck_tap_roles(tie, deck) or {}).items():
        roles[role] = None
        if layer is not None:
            deck_layers.add(layer)
            roles[role] = _descriptor("deck", marker, [layer])
            combined[(frozenset([layer]), False)] = roles[role]

    # A conjunction requiring a deck implant refines that class. A union
    # can still identify another class through its non-deck alternatives.
    for (layers, intersect), descriptor in spec.items():
        independent = layers - deck_layers
        if independent and (not intersect or independent == layers):
            combined.setdefault((independent, intersect), descriptor)

    regions = {
        key: _selector_region(layout, top_cell, *key)
        for key in spec.keys() | combined.keys()
    }
    return _TapClasses(regions, spec, combined, roles)


def _tap_nets(
    l2n: Any, circuit: Any, tie: dict[str, Any], groups: dict[str, int]
) -> list[tuple[set[str], Any, Any]]:
    """Per net with polygons on this tie's tap layer: the declared ``nets[]``
    names it carries, its merged tap polygons and their bbox. A net no
    declared name labels is left out -- it cannot be evidence of two
    *declared* nets -- as is one with no tap polygon at all."""
    nets: list[tuple[set[str], Any, Any]] = []
    for net in circuit.each_net():
        if net.cluster_id == 0:
            continue
        names = {label for label in net.expanded_name().split(",") if label in groups}
        if not names:
            continue
        polygons = l2n.polygons_of_net(net, tie["tap_index"]).merged()
        if not polygons.is_empty():
            nets.append((names, polygons, polygons.bbox()))
    return nets


def _reached_names(
    well_poly: Any, well: Any, tap_nets: list[tuple[set[str], Any, Any]]
) -> set[str]:
    """The declared net names whose own tap polygons lie inside this well
    with positive area."""
    names: set[str] = set()
    for reached, polygons, bbox in tap_nets:
        if well_poly.bbox().touches(bbox) and not (polygons & well).is_empty():
            names |= reached
    return names


def _well_disclosures(
    tie: dict[str, Any],
    well_poly: Any,
    sites: Any,
    classes: _TapClasses,
    tap_nets: list[tuple[set[str], Any, Any]],
    groups: dict[str, int],
) -> list[dict[str, Any]]:
    """The disclosure entries for one checked well -- one per stable reason
    that holds, each carrying its own triggering evidence."""
    import klayout.db as kdb

    from .erc import _bbox_dict

    entry: dict[str, Any] = {
        "id": work_id("erc.missing_tie", tie["name"]),
        "well_bbox": _bbox_dict(well_poly.bbox()),
    }
    evidence, foreign = classes.evidence(sites)
    names = _reached_names(well_poly, kdb.Region(well_poly), tap_nets)
    entries: list[dict[str, Any]] = []
    if foreign:
        entries.append(
            {
                **entry,
                "reason": REASON_FOREIGN_TAP_CLASS,
                "intended_tap_class": classes.roles["intended"],
                "foreign_tap_class": classes.roles["foreign"],
            }
        )
    if len(evidence) >= 2:
        entries.append(
            {
                **entry,
                "reason": REASON_DISTINCT_TAP_CLASSES,
                "tap_classes": evidence,
            }
        )
    if len({groups[name] for name in names}) >= 2:
        entries.append({**entry, "reason": REASON_DISTINCT_NETS, "nets": sorted(names)})
    return entries


def _tap_class_coverage(
    layout: Any,
    top_cell: Any,
    l2n: Any,
    circuit: Any,
    tie_layers: list[dict[str, Any]],
    nets_decl: list[dict[str, Any]],
    degenerate_ties: dict[str, str],
    deck: Any,
) -> list[dict[str, Any]]:
    """Issue #10122: ``erc_coverage.tap_class_coverage`` -- one entry per
    checked well of a dedicated tie whose own tap sites show more than one
    tap class. Reporting only, exactly as ``well_selection_coverage`` is: no
    finding, no skip, no effect on ``erc_status``/``status``.

    **Which ties.** A non-degenerate tie whose verdict rests on
    ``tap_is_dedicated`` alone (:func:`_relies_on_dedicated_tap`). A skipped
    tie is not checked work, and a tie narrowed to its class is graded on
    the narrowing.

    **Which wells, which tap sites.** Every merged polygon of the tie's well
    region, on its own -- so a tap in a *sibling* well is never evidence
    here -- and only the positive-area part of the tie's tap sites inside
    that polygon. A tap that merely touches the well's edge leaves no site
    and is not evidence; a well with no site at all has nothing to disclose
    (``erc.missing_tie`` already reports it).

    **The evidence**, one entry per reason that holds:

    - ``foreign_tap_class`` -- the sites overlap the implant class the
      extraction deck says is foreign inside this kind of well
      (:func:`_deck_tap_roles`); ``intended_tap_class``/``foreign_tap_class``
      name both. Needs neither a second class nor the intended class to be
      present, which is what makes the reported case -- a well with only a
      foreign tap -- visible.
    - ``distinct_tap_classes`` -- the sites overlap two or more *known*
      classes: the deck's implants where its model applies, and
      every ``tap_requires``/``tap_excludes`` set a ``ties[]`` entry declares
      on the same ``tap_layer`` (:func:`_known_tap_classes`). Only layers the
      deck or the spec names as tap-class markers are ever looked at.
    - ``distinct_nets`` -- the sites reach two or more declared ``nets[]``
      entries that are not ``same_net_as`` aliases of one another.

    **What is deliberately not inferred.** Nothing is read from an arbitrary
    stream layer or from a tie's *name*: with no deck and no spec selector,
    a well whose only tap reaches one net yields no entry, however foreign
    that tap looks -- the reported layout has exactly one observed class, so
    counting classes or nets alone cannot see it. Give the run the class
    knowledge instead (``--deck`` naming a deck that declares the implants, or
    a sibling ``ties[]`` entry with ``tap_requires``/``tap_excludes``), or
    narrow the dedicated tie with those keys, which ends its reliance on the
    assertion and the silence with it.
    """
    import klayout.db as kdb

    groups = _same_net_group_ids(nets_decl, _declared_same_net_pairs(nets_decl))
    entries: list[dict[str, Any]] = []
    for tie in tie_layers:
        if tie["name"] in degenerate_ties or not _relies_on_dedicated_tap(tie):
            continue
        classes = _known_tap_classes(layout, top_cell, tie, tie_layers, deck)
        tap_nets = _tap_nets(l2n, circuit, tie, groups)
        # A substrate box can extend across a drawn well. Only the sites
        # registered in the tie graph belong to this tie's conductor.
        registered_sites = l2n.polygons_by_index(tie["tap_index"])
        for well_poly in tie["well_region"].merged().each():
            sites = registered_sites & kdb.Region(well_poly)
            if not sites.is_empty():
                entries.extend(
                    _well_disclosures(tie, well_poly, sites, classes, tap_nets, groups)
                )
    return sorted(
        entries,
        key=lambda item: (
            item["id"],
            item["well_bbox"]["left"],
            item["well_bbox"]["bottom"],
            item["well_bbox"]["right"],
            item["well_bbox"]["top"],
            item["reason"],
        ),
    )
