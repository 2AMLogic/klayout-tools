"""``klt extract`` diode near-miss geometry diagnostic (issue #5736).

This diagnostic reads junction geometry after the extraction pass and
appends to ``warnings[]``. `extract.py` re-exports ``_diode_required_terms``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from ._layout import region as _region
from ._layout import region_expr as _region_expr
from .decks import (
    DiodeDevice,
    ExtractionDeck,
    ResistorDevice,
    UnknownExtractionDeckError,
    UnmodelledDeviceFamily,
    get_extraction_deck,
)
from .extract_split_terminal import diffusion_terminals

if TYPE_CHECKING:
    import klayout.db as kdb


def _extraction_deck_name(deck: ExtractionDeck) -> str | None:
    """The registered name of ``deck``, or ``None`` when it is not one of the
    built-in singletons (a deck resolved with ``--deck-option`` overrides, or
    a test-local deck built inline).

    Used only to spell a runnable ``klt deck devices --deck <name>`` hint
    into a diagnostic message -- :func:`_extract_netlist` is handed the
    resolved :class:`ExtractionDeck` object, not the name the caller asked
    for, and threading the name through every call site just to build one
    string is not worth the churn. Identity comparison, not equality: the
    registry hands out module-level singletons.
    """
    from .decks import known_extraction_deck_names

    for name in known_extraction_deck_names():
        try:
            if get_extraction_deck(name) is deck:
                return name
        except UnknownExtractionDeckError:  # pragma: no cover - defensive
            continue
    return None


#: The :func:`_diode_required_terms` roles that name a terminal's own drawn
#: conductor/diffusion layer, as opposed to a narrowing predicate over it.
#: :func:`_diode_near_miss` never reports one of these as "missing" -- see
#: its own note at the call site.
_DIODE_TERMINAL_ROLES = frozenset({"anode", "cathode"})


def _diode_required_terms(
    diode: DiodeDevice,
) -> list[tuple[str, tuple[int, int]]]:
    """Every drawn-layer predicate a :class:`DiodeDevice` entry narrows its
    recognised junction by, as ``(role, (layer, datatype))`` pairs, in the
    order :func:`_diode_near_miss` tests them -- the deck-side counterpart of
    the ``required_layers`` list ``klt deck devices`` reports.

    ``excludes`` layers are deliberately **not** in this list: a region an
    ``excludes`` layer removes was disqualified on purpose, which is not a
    near miss. A terminal declared ``None`` (formed by the substrate, not by
    a drawn mask) contributes no term of its own -- there is no layer to be
    missing.
    """
    terms: list[tuple[str, tuple[int, int]]] = [("marker", diode.marker)]
    if diode.anode is not None:
        terms.append(("anode", diode.anode))
    terms.extend(("anode_requires", pair) for pair in diode.anode_requires)
    if diode.cathode is not None:
        terms.append(("cathode", diode.cathode))
    terms.extend(("cathode_requires", pair) for pair in diode.cathode_requires)
    return terms


def _diode_near_miss(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    diode: DiodeDevice,
    claimed: kdb.Region,
    dummy: kdb.Region,
) -> list[tuple[list[tuple[str, tuple[int, int]]], kdb.Region]]:
    """Find the missing drawn-layer predicates at each unclaimed junction
    that nearly matches ``diode`` (issue #2365).

    ``klt extract`` reporting ``device_count: 0`` with an empty ``warnings[]``
    is indistinguishable from "this layout legitimately contains no device of
    that class" -- and a curated diode entry is recognised only where *every*
    member of ``marker`` + both terminals' declared layer + both terminals'
    ``requires`` covers the same geometry, so a layout one layer short fails
    exactly as silently as a layout with nothing drawn at all. Twice in
    practice (2AMLogic/gf180-drone-fc #24 and #37) the only way to answer
    "which of the N layers am I missing?" was to read the deck's
    ``DiodeDevice`` entry field by field.

    A *junction site* is one connected polygon of the diode's drawn terminal
    layer (the anode's, else the cathode's -- at most one is substrate-formed)
    that no other recognised structure claims. Each site runs its own greedy
    pass over :func:`_diode_required_terms`: intersect the site's geometry with
    each predicate in turn, and whenever a predicate would empty it, record
    that predicate as *missing* for that site and carry the un-narrowed
    geometry forward instead. A predicate drawn at a *different* site never
    satisfies this one, and a marker polygon spanning a recognised site and
    this one still covers this one -- the layers a site is missing are decided
    before sites are grouped, never by what the rest of the layout draws.
    Multiple missing members are found in one pass (the reported failure took
    two rounds precisely because fixing one exposed the next).

    A terminal's **own** declared layer is exempt from that treatment: if
    intersecting it empties a site's geometry the site is dropped and reports
    nothing. Without the anode/cathode conductor there is no junction-shaped
    region left to be "one layer short of a diode" -- only a bare implant or
    marker patch, which a layout draws for all sorts of unrelated reasons.

    Both terminals' ``excludes`` (and the deck's ``dummy`` marker) are
    removed from the sites up front and are never dropped: geometry an
    ``excludes`` layer removes was disqualified deliberately, and a
    dummy-marked device is suppressed deliberately, so neither is a near miss.

    ``claimed`` is geometry another recognised structure already explains --
    :func:`_collect_diode_near_miss_warnings` passes the MOS active islands
    (every component of the deck's ``active`` layer a gate crosses), the
    deck's resolved well/substrate-tap geometry, the heads of every
    recognised diffusion resistor (issue #9427) and every recognised diode
    junction. Sites touching it are dropped, which is what keeps this quiet on
    ordinary layouts: a 6V PMOS's p+-in-Nwell source/drain satisfies every
    ``diode_pd2nw_06v0`` predicate but the marker, an n+ substrate tie
    satisfies every ``diode_nd2ps_06v0`` predicate but the marker, and an
    ``nplus_u`` resistor's head is the same n+-with-a-contact shape -- there
    the terminal of an extracted device, not "no device at all". Without this
    filter every such structure would be reported as a missing-marker near
    miss on every layout.

    Returns one ``(missing, geometry)`` pair per distinct missing set, the
    missing predicates as ``(role, (layer, datatype))`` pairs in declaration
    order and the candidate geometry of every site sharing that set.
    """
    import klayout.db as kdb

    excludes = tuple(diode.anode_excludes) + tuple(diode.cathode_excludes)
    exclude_region = kdb.Region()
    for pair in excludes:
        exclude_region += _region(layout, top_cell, pair)
    if not dummy.is_empty():
        exclude_region += dummy

    # `DiodeDevice` leaves at most one terminal substrate-formed, so one of
    # these is always a drawn layer a junction site can be read off.
    seed_pair = diode.anode if diode.anode is not None else diode.cathode
    if seed_pair is None:  # pragma: no cover - rejected by DiodeDevice
        return []
    sites = (_region(layout, top_cell, seed_pair) - exclude_region).merged()
    if not sites.is_empty() and not claimed.is_empty():
        sites = sites.not_interacting(claimed)
    if sites.is_empty():
        return []

    # Each group is the sites that share one missing set so far: the sites'
    # own polygons (their identity, since narrowing can split one) and the
    # geometry still standing in them. A predicate splits a group into the
    # sites it covers, which narrow to it, and the sites it does not.
    groups: list[tuple[list[tuple[str, tuple[int, int]]], kdb.Region, kdb.Region]]
    groups = [([], sites, sites)]
    for role, pair in _diode_required_terms(diode):
        term = _region(layout, top_cell, pair)
        split: list[
            tuple[list[tuple[str, tuple[int, int]]], kdb.Region, kdb.Region]
        ] = []
        for missing, group_sites, region in groups:
            trial = region & term
            covered = group_sites.interacting(trial)
            if not covered.is_empty():
                split.append((missing, covered, trial))
            uncovered = group_sites.not_interacting(trial)
            # A terminal's own declared layer is never treated as "missing":
            # without it there is no junction-shaped region at all, only a
            # bare implant/marker patch, and calling that a near miss is
            # noise (a gf180mcu poly resistor's oversized `Pplus` halo alone
            # would otherwise be reported as a near-miss `diode_pd2nw_06v0`).
            # A near miss is geometry that *is* device-shaped and is one
            # narrowing predicate short, which is exactly the shape the
            # reported failures took.
            if role not in _DIODE_TERMINAL_ROLES and not uncovered.is_empty():
                split.append(([*missing, (role, pair)], uncovered, region & uncovered))
        groups = split

    return [(missing, region.merged()) for missing, _, region in groups if missing]


#: How each :func:`_diode_required_terms` role reads in a ``warnings[]``
#: entry -- the deck field a caller would otherwise have to open the deck
#: module to find.
_DIODE_TERM_ROLE_TEXT = {
    "marker": "device-recognition marker",
    "anode": "anode layer",
    "cathode": "cathode layer",
    "anode_requires": "anode_requires layer",
    "cathode_requires": "cathode_requires layer",
}


def _diode_near_miss_warning(
    deck: ExtractionDeck,
    diode: DiodeDevice,
    missing: list[tuple[str, tuple[int, int]]],
    candidates: int,
    unmodelled: UnmodelledDeviceFamily | None = None,
) -> str:
    """The ``warnings[]`` line for one :func:`_diode_near_miss` result
    (issue #2365).

    One aggregate line per device class and missing-layer set with the
    candidate count baked in --
    the same shape ``unbiased_pmos_body_nets``/``single_terminal_nets`` use
    (issue #599) rather than one line per candidate region, which would blow
    up ``warnings[]`` on a layout that drew the wrong implant across a whole
    array.

    The message names every missing layer by the deck's published layer name
    *and* its raw ``layer/datatype`` pair -- the pair is what a caller
    actually draws against -- and points at ``klt deck devices`` for the
    class's complete predicate set, so the answer scales past the one layer
    this particular layout happened to be missing.

    ``unmodelled`` is a deck-declared family the candidate geometry also
    overlaps (issue #3137); when given, one sentence is appended saying the
    geometry is really that family, which the deck does not model, so the
    advice to draw the missing layer does not mislead.
    """
    from .decks import get_layer_names

    deck_name = _extraction_deck_name(deck)
    layer_names = get_layer_names(deck_name) if deck_name is not None else {}

    def describe(role: str, pair: tuple[int, int]) -> str:
        name = layer_names.get(pair)
        spec = f"{pair[0]}/{pair[1]}"
        role_text = _DIODE_TERM_ROLE_TEXT.get(role, role)
        return f"{role_text} {name} ({spec})" if name else f"{role_text} {spec}"

    missing_str = ", ".join(describe(role, pair) for role, pair in missing)
    region_word = "region" if candidates == 1 else "regions"
    match_word = "matches" if candidates == 1 else "match"
    is_word = "is" if candidates == 1 else "are"
    hint = (
        f"`klt deck devices --deck {deck_name} --class {diode.name}`"
        if deck_name is not None
        else f"`klt deck devices --class {diode.name}`"
    )
    note = (
        f" Note: this geometry also matches {unmodelled.name}, a device "
        f"family this deck does not model, so it is probably not a diode "
        f"at all -- see {unmodelled.reference}."
        if unmodelled is not None
        else ""
    )
    return (
        f"{candidates} candidate '{diode.name}' {region_word} {match_word} "
        f"every other drawn-layer predicate of that device class but "
        f"{is_word} missing its {missing_str}. This junction geometry went "
        f"unrecognised. Draw the missing layer(s), or run {hint} for the class's "
        "complete marker/requires/excludes set. See docs/cli/extract.md's "
        "'Marker-gated and predicate-gated device classes' section."
        f"{note}"
    )


def _collect_diode_near_miss_warnings(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    diode_terminals: list[tuple[DiodeDevice, kdb.Region, kdb.Region]],
    poly: kdb.Region,
    tap: kdb.Region,
    dummy: kdb.Region,
    resistors: Iterable[
        tuple[
            ResistorDevice,
            kdb.Region,
            kdb.Region,
            tuple[kdb.Region, kdb.Region] | None,
        ]
    ],
) -> list[str]:
    """One ``warnings[]`` line per :class:`DiodeDevice` entry and missing-layer
    set with unclaimed junction geometry that satisfies every predicate but one
    (or a few) (issue #2365). Each junction is judged on its own, so two faults
    on different junctions give two lines even for sibling classes.

    ``diode_terminals`` is every declared entry's final ``(diode, anode,
    cathode)`` regions, as built by :func:`_extract_netlist`'s diode block --
    including the entries it skips. The overlap of each pair claims its
    recognised junctions while the search tests the remaining geometry.

    ``poly``/``tap``/``dummy`` are the deck's already-resolved gate,
    well/substrate-tap and dummy-marker regions; ``resistors`` is what
    ``_resolve_resistors`` recognised. They build the "already explained by
    another recognised structure" filter :func:`_diode_near_miss` applies:
    an `active` island a gate crosses is a real MOS device's diffusion (the
    p+-in-Nwell source/drain that satisfies every ``diode_pd2nw_06v0``
    predicate except the marker), tap geometry is a well/substrate tie (which
    does the same for ``diode_nd2ps_06v0``), and a plain diffusion resistor's
    heads are that resistor's `C` terminals (issue #9427). Without it, every
    such structure on every layout would be reported. A junction another
    entry recognised is filtered the same way, and of two sibling classes that
    nearly match the same geometry only the closer one is reported (#9873).

    Returns ``[]`` when there are no classes with coincident terminals or no
    unclaimed geometry nearly matches any of their predicates.
    """
    junction_diodes = [
        diode
        for diode, _anode, _cathode in diode_terminals
        # This diagnostic tests coincident predicates. A lateral diode's
        # anode and its N+ pickup deliberately occupy different COMP fingers.
        if diode.cathode_well is None
    ]
    if not junction_diodes:
        return []

    mos_islands = _region(layout, top_cell, deck.active).merged().interacting(poly)
    claimed = mos_islands + tap + diffusion_terminals(resistors, deck.active)
    # A junction one entry recognised is not a near miss of another: a 3.3 V
    # gf180mcu diode is "missing Dualgate" only if read as the 6 V class (#9873).
    for _diode, anode, cathode in diode_terminals:
        claimed += anode & cathode

    near_misses = [
        (diode, missing, region)
        for diode in junction_diodes
        for missing, region in _diode_near_miss(layout, top_cell, diode, claimed, dummy)
    ]

    warnings: list[str] = []
    for diode, missing, candidate_region in near_misses:
        # Suppress each candidate covered by a class that needs fewer of the
        # same missing layers.
        for _other, other_missing, other_region in near_misses:
            if other_missing and set(other_missing) < set(missing):
                candidate_region = candidate_region.not_inside(other_region)
        if not candidate_region.is_empty():
            unmodelled = next(
                (
                    family
                    for family in deck.unmodelled_families
                    if candidate_region.interacting(
                        _region_expr(layout, top_cell, family.signature)
                    ).count()
                ),
                None,
            )
            warnings.append(
                _diode_near_miss_warning(
                    deck, diode, missing, candidate_region.count(), unmodelled
                )
            )
    return warnings
