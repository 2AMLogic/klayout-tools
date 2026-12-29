"""DRC rule domain for the ``decks`` package: :class:`DrcRule` and its
supporting types.

Split out of ``decks/__init__.py`` (issue #1821) as a self-contained
domain: the curated DRC rule-table row type (:class:`DrcRule`) plus the two
types it composes -- :class:`DerivedLayer` (a sized/boolean combination of
two drawn layers used when a rule's official DRM scope isn't a single drawn
``(layer, datatype)``) and :class:`RuleProvenance` (structured citation
back to the DRM section a rule was transcribed from) -- and
:class:`UnknownDeckError`, the lookup-failure exception :func:`get_deck`/
:func:`get_layer_names` raise. None of these types reference the
extraction (``extraction.py``) or parasitics (``parasitics.py``) domains;
``extraction.py`` imports :class:`RuleProvenance` from here for its own
``provenance`` fields, not the reverse. The lookup functions stay in
``decks/__init__.py``, which re-exports every public name below, so
``from klayout_tools.decks import X`` still works.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..drc_butted_enclosed_spec import ButtedDiffusionSpec
from ..drc_operand_spec import OperandSpec
from ..drc_poly_res import PolyResSpec


@dataclass(frozen=True)
class DerivedLayer:
    """A "virtual" derived layer computed from two drawn layers, for a
    :class:`DrcRule` whose official DRM scope is a sized/boolean layer
    expression rather than a single drawn ``(layer, datatype)`` (issue #345).

    Some DRM rules are defined against a derived geometry rather than a
    literal drawn layer -- e.g. gf180mcu's MiM stack's "virtual bottom plate":
    the purpose-drawn top-plate layer (``FuseTop``) oversized by a fixed
    margin, restricted to wherever the bottom-plate conductor (``Metal4``)
    already comes near it. ``MIMTM.1`` (``mim.space.1``) measures *to* that
    plate; a blanket raw-``Metal4`` spacing check would trip on ordinary
    routing, MiM or not. ``MIMTM.2`` (``mim.enclosing.via4.1``) only *selects*
    the vias it checks with it -- see ``"scope_other"`` below.

    ``mode`` selects *which* derivation is applied (see the values below).
    The default, ``"sized_intersection"``, is the original (issue #345) one:
    ``intersect_with_region.interacting(base_region) & base_region.sized(sized_by_um)``
    -- i.e. only shapes of ``intersect_with`` that already touch the *unsized*
    ``base`` region somewhere, clipped to ``base``'s oversized outline. This
    mirrors :class:`CapacitorDevice`'s own ``bottom_plate_oversize_um``
    "virtual bottom plate" derivation in ``extract.py`` (issue #314) -- the
    DRC-deck analogue of that official two-step PDK derivation, reused here as
    a general escape hatch for any future rule (in this or another deck) whose
    official scope needs a sized/derived layer the plain single-/two-layer
    :class:`DrcRule` check primitives can't express on their own.

    ``base`` is sized (oversized) by ``sized_by_um`` micrometres (a real
    physical distance, rescaled against the *layout's own* ``dbu`` at run
    time -- unlike ``DrcRule.threshold_dbu``, which is expressed in the
    deck's nominal dbu and rescaled by :func:`~klayout_tools.drc.run_drc`'s
    ``dbu_scale`` instead). ``intersect_with`` is the second drawn layer
    restricted against it. Both are independent of :attr:`DrcRule.layer`,
    which in every mode but ``"scope_other"`` only lends the rule its reporting
    identity (``violations[].layer``, ``coverage.deck_layers``) -- typically the
    derived-layer input that best matches the sibling non-derived rules on the
    same structure (gf180mcu's ``mim.space.1``/``mim.enclosing.fusetop.1`` both
    report ``"Metal4"``, so ``mim.enclosing.via4.1``'s ``DrcRule.layer`` does too).

    **Marker-scoped modes (issue #1110).** A second, different need the
    ``"sized_intersection"`` derivation above cannot express: a DRM rule whose
    threshold *depends on whether the geometry is marked*, published as a pair
    of columns rather than one number -- gf180mcu's ``DF.1a_LV`` (0.22 um min
    COMP width) vs. ``DF.1a_MV`` (0.30 um), selected by whether the ``Comp``
    shape is drawn inside ``Dualgate`` (55/0), its 5V/6V thick-oxide marker.
    Modelling that pair needs *both* halves of a whole-polygon partition of one
    drawn layer against a marker layer, which the two remaining modes provide:

    - ``"overlapping"``: ``base_region.overlapping(intersect_with_region)``
      -- the whole ``base`` polygons that share **area** with
      ``intersect_with`` (the marked half, e.g. ``comp_56v``).
    - ``"not_interacting"``:
      ``base_region.not_interacting(intersect_with_region)`` -- the whole
      ``base`` polygons that do not touch ``intersect_with`` at all (the
      unmarked half, e.g. ``comp_3p3v``).

    Both are **whole-polygon selections**, not boolean clips: a ``Comp``
    polygon partly inside ``Dualgate`` is selected (or rejected) in its
    entirety, never cut at the marker's edge. This is deliberate and
    matches the PDK's own executable deck verbatim -- gf180mcu's
    ``rule_decks/comp.drc`` derives ``comp_56v = comp.overlapping(dualgate)``
    and ``comp_3p3v = comp.not_interacting(v5_xtor).not_interacting(dualgate)``
    -- and it is what keeps the derivation artefact-free: an ``and``/``not``
    boolean clip would leave a cut edge at the marker boundary that a
    ``width``/``space`` check would then measure as a narrow sliver that
    exists nowhere in the drawn layout.

    ``sized_by_um`` still applies in these two modes, but to ``intersect_with``
    (the marker) rather than to ``base``: the selection is made against
    ``intersect_with_region.sized(sized_by_um)``, i.e. a guard band around the
    marker. ``0.0`` (the value both gf180mcu ``_LV``/``_MV`` pairs use, matching
    the PDK deck's own unsized marker) makes it a plain, unsized selection.

    In ``"not_interacting"`` mode -- and only that mode --
    :func:`~klayout_tools.drc.run_drc` treats an ``intersect_with`` layer
    that is **absent** from the stream as an empty region rather than
    skipping the rule: "``base`` polygons not touching a marker nobody
    drew" is every ``base`` polygon, so a layout with no marker geometry at
    all must still be fully checked against the unmarked column (this is the
    overwhelmingly common case -- a thin-oxide-only design draws no
    ``Dualgate`` at all). The other two modes derive an empty region from an
    absent input layer, so they skip as any other missing-layer rule does.

    **``"holes"`` mode (issue #1976).** A third, unrelated need: a DRM rule scoped not
    to a boolean/sized combination of two drawn layers, but to the *interior voids* of
    one merged drawn layer -- sky130's ``m1.7``-``m5.7`` (each spelled
    ``m{N}.holes.with_area(0..threshold)`` in the source DSL) require a minimum area on
    the holes enclosed by a slotted metal plate or fill pattern, not on the metal
    polygons themselves. ``"holes"`` derives ``base_region.merged().holes()`` --
    ``klayout.db.Region.holes()``, each enclosed void as its own filled polygon (merged
    first: a hole formed by several abutting drawn rectangles, the common GDS idiom for
    a slotted plate, only shows once they are merged; ``Region.holes()`` applies this
    "merged semantics" internally already, the explicit ``.merged()`` just documents
    it). ``base`` is the only input this mode reads; ``intersect_with`` is unused (leave
    it ``None``, the default) and ``sized_by_um`` is unused (conventionally ``0.0``) --
    there is no second layer or sizing margin in this derivation, unlike every mode
    above. A ``base`` region with no holes at all (an ordinary unslotted plate) derives
    an *empty* region, which is not a violation for any check kind applied to it -- see
    :attr:`DrcRule.area_min_dbu2`'s own note that an empty input region simply has
    nothing to report, the same "nothing to check" behaviour every check kind already
    has for a missing/empty layer.

    Pair this mode with ``check="area"`` (:attr:`DrcRule.area_min_dbu2`) to express a
    holes-area rule like ``m1.7``: the checked "region" becomes each hole polygon, and
    the area threshold applies to each one individually, exactly matching
    ``with_area``'s official semantics.

    **``"union"`` mode (issue #2688).** A fourth need, and the first one that *enlarges*
    the checked region rather than scoping it down: a DRM rule whose enclosing region is
    the boolean ``join`` of two drawn layers. sg13g2's ``Cnt.c`` measures Cont enclosure
    against ``act_nsram.join(activ_mask)`` -- ``Activ.drawing`` (1/0) **or**
    ``Activ.mask`` (1/20), the latter being how IHP's own HBT PCell (``npn13G2``) draws
    its emitter/base contact windows. ``"union"`` derives
    ``base_region + intersect_with_region`` (``Region.__add__``, i.e. a ``join``; the
    checked side is merged before measuring, see ``drc.py``'s ``_run_check``).
    ``sized_by_um`` is unused (conventionally ``0.0``).

    This is why a dropped ``join`` term is not interchangeable with a
    dropped ``not`` term when approximating a compound official rule: for
    an enclosing/overlap region, omitting ``.not(X)`` only widens the
    rule's *scope* (conservative -- more geometry is held to the threshold),
    but omitting ``.join(X)`` shrinks the enclosing region itself, so
    geometry the official rule passes is reported as under-enclosed (an
    unsound false positive in the PDK's own PCells, which the caller cannot
    edit). Transcribe ``join`` terms with this mode rather than dropping them.

    Because the two inputs are alternatives rather than a scope, a ``"union"``
    rule is skipped only when **both** ``base`` and ``intersect_with`` are
    absent from the stream: a mask-only layout (no ``base`` geometry at all) is
    still fully checked against ``intersect_with`` alone, and vice versa.
    ``intersect_with`` is required for this mode.

    **``"gate_endcap"`` mode (issue #2936).** A rule on how far one layer
    must *extend past* another's edge where the two cross -- sky130's
    ``poly.8`` ("min. poly extention gate (endcap)", 0.13 um), the poly
    beyond a diffusion edge at a transistor. No enclosing/space primitive
    expresses it: measuring the gate (``poly & diff``) against poly also
    reports the gate's long sides, which are coincident with poly's own
    edges. ``"gate_endcap"`` derives, instead, the *probe zones*: each
    ``base`` (diffusion) edge segment lying under or flush with
    ``intersect_with`` (poly) is a gate end edge, and the zone is that edge
    pushed outward by ``sized_by_um`` (the required extension). Pair it
    with ``check="enclosed"``, ``other_layer=<the poly layer>`` and
    ``threshold_dbu=0``: the engine's outside-region term then reports
    exactly the part of each zone poly fails to cover, including a flush
    (zero-extension) end. Orientation-free (a rotated gate works the same),
    and poly that merely abuts a diffusion from outside is not a gate.

    **``"scope_other"`` mode (issue #11285).** On a two-layer check, ``intersect_with``
    supplies the metal for the sized-intersection zone. The rule measures
    whole ``other_layer`` polygons sharing area with that zone against raw
    ``layer`` shapes. Both operands are required. In gf180mcu ``MIMTM.2``,
    the zone selects ``Via4`` and ``Metal4`` supplies the 0.4um enclosure.
    A zone selecting no polygons in any evaluated top cell is inapplicable.

    **Well-context partition (issue #3484).** Any mode above can be followed by a
    second, optional stage that keeps only the part of the derived region that is
    ``"near"`` or ``"far"`` from a *context* region: ``context_layers`` are joined
    (boolean OR) and oversized by ``context_sized_by_um``, then the derived region is
    split by whole polygon with ``interacting`` (``context="near"``) or
    ``not_interacting`` (``"far"``), or area (``"overlapping"``). A rule pair expresses
    gf180mcu's ``NP.3`` well-distance split -- e.g. a ``PCOMP`` (``Comp`` AND ``Pplus``)
    within 0.429 um of an ``Nwell``/``Dnwell`` keeps 0.16 um from ``Nplus`` and 0.08 um
    otherwise -- without a third chained derivation. The ``PP.5`` split selects edges
    instead (:class:`DrcRule.extension_spec`). The two halves are an exact complement of
    each other, so a polygon is never checked against neither or both. Context layers
    absent from the stream contribute an empty region (every polygon is then ``"far"``)
    and never cause the rule to be skipped. Whole-polygon selection errs strict: a
    polygon that is only partly within reach of the context is ``"near"``.

    **Second context stage (issue #3682).** ``context2_layers`` /
    ``context2_sized_by_um`` / ``context2`` repeat the same partition as a
    *sequential* stage applied to the stage-1 result, so the two stages AND
    together and every combination is expressible: ``near`` then ``far`` is
    "inside ThickGateOx but outside DigiBnd", and ``near`` then ``near`` its
    exact complement within ``near``. Stage 2 requires stage 1, and is validated
    like it (``context2`` and ``context2_layers`` set together). Absent layers
    contribute an empty region (``near`` yields nothing, ``far`` keeps
    everything) and never cause the rule to be skipped.
    """

    base: tuple[int, int]
    sized_by_um: float
    intersect_with: tuple[int, int] | None = None
    mode: str = "sized_intersection"
    context_layers: tuple[tuple[int, int], ...] = ()
    context_sized_by_um: float = 0.0
    context: str | None = None
    context2_layers: tuple[tuple[int, int], ...] = ()
    context2_sized_by_um: float = 0.0
    context2: str | None = None
    subtract: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class RuleProvenance:
    """Machine-readable citation of the exact upstream PDK source a
    :class:`DrcRule` was transcribed from (issue #747, the deck-compiler
    proposal's `§5 item 2 <../../docs/design/deck-compiler-proposal.md>`_).

    Every rule in ``sky130.py``/``gf180mcu.py`` already carries a *prose* citation in
    its own inline comment (a source repo, file, and official rule id -- e.g.
    ``# sky130.lydrc rule "poly.1a"``); that prose is real, specific, and re-verifiable
    by a human, but not queryable. ``provenance`` turns the same information into a
    structured field so a caller (or a coverage-audit script) can ask "which rules
    trace to open-pdks commit X" without grepping Python source comments by hand.

    ``source_repo`` is the upstream repository the value was transcribed
    from, as ``"owner/repo"`` (e.g. ``"fossi-foundation/open-pdks"``,
    ``"google/gf180mcu-pdk"``). ``source_path`` is the path *within* that
    repo to the specific file the rule's threshold/geometry was read from --
    a live ``.lydrc``/``.drc`` DRC-DSL script line for sky130, or a
    published DRM section (``.rst`` + its numeric ``tables_clear/*.csv``)
    for gf180mcu, per each deck module's own top-of-file provenance note.
    ``rule_id`` is the *official* upstream rule id the value came from (e.g.
    ``"poly.1a"``, ``"DF.1a"``) -- distinct from this deck's own
    :attr:`DrcRule.id`, which follows this repo's own
    ``"<layer>.<check>.<n>"`` dotted convention, not the PDK's. ``commit`` is
    the upstream commit/tag the value was verified against, when the deck
    module's own docstring pins one (empty string, the default, when it
    does not).

    **Distinct from the existing** :attr:`DrcRule.scope` **field (issue
    #566)**: ``scope`` is coarser and deck-level-aggregated -- a DRM section
    number (``"7.5 Comp"``) or a rule-id-family prefix (``"li"``, ``"m1"``)
    *shared by every rule* transcribed from that section/family, rolled up
    into ``coverage.deck_scope`` so a caller can diff "what sections does
    this deck claim" against the DRM's own table of contents.
    ``provenance`` is **per-rule and exact**: the one specific file and
    official rule id *this individual rule* -- not its whole family --
    was transcribed from, with no deck-wide aggregation. A caller wanting
    "does this deck claim to cover the Nwell chapter" reads ``scope``/
    ``coverage.deck_scope``; a caller wanting "what upstream source line did
    ``nwell.space.1`` itself come from" reads ``provenance``. The two are
    complementary, not redundant: many rules sharing one ``scope`` value
    each carry a different ``provenance.rule_id``.

    As of issue #747, populated only for the 37 width/space rules piloted in
    that issue (sky130: 11, gf180mcu: 26) -- see ``tests/golden_deck/README.md``
    for the golden-pair manifest that cross-checks those same 37 rules against
    the real PDK-native deck. Unpopulated rules simply omit this field
    (``None``, the default), exactly as an unset ``scope`` (``""``) does today.

    **Reused for LVS device-extraction rules (issue #868, Epic #711 Phase
    2a).** Everything above was written for :class:`DrcRule`, but the type
    itself is check-kind-agnostic -- ``source_repo``/``source_path``/
    ``rule_id``/``commit`` describe "which upstream source line does this
    deck value come from" regardless of whether the deck value is a DRC
    threshold or a device-recognition coefficient. :class:`ResistorDevice`,
    :class:`CapacitorDevice`, :class:`BipolarDevice`, and :class:`DiodeDevice`
    each carry their own ``provenance`` field of this same type (their
    per-device-class geometry/coefficient citation), and
    :class:`ExtractionDeck` carries ``nfet_provenance``/``pfet_provenance``
    (MOS has no per-entry list the way resistor/capacitor/bipolar/diode do --
    a deck declares exactly one NMOS and one PMOS recognition rule via its
    own ``active``/``poly``/``nwell`` fields, so the two provenance citations
    live directly on the deck rather than on a nested per-entry dataclass).
    For these, ``source_path``/``rule_id`` typically cite the PDK's
    **KLayout LVS deck** (e.g. sky130's ``sky130.lvs``, a different upstream
    file than the DRC-side ``.lydrc``/``.drc`` script :class:`DrcRule`
    entries cite) and its official device-class name (e.g.
    ``"sky130_fd_pr__nfet_01v8"``, ``"sky130_fd_pr__res_generic_po"``) as
    ``rule_id`` -- the LVS analogue of a DRC rule id, naming *which specific
    device* this entry's geometry/coefficients were transcribed from rather
    than a numbered check. See each deck module's own device-declaration
    comments (``sky130.py``'s ``EXTRACTION_DECK``) for the concrete
    citations, and ``docs/cli/extract.md``'s "Device rule provenance"
    section for the JSON-visibility caveat this shares with ``DrcRule``'s
    own (not yet surfaced in ``klt extract``'s JSON output; queryable only
    by a caller that imports ``klayout_tools.decks`` directly).
    """

    source_repo: str
    source_path: str
    rule_id: str
    commit: str = ""


@dataclass(frozen=True)
class CompCoverageSpec:
    """Descriptor for ``DrcRule(check="comp_coverage")`` (issue #3587): the
    checked layer (``DrcRule.layer``) minus every ``covered_by_any`` layer,
    with a *whole* checked polygon exempted when it interacts with any
    ``exempt_markers`` polygon -- gf180mcu's ``DF.12``: ``comp.not_interacting
    (schottky_diode).not(nplus).not(pplus)``.

    Every named layer other than the checked one may be absent from a stream:
    it is read as an empty region, never as a reason to skip the rule (an
    unimplanted COMP is exactly the violation). Why this is a typed descriptor
    rather than a :class:`DerivedLayer` mode: see
    ``docs/design/gf180mcu-comp-checks-spike.md`` section 7.
    """

    covered_by_any: tuple[tuple[int, int], ...]
    exempt_markers: tuple[tuple[int, int], ...] = ()

    def __post_init__(self) -> None:
        if not self.covered_by_any:
            raise ValueError("covered_by_any must name at least one layer")

    def layers(self) -> tuple[tuple[int, int], ...]:
        """Every non-checked layer this spec reads, in declaration order."""
        return (*self.covered_by_any, *self.exempt_markers)


@dataclass(frozen=True)
class TapDistanceSpec:
    """Deck-owned layer and distance inputs for ``tap_distance`` (#3607).

    ``inside`` (DF.13) clips each octagon step to ``(DNWELL - LVPWELL) ∪ Nwell``.
    ``outside`` (DF.14) uses a diamond filter and Euclidean separation.
    The check selects whole active polygons outside tap reach. See the
    voltage selectors and limitations in ``docs/cli/drc.md`` and the upstream
    derivation in ``docs/design/gf180mcu-comp-checks-spike.md`` (§§3, 5, 7).

    Missing non-COMP layers are empty regions. Active with no taps is a
    violation. Invalid descriptors raise :class:`ValueError` at construction.
    """

    well_domain: str
    voltage: str
    max_distance_um: float
    nwell: tuple[int, int]
    dnwell: tuple[int, int]
    lvpwell: tuple[int, int]
    nplus: tuple[int, int]
    pplus: tuple[int, int]
    res_mk: tuple[int, int]
    dualgate: tuple[int, int]
    v5_xtor: tuple[int, int]
    step_um: float = 0.5

    def __post_init__(self) -> None:
        if self.well_domain not in ("inside", "outside"):
            raise ValueError("well_domain must be 'inside' or 'outside'")
        if self.voltage not in ("lv", "mv"):
            raise ValueError("voltage must be 'lv' or 'mv'")
        if self.max_distance_um <= 0:
            raise ValueError("max_distance_um must be positive")
        if self.step_um <= 0:
            raise ValueError("step_um must be positive")
        steps = self.max_distance_um / self.step_um
        if abs(steps - round(steps)) > 1e-9:
            raise ValueError("max_distance_um must be a multiple of step_um")

    def layers(self) -> tuple[tuple[int, int], ...]:
        """Every non-checked layer this spec reads, in declaration order."""
        return (
            self.nwell,
            self.dnwell,
            self.lvpwell,
            self.nplus,
            self.pplus,
            self.res_mk,
            self.dualgate,
            self.v5_xtor,
        )


@dataclass(frozen=True)
class NetSpaceSpec:
    """Connectivity model for ``DrcRule(check="net_space")`` (issue #3572):
    which shapes join two regions of the checked layer into one net.

    The checked layer (``DrcRule.layer``) is the net-bearing layer whose
    spacing is measured -- only between polygons on *different* nets. The
    model is a straight conductor chain, mirroring KLayout's
    ``connect(a, b)`` graph:

    - ``tap_and``: layers intersected with the checked layer to form the
      *tap* region (e.g. ``Activ`` and ``nSD`` for an NWell tie). The tap is
      joined to the checked layer it sits in.
    - ``chain``: conductor/cut layers joined in order -- the tap to
      ``chain[0]``, ``chain[0]`` to ``chain[1]``, and so on (e.g. ``Cont``
      then ``Metal1``). Same-layer touching shapes join as well.

    Anything not in this chain is *not modelled* and never joins two nets:
    a checked-layer polygon with no tap is its own net, and two polygons
    tied only through a layer outside ``chain`` read as different nets (so
    the rule errs toward flagging, never silently toward passing). Each
    deck documents its own unmodelled list next to the rule.
    """

    tap_and: tuple[tuple[int, int], ...]
    chain: tuple[tuple[int, int], ...]

    def __post_init__(self) -> None:
        if not self.tap_and:
            raise ValueError("tap_and must name at least one layer")
        if not self.chain:
            raise ValueError("chain must name at least one layer")

    def layers(self) -> tuple[tuple[int, int], ...]:
        """Every non-checked layer this spec reads, in declaration order."""
        return (*self.tap_and, *self.chain)


@dataclass(frozen=True)
class DrcRule:
    """One rule in a DRC deck.

    ``layer`` and ``other_layer`` are ``(layer, datatype)`` pairs. ``check``
    selects which ``klayout.db.Region`` check primitive to run (or, for
    ``"comp_coverage"`` -- issue #3587 -- or ``"tap_distance"`` -- issue
    #3607 -- a region rule described by ``region_spec``, see
    :class:`CompCoverageSpec` / :class:`TapDistanceSpec`):
    ``"width"`` / ``"space"`` / ``"notch"`` / ``"isolated"`` are single-layer
    checks; ``"separation"`` / ``"enclosing"`` / ``"enclosed"`` / ``"overlap"``
    are two-layer checks and require ``other_layer``; ``"area"``, ``"density"``,
    and ``"antenna"`` (issue #812) are a third shape entirely -- see their own
    fields below and ``drc.py``'s ``_run_area_check``/``_run_density_check``/
    ``_run_antenna_check`` for why they cannot reuse ``threshold_dbu`` or the
    ``EdgePairs``-shaped result the checks above return.
    ``"ongrid"`` and ``"angle"`` (issue #2642) are single-layer *vertex*
    checks rather than distance checks -- they measure where a polygon's
    corners sit, not how far apart its edges are -- and use
    ``grid_um``/``angle_limit_deg`` below instead of ``threshold_dbu``; see
    ``drc.py``'s ``_run_grid_check``/``_run_angle_check``.
    ``"isolated"`` (``Region.isolated_check``, issue #1654) measures spacing
    between *different* polygons of a merged region only -- unlike
    ``"space"`` (``Region.space_check``), it never flags a concave notch
    carved into a single polygon. Use it for a rule transcribed from a
    source rule whose real semantics is "isolated"/"distinct polygon"
    spacing (as opposed to "space", which also bounds intra-polygon
    notches) -- see ``sky130.py``'s ``nwell.space.1`` for a worked example.
    ``threshold_dbu`` is the rule's distance threshold expressed in database
    units of the deck's own *nominal* dbu (see each deck module's ``NOMINAL_DBU_UM``
    constant — e.g. sky130 and gf180mcu are both authored against ``dbu_um = 0.001``,
    i.e. 1 nm per unit).

    For ``"enclosing"`` (``layer`` encloses ``other_layer``) and ``"enclosed"``
    (``layer`` is enclosed by ``other_layer``), ``run_drc()`` reports more than
    the raw ``Region.enclosing_check``/``enclosed_check`` edge-pair violations:
    it additionally flags any part of an interacting enclosed shape that
    escapes the enclosing layer entirely (zero overlap, not just insufficient
    margin) under this same rule ``id`` -- see ``docs/cli/drc.md``'s
    "``\"enclosing\"``/``\"enclosed\"`` also catch zero-overlap escapes"
    section and ``drc.py``'s ``_run_check`` (#318).

    ``require_containment`` (issue #2726) opts an ``"enclosing"``/``"enclosed"``
    rule into *required full containment* of its **cut** side -- the
    ``other_layer`` of an ``"enclosing"`` rule, the ``layer`` of an
    ``"enclosed"`` rule. Every merged cut shape, anywhere in the checked cell
    (hierarchy included), must lie entirely inside the merged conductor on the
    other side; whatever escapes is reported under this rule's ``id`` as a
    polygon violation (``cut - conductor``), with no ``interacting`` pre-filter.
    A cut that touches the conductor only by an edge or a sliver, or lies
    wholly outside it (or inside a hole of it), therefore fails. Exact
    boundary coincidence passes. ``threshold_dbu`` still applies as an
    ordinary margin; ``0`` means pure geometric containment. Use it only for
    a *single-population* cut layer (a ``ViaN`` that must always land on both
    adjacent metals); leave it ``False`` (the default) for a cut layer shared
    by disjoint populations (e.g. gf180mcu Contact vs Poly2/Comp), which keeps
    the interaction-scoped #318 behaviour. When cuts exist but the conductor
    layer is absent from the stream, the rule is *checked* against an empty
    conductor (every cut is reported); when no cut shape exists the rule is
    skipped/inapplicable as usual. Valid only on ``"enclosing"``/``"enclosed"``
    rules with an ``other_layer`` and no ``derived_layer``; ``run_drc()`` raises
    :class:`~klayout_tools.drc.DrcError` otherwise.

    ``derived_layer``, when set (issue #345), replaces the *region actually
    checked* on the ``layer``/enclosing side of the rule with a computed
    :class:`DerivedLayer` (a sized/boolean combination of two drawn layers)
    instead of ``layer``'s own raw drawn shapes -- see :class:`DerivedLayer`
    for the derivation and why this exists. ``layer`` remains required and is
    still used for reporting (``violations[].layer``, ``coverage``); it is
    independent of ``derived_layer.base``/``intersect_with``, which name the
    two real drawn layers actually read to compute the checked region.
    ``None`` (the default) means ``layer``'s own raw shapes are checked
    directly, exactly as before this field existed. Which derivation is
    applied is :attr:`DerivedLayer.mode`'s job -- including the
    ``"overlapping"``/``"not_interacting"`` marker-scoped modes (issue
    #1110) that let a ``_LV``/``_MV``-style rule *pair* split one drawn
    layer's polygons by a voltage-domain marker instead of applying one
    column's threshold to all of them.

    ``threshold_dbu`` is **not** used directly against a layout's shapes: ``run_drc()``
    scales it by the ratio of the deck's ``NOMINAL_DBU_UM`` to the layout's actual
    ``dbu`` before passing it to the ``Region.*_check()`` primitives, so a deck's rules
    give identical results regardless of the database unit the input stream happens to
    be written at (see ``docs/cli/drc.md``).

    Rule ``id`` values are a stable, public contract once shipped — never
    renumber or repurpose one (see ``docs/cli/drc.md``).

    ``scope`` (issue #566) is a machine-readable identifier for the *official*
    DRM section or rule-id family this rule implements/approximates -- the
    coverage-reporting analogue of the prose citation each rule's own comment
    already carries (see each deck module's per-rule ``# DRM ...`` / official
    rule-id comments). ``run_drc()`` aggregates every non-empty ``scope``
    across a deck's rules into ``coverage.deck_scope`` (deduplicated, sorted),
    so a caller can diff "what this curated deck claims to implement" against
    the source DRM's own table of contents -- a coarser, section-level
    question ``coverage.layers_in_stream_without_rules``'s per-layer view
    cannot answer (see ``docs/cli/drc.md``'s "Coverage" section). For a deck
    that cites numbered DRM sections in its rules' comments (e.g. gf180mcu's
    "7.5 Comp", "7.13 Metaln"), ``scope`` is that section string, shared by
    every rule transcribed from it. For a deck whose source has no such
    section numbering, only a flat official rule-id namespace (e.g. sky130's
    ``sky130.lydrc``/``sky130A_mr.drc``, whose ids are dotted like
    ``"li.1"``/``"m1.2"``), ``scope`` is that namespace's own dotted prefix
    (e.g. ``"li"``, ``"m1"``) shared by every rule in the same family --
    the "rule-id prefix" alternative the issue's own proposal names. Defaults
    to ``""`` (unscoped), which contributes nothing to ``coverage.deck_scope``
    -- a deck rule that predates this field, or that intentionally declines to
    claim a specific DRM scope, extracts exactly as it did before the field
    existed.

    ``provenance`` (issue #747) is a machine-readable, **per-rule** citation of the
    exact upstream source line/table row this rule was transcribed from -- see
    :class:`RuleProvenance` for its fields and how it differs from the
    deck-level-aggregated ``scope`` above (short version: ``scope`` answers "what DRM
    section/rule-id family does this deck claim," shared by many rules; ``provenance``
    answers "what exact upstream file and official rule id did *this* rule come from,"
    unique per rule). ``None`` (the default) means no structured provenance has been
    backfilled for this rule yet -- the prose citation in its own inline comment remains
    the only record, exactly as for every rule before this field existed.

    ``area_min_dbu2`` / ``area_max_dbu2`` (issue #812) are the fields
    ``check="area"`` uses instead of ``threshold_dbu``: a minimum and/or
    maximum polygon area, in **square** database units of the deck's own
    nominal dbu -- ``run_drc()`` rescales each by ``dbu_scale ** 2`` (the
    *squared* ratio of the deck's nominal dbu to the layout's actual one),
    not the plain ``dbu_scale`` every linear-distance check above uses,
    since an area scales with the square of a linear rescaling. Both
    default to ``None``; at least one must be set for an ``"area"`` rule
    (``run_drc()`` raises :class:`~klayout_tools.drc.DrcError` for an
    ``"area"`` rule with neither set) -- a rule needs only a floor (a
    minimum-area rule, e.g. sky130's ``met2.area.1``, transcribed from
    ``m2.6``), only a ceiling, or both. Driven by
    ``klayout.db.Region.with_area(min_area, max_area, inverse=True)``,
    which returns exactly the *violating*
    polygons (area below the minimum or at/above the maximum) directly --
    unlike every check above, this returns a ``Region`` (polygons), not an
    ``EdgePairs`` collection, so ``run_drc()`` reports each returned polygon
    as its own violation the same way it already does for the
    ``"enclosing"``/``"enclosed"`` zero-overlap-escape term (see
    ``_run_area_check`` in ``drc.py``). ``other_layer``/``derived_layer`` are
    unused for this check kind.

    ``density_window_um`` / ``density_min`` / ``density_max`` (issue #812)
    are the fields ``check="density"`` uses: no native ``Region`` primitive
    computes windowed area density, so ``run_drc()`` tiles the checked
    layer's own drawn extent (``region.bbox()``, *not* a chip-boundary
    layer this engine has no concept of) into non-overlapping
    ``density_window_um`` x ``density_window_um`` squares and flags any
    window whose covered-area fraction falls outside ``[density_min,
    density_max]`` (either bound may be ``None`` for "no floor"/"no
    ceiling", but at least one must be set). ``density_window_um`` is a real
    physical window size in micrometres, rescaled against the *layout's
    own* ``dbu`` directly at run time -- like ``DerivedLayer.sized_by_um``,
    **not** like ``threshold_dbu``, which is expressed in the deck's
    nominal dbu and rescaled by ``dbu_scale`` instead (there is no natural
    "nominal window size" the way there is a nominal distance threshold).
    A remainder narrower than one whole window at the checked extent's
    right/top edge is not tiled and so not checked -- a documented
    approximation of this first cut, not a defect (see ``docs/cli/drc.md``).
    All three default to ``None``; ``other_layer``/``derived_layer`` are
    unused for this check kind.

    ``threshold_max_dbu`` (issue #2370) is the *upper* bound half of a
    fixed-size rule, in database units of the deck's own nominal dbu exactly
    like ``threshold_dbu`` (and rescaled by the same ``dbu_scale``). It is
    valid only alongside ``check="width"``, where it turns the rule from a
    minimum-width lower bound into a full min **and** max size check: a
    published rule such as gf180mcu's ``CO.1`` ("min/max contact size ->
    0.22um", i.e. contacts are a *fixed* 0.22 x 0.22 um square) or ``Vn.1``
    (a fixed 0.26 x 0.26 um via) bounds the feature from both sides, and
    ``Region.width_check`` -- like every other ``Region`` check primitive --
    only ever reports the lower-bound half. ``None`` (the default) leaves a
    ``"width"`` rule exactly as it behaved before this field existed:
    minimum-width only.

    The max half is **not** an inverted ``width_check``. A "width" in the
    ``width_check`` sense is the distance between two *facing* edges, so
    an over-long contact bar (0.22 x 2 um) has a perfectly legal 0.22 um
    facing-edge width and would never be reported by any width-based upper
    bound -- yet it is exactly the geometry ``CO.1`` forbids. ``run_drc()``
    therefore measures the max half as a **bounding-box size** bound:
    ``klayout.db.Region.with_bbox_max(0, max + 1, inverse=True)``, which
    returns the merged polygons whose *larger* bounding-box dimension
    exceeds ``threshold_max_dbu`` -- flagging an oversized square, an
    elongated bar, and an L-shaped cut alike, while leaving a
    correctly-sized square (whose bbox is exactly the threshold) clean. Like
    ``"area"``'s ``with_area``, this returns violating *polygons* (a
    ``Region``), not an ``EdgePairs`` collection, so each is reported as its
    own violation under the same rule ``id`` and the same ``check: "width"``
    string -- additive to the minimum-width edge pairs, the same way the
    ``"enclosing"``/``"enclosed"`` zero-overlap escape term already is (see
    ``_run_width_max_check`` in ``drc.py``). Because the bound is measured
    on the bounding box, a *non-axis-aligned* cut (e.g. a 45-degree-rotated
    square) is measured by its axis-aligned envelope and so is flagged
    somewhat conservatively -- acceptable for the fixed-size cut/via rules
    this exists for, whose official geometry is an axis-aligned square.

    ``antenna_ratio_max`` (issue #812) is the field ``check="antenna"``
    uses: the maximum allowed ratio of ``layer``'s total merged area to
    ``other_layer``'s (required, like every other two-layer check kind).
    **This is a flat, connectivity-free geometric approximation of a real
    antenna/process-antenna-area-ratio (PAAR) check, not a net-aware one** --
    a true antenna check accumulates conductor area *per net*, reset at
    each via level, which this purely-geometric engine cannot compute
    without net extraction (a different code path, ``extract.py``, not
    wired into ``drc.py``). Instead, ``run_drc()`` sums ``layer``'s and
    ``other_layer``'s merged area across the *whole checked cell* (no
    per-net split) and reports a single flat violation when their ratio
    exceeds ``antenna_ratio_max`` -- or when ``layer`` has nonzero area but
    ``other_layer`` has none at all (an undefined/infinite ratio, always a
    violation when ``layer`` is present). Mirrors how ``"enclosing"``/
    ``"enclosed"`` already document their own approximation of the official
    rule they check (see this class's docstring above and
    ``docs/cli/drc.md``); a future golden-pair author must not assume more
    precision than this primitive actually has. Defaults to ``None``, and
    ``run_drc()`` raises :class:`~klayout_tools.drc.DrcError` for an
    ``"antenna"`` rule that leaves it unset or omits ``other_layer``.

    ``grid_um`` (issue #2642) is the field ``check="ongrid"`` uses: the
    manufacturing grid, in micrometres, every vertex of ``layer``'s merged
    polygons must land on. It is a **real physical distance rescaled
    against the layout's own ``dbu``** at run time -- like
    ``density_window_um``/:attr:`DerivedLayer.sized_by_um`, and *unlike*
    ``threshold_dbu``, which is expressed in the deck's nominal dbu and
    rescaled by ``dbu_scale``: a manufacturing grid is a property of the
    process, not of the database unit a stream happens to be written at, so
    0.005um must stay 0.005um whatever ``layout.dbu`` is. Driven by
    ``klayout.db.Region.grid_check(gx, gy)`` -- the exact primitive the PDK
    decks' own DRC-DSL ``layer.ongrid(g)`` compiles to -- which returns an
    ``EdgePairs`` collection holding one degenerate (single-point) edge pair
    per off-grid vertex, so each off-grid vertex is reported as its own
    violation through the same edge-pair path every distance check already
    uses. ``other_layer``/``derived_layer``/``threshold_dbu`` are unused for
    this check kind (``run_drc()`` raises
    :class:`~klayout_tools.drc.DrcError` for an ``"ongrid"`` rule that
    leaves ``grid_um`` unset or sets it non-positive).

    ``angle_limit_deg`` (issue #2642) is the field ``check="angle"`` uses:
    the minimum *interior* corner angle, in degrees, ``layer``'s merged
    polygons may have. A corner whose interior angle is **strictly less
    than** this value is a violation; a corner exactly at it is legal (so
    ``angle_limit_deg=45.0`` permits a 45-degree chamfer and flags anything
    sharper, and ``90.0`` permits only right-angle-or-blunter corners, i.e.
    rejects every acute corner). Driven by
    ``klayout.db.Region.with_angle(0.0, angle_limit_deg, False)``, which is
    what the PDK decks' own ``layer.with_angle(0 .. limit)`` on a polygon
    layer evaluates: a half-open ``[0, limit)`` interior-angle interval,
    returning an ``EdgePairs`` collection holding the two edges forming each
    offending corner. A 30-degree-off-axis edge meeting another at 100
    degrees passes a 90-degree corner bound. An unset limit or one outside
    ``(0, 180]`` raises :class:`~klayout_tools.drc.DrcError`.

    ``orientation_step_deg`` is the direction step for ``check="edge_orientation"``:
    90 permits axis-aligned edges and 45 also permits both diagonals. Each
    boundary edge of the merged layer outside those directions is one violation.

    ``"net_space"`` (issue #3572) is a net-aware spacing check: like ``"space"`` it
    measures ``layer`` against itself at ``threshold_dbu``, but reports only facing
    edges of polygons on *different* nets, as decided by ``net_spec``
    (:class:`NetSpaceSpec`, required). An isolated polygon (no tap) is its own net.

    ``requires_any_layer`` (issue #2634) skips this rule entirely -- the
    same ``coverage.rules_skipped`` path a missing ``layer``/``other_layer``
    already uses -- unless at least one of the listed ``(layer, datatype)``
    pairs has **any** shapes anywhere in the layout stream being checked
    (tested the same way ``layer``'s own presence is: ``Layout.find_layer``
    resolving to a real index, not merely declared-but-empty). It exists for
    a rule whose official DRM scope is *context-gated* by a layer the rule's
    own checked region never reads geometrically -- unlike
    ``derived_layer.intersect_with``, which both reads a second layer's
    shapes *and* feeds them into the checked region, ``requires_any_layer``
    only gates whether the rule applies at all; it contributes nothing to
    ``coverage.deck_layers``/``layers_checked``, since no shape of these
    layers is ever measured.

    The motivating case is gf180mcu's ``pplus.enclosing.comp.1`` (DRM "7.9
    Pplus" rule ``PP.5b``). The official ``rule_decks/pplus.drc`` does not
    apply one flat 0.16um extension requirement to every ``PCOMP`` shape:
    ``PP.5b`` itself only covers ``Pplus`` edges "(1) Inside NWELL (2)
    outside LVPWELL but inside DNWELL" (``pp5b_pplus =
    pp5b_pplus_slct.and(nwell).join(pp5b_pplus_slct.not(lvpwell).and(dnwell))``);
    a ``PCOMP`` shape with **no** ``Nwell``/``Dnwell`` context anywhere falls
    instead under ``PP.5di``/``PP.5dii`` ("outside DNWELL"), whose own
    threshold is only 0.02um unless the shape sits within 0.429um of a pure
    (non-``Dnwell``-overlapping) ``Nwell`` -- the common case for an
    ordinary poly-resistor's P+ substrate tap, which this curated deck has
    no :class:`DerivedLayer` mode to express (it would need a three-input,
    proximity-sized derivation, not a sized/boolean combination of two
    layers). Verified directly: a synthetic ``PCOMP`` tap extended by
    exactly 0.11um of ``Pplus`` (below the flat 0.16um this deck checked
    pre-#2634), with no ``Nwell``/``Dnwell``/``Lvpwell`` drawn anywhere,
    reports **zero** findings against a real, locally fetched
    ``rule_decks/pplus.drc`` (the identical geometry mirrored onto
    ``Nplus``/``NCOMP`` *does* report 4 ``NP.5b`` findings, confirming the
    asymmetry is real: ``NP.5b``'s own two sub-cases -- "(1) inside LVPWELL
    (2) outside Nwell and DNWELL" -- both resolve to the *same* 0.16um
    value, so ``nplus.enclosing.comp.1`` needs no equivalent gate). Setting
    ``requires_any_layer=((21, 0), (12, 0))`` (``Nwell``, ``Dnwell``) on
    ``pplus.enclosing.comp.1`` skips the strict check when neither layer
    is present. If either is present, ``extension_spec`` selects the PCOMP
    edge portions for the appropriate sub-case (#7969). See the rule in
    ``decks/gf180mcu.py`` for remaining approximations.
    Defaults to ``None``: no gate, so a rule skips only on a missing input layer.

    ``voltage_independent`` (issue #2369) opts a rule out of
    ``run_drc()``'s ``coverage.voltage_domain_warnings`` gate (issue #552/
    #1110, see ``drc.py``). That gate warns when geometry inside an
    unmodelled voltage marker (gf180mcu's ``Dualgate``, 55/0) was checked by
    a rule that ignores the marker -- i.e. one that may have applied the
    *wrong column* of a multi-column DRM table. Set this only for a rule
    whose source table publishes **one** column, so no other column exists
    to have been read by mistake: gf180mcu's ``7.8 Nplus``/``7.9 Pplus``
    implant tables are the first such case (their CSVs carry a single
    ``LAYOUT RULE`` value per row, unlike ``7.5 Comp``'s ``3.3V``/``5V/6V``
    or ``7.7 Poly2``'s ``3.3V``/``5V``/``6V`` pairs), and the PDK's own
    executable ``rule_decks/{nplus,pplus}.drc`` conditions none of those
    rules on ``dualgate``/``v5_xtor`` either. Defaults to ``False`` -- the
    conservative value every pre-existing rule keeps, so the gate's
    behaviour is unchanged for them.

    ``other_layer_selection`` (issue #2688) narrows the ``other_layer`` side of a
    two-layer rule to a whole-polygon sub-population of that drawn layer, the same way a
    ``.not(...)``-free official selector does. ``"squares"``: ``other_layer``'s *merged*
    polygons filtered by ``klayout.db.Region.squares()`` -- the complement of the
    DRC-DSL ``non_squares`` selector sg13g2's runset uses to split square contacts from
    contact bars (``contbar = cont_nseal.non_squares; cont_sq =
    cont_nseal.not(contbar)``, ``ihp-sg13g2.drc``). A contact bar (or any non-square
    merged contact shape) is therefore neither measured for margin nor reported by the
    #318 zero-overlap escape term of a rule using this selection -- matching ``Cnt.c``,
    which never applied to bars (those are ``CntB.*``'s job). ``"not_butted"`` (issue
    #7970) drops, on a ``derived_layer`` rule, every ``other_layer`` polygon touching a
    butted diffusion pair, gf180mcu's NP.3/PP.3 operand; see
    :mod:`klayout_tools.drc_butted_diffusion`. ``None`` (the default, every pre-existing
    rule) reads ``other_layer``'s full drawn shapes exactly as before this field
    existed. Any other value is a deck-authoring mistake
    :func:`~klayout_tools.drc.run_drc` rejects loudly with the rule id.

    ``layer_selection`` (issues #2943, #3139) is the same ``"squares"``
    selector applied to the rule's own primary ``layer`` (``cont_sq`` for
    sg13g2's ``Cnt.a``/``Cnt.b``): contact bars, and rows of abutting
    contacts that merge into a strip, are left to the ``CntB.*`` family
    rather than measured as one oversized contact. ``None`` (the default)
    checks the full drawn layer. Sky130 ordinary-cut selectors apply the licon.1
    and ct.1_a/b exemptions (#2835). All selectors exclude ``derived_layer``.

    ``report_escapes`` (issue #3001) controls the #318 zero-overlap escape
    term of an ``"enclosing"``/``"enclosed"`` rule. ``True`` (the default,
    every pre-existing rule) also reports whatever part of the enclosed
    layer lies outside the enclosing layer. ``False`` reports only the
    marginal facing-edge shortfall -- exactly the DRC-DSL ``a.enclosed(b, d)``
    statement, which has no escape term. Use it where the source rule
    measures an *extension* and the enclosed layer is legitimately wider than
    the enclosing one in other directions (gf180mcu's ``SB.10``: poly must
    extend 0.22um past the SAB edge, while the SAB routinely overhangs the
    poly sideways). Meaningless, and ignored, for every other check kind.

    ``approximations`` (#5805) declares known fidelity gaps as ``{"class",
    "description"}`` records. ``coverage.approximated_rules`` includes them for
    checked rules, even with zero violations. ``runset_note`` is reported for
    rules that produced a finding. ``None`` declares no approximations.

    ``other_layer_subtract`` (#7954) names layers carved out of the
    ``other_layer`` region before the check, escape term included: gf180mcu's
    ``comp.enclosing.contact.1`` checks ``Contact`` minus ``SramCore`` (108/5),
    the foundry ``contact.not(sramcore)``. An absent layer is an empty region
    and never skips the rule; without ``other_layer`` it is a ``DrcError``.
    ``DerivedLayer.subtract`` (#11308) is the same carve on a derived region, and
    ``other_derived_layer`` a derived second operand in place of ``other_layer``:
    both are for a rule whose two operands are boolean combinations of layers.
    """

    id: str
    description: str
    layer: tuple[int, int]
    check: str
    threshold_dbu: int
    other_layer: tuple[int, int] | None = None
    derived_layer: DerivedLayer | None = None
    scope: str = ""
    provenance: RuleProvenance | None = None
    area_min_dbu2: int | None = None
    area_max_dbu2: int | None = None
    density_window_um: float | None = None
    density_min: float | None = None
    density_max: float | None = None
    antenna_ratio_max: float | None = None
    grid_um: float | None = None
    angle_limit_deg: float | None = None
    threshold_max_dbu: int | None = None
    voltage_independent: bool = False
    requires_any_layer: tuple[tuple[int, int], ...] | None = None
    require_containment: bool = False
    other_layer_selection: str | None = None
    layer_selection: str | None = None
    region_spec: (
        CompCoverageSpec
        | TapDistanceSpec
        | OperandSpec
        | PolyResSpec
        | ButtedDiffusionSpec
        | None
    ) = None
    net_spec: NetSpaceSpec | None = None
    report_escapes: bool = True
    # Issue #4520: how the PDK's own runset treats this rule, surfaced as
    # `runset_correspondence` in a report only when the rule fires. Keys:
    # `implemented_by_pdk_runset` (bool), `runset_file`, `pdk_revision`, `note`.
    runset_note: dict[str, Any] | None = None
    text_exempt: Any = None  # `drc_text_exempt.TextMarkerDeviceSpec` (#5442)
    approximations: list[dict[str, str]] | None = None
    other_layer_subtract: tuple[tuple[int, int], ...] = ()
    band_spec: Any = None  # `drc_edge_band.EdgeBandSpec` -- thresholds by depth (#7955)
    butted_spec: Any = None  # `drc_butted_diffusion.ButtedEdgeSpec` -- butted edges
    extension_spec: Any = None  # `drc_implant_extension.ImplantExtensionSpec` (#7969)
    via_side_overlap_spec: Any = None  # `drc_via_side_overlap.ViaSideOverlapSpec`
    orientation_step_deg: int | None = None
    opposite_pair_cut_dbu: int | None = None  # licon.7's opposite-edge form (#10366)
    eol_overlap_spec: Any = None  # `drc_eol_overlap.EolOverlapSpec`
    other_derived_layer: DerivedLayer | None = None


class UnknownDeckError(Exception):
    """Raised by :func:`get_deck` / :func:`get_layer_names` for an unknown deck name."""
