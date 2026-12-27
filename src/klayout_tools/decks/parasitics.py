"""Parasitics domain for the ``decks`` package: the curated lumped-RC
coefficient tables for ``klt extract --parasitics``.

Split out of ``decks/__init__.py`` (issue #1821) as a self-contained
domain: :class:`LayerRC` (per-conductor-role sheet-resistance/capacitance
coefficients) and :class:`ParasiticsDeck` (the per-PDK-family collection of
them), plus the two lookup-failure exceptions
:func:`~klayout_tools.decks.get_extraction_deck`/
:func:`~klayout_tools.decks.get_parasitics_deck` raise --
:class:`UnknownExtractionDeckError` and :class:`InvalidDeckOptionError`.
Neither type here references the DRC rule domain (``rules.py``) or the
extraction device domain (``extraction.py``).

The registry/lookup functions that use these types
(:func:`get_extraction_deck`, :func:`get_parasitics_deck`, etc.) stay in
``decks/__init__.py``, which re-exports the deck types below so existing
``from klayout_tools.decks import X`` call sites are unaffected. The helpers
added since -- ``device_deck_options``, ``resolve_parasitic_corner``,
``corner_deck``, :data:`POLY_ROLE` and :func:`cross_layer_role_order` -- are
imported from this module by their callers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

NOMINAL_CORNER = "nominal"
HIGH_CORNER = "high"
LOW_CORNER = "low"
RESISTANCE_CORNERS = (NOMINAL_CORNER, HIGH_CORNER, LOW_CORNER)


def _corner_value(
    corner: str, nominal: float, high: float | None, low: float | None
) -> float | None:
    if corner == NOMINAL_CORNER:
        return nominal
    if corner == HIGH_CORNER:
        return high
    if corner == LOW_CORNER:
        return low
    raise ValueError(
        f"unknown resistance corner '{corner}' "
        f"(available: {', '.join(RESISTANCE_CORNERS)})"
    )


@dataclass(frozen=True)
class LayerRC:
    """First-order lumped-RC parasitic coefficients for one conductor role.

    A curated, per-PDK numeric table for ``klt extract --parasitics`` -- the
    parasitics analogue of :class:`DrcRule`'s curated width/space table and
    the SPICE model-binding table (``klayout_tools.pdk_models``), sourced
    from each PDK's *public* process/DRM data (never NDA'd, matching this
    repo's open-PDK-only rule). Three coefficients per conductor role:

    - ``sheet_res_ohm_sq`` -- sheet resistance, ohms per square. Combined
      with a per-net square count (summed over the role's connected
      conductor fragments, each estimated from its own area and perimeter
      and, where its terminals imply a current direction, along that
      direction -- see ``klayout_tools.extract_parasitics._region_n_squares``)
      to give one lumped series resistance per net.
    - ``cap_area_ff_um2`` -- parallel-plate capacitance to substrate,
      femtofarads per square micrometre of the net's area on this layer.
    - ``cap_perim_ff_um`` -- sidewall/fringe capacitance to substrate,
      femtofarads per micrometre of the net's perimeter on this layer.

    **These are representative, uncalibrated, order-of-magnitude starter
    values**, exactly like the DRC decks' "curated starter subset" scope
    (see ``docs/cli/drc.md`` -> "Coverage"). Parasitic-extraction accuracy
    tuning/calibration against silicon is an explicit non-goal of the first
    cut (issue #216's "Non-goals"); each family deck's ``PARASITICS``
    docstring cites the public source its numbers are drawn from.
    """

    sheet_res_ohm_sq: float
    cap_area_ff_um2: float
    cap_perim_ff_um: float
    # Interconnect-resistance corners (issue #3053), ohms per square, only
    # where the PDK publishes them (magic's ``variants (hrhc),(hrlc)`` =
    # high-R and ``(lrhc),(lrlc)`` = low-R blocks). ``None`` means the PDK
    # publishes no such corner for this role -- absent, never zero.
    sheet_res_high_ohm_sq: float | None = None
    sheet_res_low_ohm_sq: float | None = None

    def sheet_res(self, corner: str = NOMINAL_CORNER) -> float | None:
        """Sheet resistance (ohm/sq) at ``corner``; ``None`` if unpublished."""
        return _corner_value(
            corner,
            self.sheet_res_ohm_sq,
            self.sheet_res_high_ohm_sq,
            self.sheet_res_low_ohm_sq,
        )


@dataclass(frozen=True)
class CutRC:
    """Resistance of one via/contact cut layer (issue #3053).

    ``name`` is the PDK's own cut-layer name (magic ``contact`` row, e.g.
    ``m2c``). ``lower_metal_index`` is the index into the matching
    :class:`ExtractionDeck`'s ``metals`` stack of the lower metal level this
    cut lands on, so the cut joins ``metals[lower_metal_index]`` to
    ``metals[lower_metal_index + 1]`` (same index alignment as
    :attr:`ParasiticsDeck.metal_overlaps`).

    ``nominal_ohm`` is the per-cut resistance in ohms. ``high_ohm`` /
    ``low_ohm`` are the PDK's published high-R / low-R interconnect corners,
    ``None`` where unpublished. A published ``0.0`` is stored as published
    (the low-R corner of gf180mcu prices every cut at 0 ohm): ``klt power``
    treats a ``resistance_ohm: 0`` edge as an ideal short, so the value is
    meaningful and is neither clamped nor rejected here.
    """

    name: str
    lower_metal_index: int
    nominal_ohm: float
    high_ohm: float | None = None
    low_ohm: float | None = None

    def resistance(self, corner: str = NOMINAL_CORNER) -> float | None:
        """Per-cut resistance (ohm) at ``corner``; ``None`` if unpublished."""
        return _corner_value(corner, self.nominal_ohm, self.high_ohm, self.low_ohm)


@dataclass(frozen=True)
class CornerCapacitances:
    """The capacitance rows of one Magic ``variants`` corner block, in fF
    (Magic states aF; divided by 1000, as the nominal table is):
    ``area_ff_um2`` / ``fringe_ff_um`` one row for ``poly`` then each
    ``metals`` level; ``overlap_ff_um2`` one per adjacent metal pair
    (``metal_overlaps`` order); ``sidewall_ff_um`` one per metal level
    (``metal_sidewalls`` order).
    """

    area_ff_um2: tuple[float, ...]
    fringe_ff_um: tuple[float, ...]
    overlap_ff_um2: tuple[float, ...]
    sidewall_ff_um: tuple[float, ...]


#: A deck's named Magic extraction styles: each style's name maps to the
#: resistance corner its ``variants`` block selects (``high`` or ``low``, a
#: :data:`RESISTANCE_CORNERS` name) and that block's capacitance rows.
CornerStyles = Mapping[str, tuple[str, CornerCapacitances]]


#: The one non-metal conductor role a :class:`CrossLayerRC` pair can name.
#: Every other role is an ``int``: a :class:`ParasiticsDeck` ``metals`` index.
POLY_ROLE = "poly"

#: A conductor role in a :class:`CrossLayerRC` pair: ``"poly"`` or a
#: ``metals`` index (``0`` is ``metals[0]``, sky130's ``li1``).
CrossLayerRole = str | int


def cross_layer_role_order(role: CrossLayerRole) -> int:
    """Sort key for a cross-layer coupling role: ``"poly"`` sorts before
    every metal level (it is the lowest conductor in the stack), then each
    ``metals`` index ascending. Two roles are a canonical, unordered pair
    once sorted by this key."""
    return -1 if role == POLY_ROLE else int(role)


@dataclass(frozen=True)
class CrossLayerRC:
    """Lateral (sidewall) coupling between two conductors on *different*
    layers (issue #11237).

    ``role_a``/``role_b`` name the pair's two conductor roles, unordered:
    ``"poly"`` is the poly role and an ``int`` a ``ParasiticsDeck.metals``
    index, the same index convention ``metal_overlaps``/``metal_sidewalls``
    use. The two must differ -- coupling between two nets on one layer is
    what ``metal_sidewalls`` curates.

    ``cap_ff_um`` is femtofarads per micrometre of facing-edge length
    between two *distinct* nets' conductors on the two roles.
    ``lookback_um`` is how far apart (edge to edge, in micrometres) the two
    shapes may be and still couple: only edges strictly closer than it are
    charged. Unlike ``metal_overlaps`` this term is additive: it is not
    deducted from either net's ground capacitance, like ``metal_sidewalls``.

    The poly side is the gate-subtracted poly region the ground pass
    measures (issue #226), so a poly edge running along a transistor's gate
    over diffusion is not a facing edge here -- only field poly is.

    **No built-in deck curates a row.** The decks transcribe magic's
    ``defaultsidewall`` (same plane) and ``defaultoverlap``; no verified
    public value exists for the side-by-side term between two planes, so
    ``klt extract --critical-net`` reports every uncurated role pair in
    ``parasitics.cross_layer_pairs_without_coefficient`` instead of letting
    it read as zero.
    """

    role_a: CrossLayerRole
    role_b: CrossLayerRole
    cap_ff_um: float
    lookback_um: float

    def __post_init__(self) -> None:
        if self.role_a == self.role_b:
            raise ValueError(
                "CrossLayerRC role_a and role_b must differ: coupling between "
                "two nets on one layer belongs in metal_sidewalls"
            )

    @property
    def roles(self) -> tuple[CrossLayerRole, CrossLayerRole]:
        """The pair's two roles in canonical order (see
        :func:`cross_layer_role_order`)."""
        role_a, role_b = sorted((self.role_a, self.role_b), key=cross_layer_role_order)
        return role_a, role_b


@dataclass(frozen=True)
class ParasiticsDeck:
    """Per-PDK-family first-order lumped-RC coefficient set for
    ``klt extract --parasitics`` (see ``docs/cli/extract.md`` -> "Parasitic
    (RC) extraction" and ``docs/design/lvs-extraction-spike.md`` -> "Addendum
    (#216)").

    One :class:`LayerRC` per conductor role the extraction pass tracks
    geometry for. ``metals`` is index-aligned with the matching
    :class:`ExtractionDeck`'s ``metals`` stack (so ``metals[0]``'s
    coefficients apply to whatever layer that deck's ``metals[0]`` is -- e.g.
    sky130's local-interconnect ``li1``, gf180mcu's ``Metal1``), which is why
    the coefficients are per-deck and per-metal-index rather than keyed by a
    universal role name. A ``None`` role (or a ``metals`` entry that is
    ``None``) contributes no parasitics for that role.

    ``metal_overlaps`` (issue #760, Extract Stage 2a) curates the *vertical*
    plate-overlap coupling coefficient for each **adjacent** pair of
    ``metals`` levels -- entry ``i`` is the coefficient between
    ``metals[i]`` (the lower plate) and ``metals[i+1]`` (the upper plate),
    transcribed from each PDK's own public magic tech file's
    ``defaultoverlap`` entries (femtofarads per square micrometre of
    overlapping area, the same aF/um^2 -> fF/um^2 convention as
    ``cap_area_ff_um2``). A fully-populated table has ``len(metals) - 1``
    entries; a shorter tuple, or an explicit ``None`` entry, means that pair
    has no curated coupling coefficient -- see
    ``klayout_tools.extract._describe_parasitics_overlap_gaps`` (the
    ``metals_without_coefficient``-style gap report for this table, issue
    #547's pattern extended to overlap coupling) for how that is surfaced
    rather than silently zeroed. Empty by default so a deck that never
    populates this field behaves exactly as before this field existed
    (ground capacitance only, `--parasitics`'s pre-#760 behaviour).

    ``metal_sidewalls``/``metal_sidewall_lookback_um`` (issue #976, Epic
    #709 Phase 2a) curate the *lateral* (same-layer, sidewall) coupling
    coefficient family -- magic's ``defaultsidewall`` -- the one named as
    the still-absent follow-on to ``metal_overlaps`` in
    ``docs/design/extract-fidelity-roadmap.md``'s "Stage 2b". Both are
    index-aligned with ``metals`` (entry ``i`` describes ``metals[i]``'s own
    same-layer coupling, unlike ``metal_overlaps``' adjacent-*pair*
    indexing). ``metal_sidewalls[i]`` is femtofarads per micrometre of
    facing-edge length between two *distinct* nets' conductors on level
    ``i`` within ``metal_sidewall_lookback_um[i]`` micrometres of each other
    -- the same aF/um -> fF/um transcription convention ``cap_perim_ff_um``
    uses, from magic's own public tech file's ``defaultsidewall`` *first*
    parameter (nominal process corner). ``metal_sidewall_lookback_um[i]`` is
    deliberately **twice this deck's own same-layer minimum-spacing DRC
    rule** for level ``i`` (e.g. sky130's ``met1.space.1``), not a
    transcription of magic's own ``defaultsidewall`` *second* parameter --
    that parameter's exact distance/scaling semantics are an open question
    flagged in the roadmap doc (open question #1) rather than guessed at
    here. Exactly the bare minimum spacing was tried first and rejected: a
    ``separation_check(d)``-style query only reports edges *closer than*
    ``d``, so a 1x lookback can only ever fire on a DRC-*illegal* layout,
    making it a near-no-op on any real, DRC-clean design -- see
    ``decks/sky130_parasitics.py``'s own ``metal_sidewall_lookback_um`` comment
    for the
    measured ``gcd`` corpus evidence behind the 2x choice. Unlike
    ``metal_overlaps`` (unconditional across every net pair on the whole
    layout, issue #760), lateral coupling is only ever computed for a net
    pair where at least one side is named in a caller's ``critical_nets``
    request (``klt extract --critical-net``) -- see
    ``klayout_tools.extract._compute_parasitics``'s docstring for why a
    full-layout lateral pass is deliberately out of this issue's scope.
    Neither table deducts the matching charge from either net's substrate
    fringe term (unlike ``metal_overlaps``' ground-charge deduction) -- see
    that same docstring's "known simplification" note. Both empty by default,
    so a deck that never populates them (or a run that never names a
    ``critical_nets`` entry) behaves exactly as before this field existed.

    ``cross_layer_sidewalls`` (issue #11237) curates the same lateral term
    between two conductor roles on *different* layers that run side by side
    without overlapping -- a gate poly line beside a local-interconnect
    line, which neither ``metal_overlaps`` (overlap area only) nor
    ``metal_sidewalls`` (one layer at a time) sees. One :class:`CrossLayerRC`
    row per unordered role pair (``"poly"`` or a ``metals`` index against
    another), each with its own fF/um coefficient and lookback in um. The
    pass runs under the same ``critical_nets`` restriction as
    ``metal_sidewalls`` and is likewise additive (no ground deduction), so a
    pair that also couples vertically or on one layer gets one capacitor
    with the sum. Empty by default: no built-in deck curates a value, and
    every uncurated pair is listed in
    ``parasitics.cross_layer_pairs_without_coefficient`` instead.

    ``cuts`` (issue #3053) curates the per-cut resistance of each via/contact
    layer between adjacent ``metals`` levels, as :class:`CutRC` rows with
    nominal/high/low corners where the PDK publishes them. Cut resistances
    are per layer, not one scalar per deck (sky130's range from 0.38 to
    9.3 ohm). Empty by default, so a deck with no cut data behaves exactly as
    before this field existed; :func:`describe_cut_resistance_gaps` reports
    which levels are uncurated rather than leaving them silently zero. The
    high/low metal sheet-resistance corners live on :class:`LayerRC`.
    ``klt power --deck`` defaults a spec via's ``resistance_ohm`` from ``cuts``
    (issue #3400); ``klt extract --resistance-graph`` resolves each landing's
    per-cut resistance from the inter-metal and device contact rows.

    ``poly_contact`` (issue #6917) curates the per-cut resistance of the poly
    contact -- the cut joining ``poly`` to ``metals[0]`` (sky130's licon,
    gf180mcu's Contact) -- as one :class:`CutRC`. A separate field, not a
    ``cuts`` row: ``cuts`` is keyed by ``lower_metal_index`` between two
    *metals* of the stack, and poly is not one, so its ``lower_metal_index``
    is unused here. ``None`` (the default, and every deck that has not
    curated one) keeps a poly landing on the ``via_resistance_unknown``
    diagnostic rather than an assumed value. ``diffusion_contacts`` pairs each
    characterized MOS source/drain role (``nfet_sd`` or ``pfet_sd``) with its
    contact to ``metals[0]``. These rows are independent of diffusion sheet
    resistance and junction capacitance.
    """

    diffusion: LayerRC | None = None
    poly: LayerRC | None = None
    metals: tuple[LayerRC | None, ...] = ()
    metal_overlaps: tuple[float | None, ...] = ()
    metal_sidewalls: tuple[float | None, ...] = ()
    metal_sidewall_lookback_um: tuple[float | None, ...] = ()
    cross_layer_sidewalls: tuple[CrossLayerRC, ...] = ()
    cuts: tuple[CutRC, ...] = ()
    poly_contact: CutRC | None = None
    diffusion_contacts: tuple[tuple[str, CutRC], ...] = ()

    @property
    def cross_layer_roles(self) -> frozenset[CrossLayerRole]:
        """Conductors used by cross-layer rows, including those without ground R/C."""
        return frozenset(
            role for row in self.cross_layer_sidewalls for role in row.roles
        )

    @property
    def has_sidewall(self) -> bool:
        """Whether any level publishes a lateral coefficient, ``0.0`` included."""
        return any(value is not None for value in self.metal_sidewalls)


def describe_cut_resistance_gaps(
    deck: ParasiticsDeck, n_metals: int
) -> list[dict[str, int]]:
    """Adjacent metal-level pairs (of an ``n_metals`` stack) with no
    :class:`CutRC` row, the cut-resistance analogue of
    ``_describe_parasitics_overlap_gaps`` (issue #3053).

    One ``{"lower_metal_index": i, "upper_metal_index": i + 1}`` entry per
    gap, sorted by ``lower_metal_index``. A deck with no ``cuts`` at all
    reports every adjacent pair.
    """
    covered = {cut.lower_metal_index for cut in deck.cuts}
    return [
        {"lower_metal_index": i, "upper_metal_index": i + 1}
        for i in range(n_metals - 1)
        if i not in covered
    ]


class UnknownExtractionDeckError(Exception):
    """Raised by :func:`get_extraction_deck` for an unknown deck name."""


class InvalidDeckOptionError(Exception):
    """An unknown deck-option key or a value the deck does not accept."""

    prefix = ""
    fields: tuple[tuple[str, str], ...] = ()

    @classmethod
    def with_fields(
        cls, prefix: str, *fields: tuple[object, str]
    ) -> InvalidDeckOptionError:
        """Build the raw message from pairs of caller input and following prose.

        Retain the pairs so text rendering can escape just the inserted fields
        without searching the message for substrings (issue #10859).
        """
        # A saved report can supply a non-string JSON value. Keep its display
        # spelling in both the raw diagnostic and the fields for text rendering.
        text_fields = tuple((str(value), suffix) for value, suffix in fields)
        error = cls(prefix + "".join(value + suffix for value, suffix in text_fields))
        error.prefix = prefix
        error.fields = text_fields
        return error


def device_deck_options(options: Mapping[str, str] | None) -> Mapping[str, str] | None:
    """Device recognition uses its own options independently of RC extraction."""
    if options is None or "parasitic_corner" not in options:
        return options
    return {key: value for key, value in options.items() if key != "parasitic_corner"}


def corner_styles(name: str) -> CornerStyles:
    """The interconnect corner styles deck ``name`` publishes beyond ``nominal``.

    Empty for a deck whose corner blocks are not transcribed, so only
    ``nominal`` is accepted. Imported lazily: a deck module imports this one
    for the types its table is built from.
    """
    if name == "gf180mcu":
        from .gf180mcu_parasitics import CORNER_STYLES

        return CORNER_STYLES
    if name == "sky130":
        from .sky130_parasitics import CORNER_STYLES

        return CORNER_STYLES
    return {}


def corner_deck(
    nominal: ParasiticsDeck, styles: CornerStyles, corner: str
) -> ParasiticsDeck:
    """Apply the named Magic extraction style to ``nominal``'s coefficients.

    The style's resistance corner re-prices every modelled conductor's sheet
    resistance and every cut (:meth:`LayerRC.sheet_res` /
    :meth:`CutRC.resistance`); its capacitance rows replace the poly and metal
    ground, adjacent-overlap and sidewall tables. ``diffusion`` and
    ``cross_layer_sidewalls`` are untouched: no deck with styles models them
    and no corner block publishes their rows.
    """
    resistance, caps = styles[corner]

    def conductor(layer: LayerRC | None, area: float, fringe: float) -> LayerRC:
        assert layer is not None  # A deck with styles models poly and every metal.
        sheet = layer.sheet_res(resistance)
        assert sheet is not None  # A deck with styles publishes both R corners.
        return replace(
            layer, sheet_res_ohm_sq=sheet, cap_area_ff_um2=area, cap_perim_ff_um=fringe
        )

    def cut_at_corner(cut: CutRC) -> CutRC:
        ohms = cut.resistance(resistance)
        assert ohms is not None  # Zero is a published low-corner value.
        return replace(cut, nominal_ohm=ohms)

    poly, *metals = (
        conductor(layer, area, fringe)
        for layer, area, fringe in zip(
            (nominal.poly, *nominal.metals),
            caps.area_ff_um2,
            caps.fringe_ff_um,
            strict=True,
        )
    )
    return replace(
        nominal,
        poly=poly,
        metals=tuple(metals),
        metal_overlaps=caps.overlap_ff_um2,
        metal_sidewalls=caps.sidewall_ff_um,
        cuts=tuple(cut_at_corner(cut) for cut in nominal.cuts),
        poly_contact=cut_at_corner(nominal.poly_contact)
        if nominal.poly_contact
        else None,
        diffusion_contacts=tuple(
            (role, cut_at_corner(cut)) for role, cut in nominal.diffusion_contacts
        ),
    )


def parasitic_corner(name: str, options: Mapping[str, str] | None) -> str:
    """Validate the requested style for this deck, including provenance-only lookups."""
    corner = (options or {}).get("parasitic_corner", NOMINAL_CORNER)
    if corner == NOMINAL_CORNER:
        return corner
    available = [NOMINAL_CORNER, *corner_styles(name)]
    if corner not in available:
        raise InvalidDeckOptionError.with_fields(
            "deck '",
            (name, "' has no parasitic_corner="),
            (corner, f" (available: {', '.join(available)})"),
        )
    return corner


def resolve_parasitic_corner(
    name: str, deck: ParasiticsDeck, options: Mapping[str, str] | None
) -> ParasiticsDeck:
    """Select coefficients before any geometry is evaluated."""
    corner = parasitic_corner(name, options)
    if corner == NOMINAL_CORNER:
        return deck
    return corner_deck(deck, corner_styles(name), corner)
