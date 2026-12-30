"""Parasitics domain for the ``decks`` package: the curated lumped-RC
coefficient tables for ``klt extract --parasitics``.

Split out of ``decks/__init__.py`` (issue #1821) as a self-contained
domain: :class:`LayerRC` (per-conductor-role sheet-resistance/capacitance
coefficients) and :class:`ParasiticsDeck` (the per-PDK-family collection of
them), plus the lookup-failure exception
:func:`~klayout_tools.decks.get_parasitics_deck` raises,
:class:`UnknownExtractionDeckError`. The other lookup failure these lookups
raise, :class:`~klayout_tools.decks.InvalidDeckOptionError`, is
``_deck_refusal.py``'s with the base it shares. Nothing here references the DRC
rule domain (``rules.py``) or the extraction device domain (``extraction.py``).

The registry/lookup functions that use these types
(:func:`get_extraction_deck`, :func:`get_parasitics_deck`, etc.) stay in
``decks/__init__.py``, which re-exports the deck types below so existing
``from klayout_tools.decks import X`` call sites are unaffected; the helpers
added since (the corner helpers, the role constants and sort keys) are
imported from this module by their callers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from .._deck_refusal import InvalidDeckOptionError
from .parasitics_poly import PolyCapacitance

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

    **Representative, uncalibrated, order-of-magnitude starter values**, like
    the DRC decks' "curated starter subset" scope (``docs/cli/drc.md`` ->
    "Coverage"): calibration against silicon is a non-goal of the first cut
    (issue #216), and each family deck's ``PARASITICS`` docstring cites the
    public source its numbers come from.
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

    ``nominal_ohm`` is the per-cut resistance in ohms; ``high_ohm`` /
    ``low_ohm`` the published high-R / low-R corners, ``None`` where
    unpublished. A published ``0.0`` is stored as published (gf180mcu's
    low-R corner prices every cut at 0 ohm, which ``klt power`` treats as an
    ideal short): neither clamped nor rejected here.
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
    """One Magic ``variants`` corner block's capacitance rows, in fF (Magic
    states aF): area/fringe per ``poly`` then ``metals`` level, overlap per
    adjacent pair, sidewall per metal level.
    """

    area_ff_um2: tuple[float, ...]
    fringe_ff_um: tuple[float, ...]
    overlap_ff_um2: tuple[float, ...]
    sidewall_ff_um: tuple[float, ...]


#: A deck's named Magic extraction styles: each maps to the resistance corner
#: (a :data:`RESISTANCE_CORNERS` name) and capacitance rows of its block.
CornerStyles = Mapping[str, tuple[str, CornerCapacitances]]


#: The poly conductor role of a :class:`CrossLayerRC` pair: the
#: gate-subtracted poly region (issue #226).
POLY_ROLE = "poly"

#: The gate role a gate-sidewall row (issue #11529) couples *from*: the
#: transistor gate region (``poly`` over ``active``) that ``"poly"`` subtracts.
GATE_ROLE = "gate"

#: The deck's own ``contact`` cut layer as a gate-sidewall role (issue #11529).
CONTACT_ROLE = "contact"

#: A conductor role in a :class:`CrossLayerRC` pair: ``"poly"``, ``"gate"``
#: (gate rows only), a ``metals`` index or a ``sub_metals`` level name.
CrossLayerRole = str | int


def cross_layer_role_sort_key(role: CrossLayerRole) -> tuple[int, Any]:
    """Sort key for a coupling role, lowest conductor first: ``"poly"``,
    ``"gate"``, each ``sub_metals`` name, then each ``metals`` index. Two
    roles are a canonical pair once sorted by it."""
    if role == POLY_ROLE:
        return (0, 0)
    if role == GATE_ROLE:
        return (1, 0)
    if isinstance(role, int):
        return (3, role)
    return (2, role)


def cross_layer_role_order(role: CrossLayerRole) -> int:
    """Sort key for a poly-or-metal role: ``"poly"`` (-1) before metals."""
    return -1 if role == POLY_ROLE else int(role)


@dataclass(frozen=True)
class CrossLayerRC:
    """Lateral (sidewall) coupling between two conductors on *different*
    layers (issue #11237).

    ``role_a``/``role_b`` name the pair's two conductor roles (see
    :data:`CrossLayerRole`), unordered. The two must differ -- coupling
    between two nets on one layer is what ``metal_sidewalls`` curates.

    ``cap_ff_um`` is femtofarads per micrometre of facing-edge length
    between two *distinct* nets' conductors on the two roles.
    ``lookback_um`` is how far apart (edge to edge, in micrometres) the two
    shapes may be and still couple: only edges strictly closer than it are
    charged. Unlike ``metal_overlaps`` this term is additive: it is not
    deducted from either net's ground capacitance, like ``metal_sidewalls``.

    The poly side is the gate-subtracted poly region the ground pass
    measures (issue #226), so a poly edge running along a transistor's gate
    over diffusion is not a facing edge here -- only field poly is; the gate
    edge is :attr:`ParasiticsDeck.gate_sidewalls`' (issue #11529). **No
    built-in deck curates a row**: no verified public value exists for the
    side-by-side term between two planes, so ``klt extract --critical-net``
    lists every uncurated role pair in
    ``parasitics.cross_layer_pairs_without_coefficient`` rather than zero.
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
        :func:`cross_layer_role_sort_key`)."""
        role_a, role_b = sorted(
            (self.role_a, self.role_b), key=cross_layer_role_sort_key
        )
        return role_a, role_b


def _roles_of(
    rows: tuple[CrossLayerRC, ...], *drop: CrossLayerRole
) -> frozenset[CrossLayerRole]:
    """Every role the ``rows`` name, less ``drop``."""
    return frozenset(role for row in rows for role in row.roles) - frozenset(drop)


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
    has no curated coupling coefficient, surfaced by
    ``klayout_tools.extract._describe_parasitics_overlap_gaps`` (issue #547's
    gap-report pattern) rather than silently zeroed. Empty by default so a
    deck that never populates this field behaves exactly as before this
    field existed (ground capacitance only, `--parasitics`'s pre-#760).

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
    here. Exactly the minimum spacing was tried and rejected: a
    ``separation_check(d)``-style query only reports edges *closer than*
    ``d``, so a 1x lookback fires only on a DRC-*illegal* layout -- see
    ``decks/sky130_parasitics.py``'s ``metal_sidewall_lookback_um`` comment
    for the measured ``gcd`` corpus evidence behind the 2x. Unlike
    ``metal_overlaps`` (unconditional, issue #760), lateral coupling is
    computed only for a net pair with one side in the caller's
    ``critical_nets`` (``--critical-net``); why a full-layout lateral pass
    is out of scope, and why neither table deducts from either net's
    substrate fringe term (unlike ``metal_overlaps``), are the two notes on
    ``klayout_tools.extract._compute_parasitics``'s docstring. Both empty
    by default, so a deck that never populates them (or a run that never
    names a ``critical_nets`` entry) behaves exactly as before they existed.

    ``cross_layer_sidewalls`` (issue #11237) curates the same lateral term
    between two conductor roles on *different* layers that run side by side
    without overlapping -- a gate poly line beside a local-interconnect
    line, which neither ``metal_overlaps`` (overlap area only) nor
    ``metal_sidewalls`` (one layer at a time) sees. One :class:`CrossLayerRC`
    row per unordered role pair, each with its own fF/um coefficient and
    lookback in um. The pass runs under the same ``critical_nets``
    restriction as ``metal_sidewalls`` and is likewise additive (no ground
    deduction), so a pair that also couples vertically or on one layer gets
    one capacitor with the sum. Empty by default: no built-in deck curates a
    value, and every uncurated pair is listed in
    ``parasitics.cross_layer_pairs_without_coefficient`` instead.

    ``gate_sidewalls`` (issue #11529) curates the same lateral term from a
    transistor's **gate edge** (the ``poly``-over-``active`` gate region the
    ``"poly"`` role subtracts, issue #226) to a contact conductor beside the
    channel: one :class:`CrossLayerRC` row whose first role is
    :data:`GATE_ROLE` and whose second is a ``metals`` index, a ``sub_metals``
    name or the deck's ``contact`` layer. It runs for every net pair, with
    no ``critical_nets`` selection: the term is bounded by transistor count,
    not routing. ``sub_metals`` is index-aligned with
    :class:`ExtractionDeck.sub_metals`: each level below ``metals[0]``'s
    ground R/C, ``None`` where it has none. Both empty by default.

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
    gate_sidewalls: tuple[CrossLayerRC, ...] = field(default=(), kw_only=True)
    sub_metals: tuple[LayerRC | None, ...] = field(default=(), kw_only=True)
    cuts: tuple[CutRC, ...] = ()
    poly_contact: CutRC | None = None
    poly_capacitance: PolyCapacitance | None = field(default=None, kw_only=True)
    diffusion_contacts: tuple[tuple[str, CutRC], ...] = ()

    @property
    def cross_layer_roles(self) -> frozenset[CrossLayerRole]:
        """Conductors the cross-layer rows use, ground R/C or not."""
        return _roles_of(self.cross_layer_sidewalls)

    @property
    def gate_roles(self) -> frozenset[CrossLayerRole]:
        """Conductors a gate-sidewall row couples the gate edge to."""
        return _roles_of(self.gate_sidewalls, GATE_ROLE)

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
