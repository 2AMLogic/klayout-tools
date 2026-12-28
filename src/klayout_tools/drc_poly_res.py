"""``check="poly_res"``: marker-selected poly-resistor rules -- gf180mcu's
high-sheet ``HRES.*`` chapter, ``rule_decks/hres.rb`` at open_pdks
``f6eeac7dad`` (issue #11185).

Each runset statement is a small chain of ``Region`` operations over a
resistor body picked by several markers at once, which no single
:class:`~klayout_tools.decks.DerivedLayer` can express, so each one is
evaluated here as the runset writes it. Split out of
:mod:`klayout_tools.drc` for its size ratchet, keeping the deck-owned
descriptor (:class:`PolyResSpec`) beside its evaluation, as
:mod:`klayout_tools.drc_via_side_overlap` does.

**Selection never reads the implant under check.** The runset starts from
``poly2.interacting(pplus)``, so a high-sheet body whose heads carry no
``Pplus`` at all is skipped by every ``HRES.*`` rule. Here a body is
``Poly2`` interacting ``SAB``, ``RES_MK`` and ``Resistor``. Three statements
therefore differ from the runset, and each only reports more:

- ``HRES.7`` reports every part of a head contact outside ``Pplus``, including
  a contact with no ``Pplus`` anywhere near it, which the runset's
  ``not_outside(pplus)`` term leaves out.
- ``HRES.9`` takes its ``SAB`` without the runset's ``.interacting(pplus)``.
- ``HRES.10`` also reports every stretch of a ``SAB`` edge inside a body that
  no ``Pplus`` over ``SAB`` runs along: the required 0.1um overlap is missing
  there, and both runset terms are empty without ``Pplus``.

The checks run flat on merged regions, one top cell at a time. Markers from a
single edge-pair check are reported one per pair; a statement the runset ORs
together is reported one per merged polygon.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from .drc_edge_band import _foundry_dbu

#: The check kind this module evaluates.
CHECK = "poly_res"

#: The width of the runset's ``.polygons(0.001.um)`` / ``.extended`` markers.
_MARKER_UM = 0.001


@dataclass(frozen=True)
class PolyResSpec:
    """Deck-owned inputs for a ``check="poly_res"``
    :class:`~klayout_tools.decks.DrcRule`.

    ``statement`` names the runset rule to evaluate. ``distance_um`` is its
    distance as a physical length, rounded to the stream's database unit the
    way KLayout DRC rounds it. ``min_area_um2`` and ``min_length_um`` are the
    large-marker selector of ``HRES.12b``.

    An unknown ``statement`` or a negative distance raises :class:`ValueError`
    at construction. ``HRES.12a`` compares edges and carries no distance (0).
    """

    statement: str
    distance_um: float
    poly2: tuple[int, int]
    sab: tuple[int, int]
    res_mk: tuple[int, int]
    resistor: tuple[int, int]
    pplus: tuple[int, int]
    comp: tuple[int, int]
    contact: tuple[int, int]
    min_area_um2: float = 0.0
    min_length_um: float = 0.0

    def __post_init__(self) -> None:
        if self.statement not in _STATEMENTS:
            raise ValueError(f"unknown poly_res statement '{self.statement}'")
        if self.distance_um < 0:
            raise ValueError("distance_um must not be negative")

    def geometry_layers(self) -> set[tuple[int, int]]:
        """Layers whose boundaries can form this statement's markers, read by
        :mod:`klayout_tools.drc_attribution` to decide who owns one. A layer
        that only selects whole polygons is not among them."""
        return {getattr(self, name) for name in _STATEMENTS[self.statement][2]}

    def layers(self) -> tuple[tuple[int, int], ...]:
        """Every layer this spec reads, in declaration order."""
        return (
            self.poly2,
            self.sab,
            self.res_mk,
            self.resistor,
            self.pplus,
            self.comp,
            self.contact,
        )


class _Geometry:
    """The merged drawn layers and derived selections of one top cell. An
    absent layer is an empty region."""

    def __init__(self, cell: Any, spec: PolyResSpec) -> None:
        self._cell = cell
        self.spec = spec
        self.dbu = cell.layout().dbu

    def _drawn(self, layer: tuple[int, int]) -> Any:
        import klayout.db as kdb

        index = self._cell.layout().find_layer(*layer)
        if index is None:
            return kdb.Region()
        return kdb.Region(self._cell.begin_shapes_rec(index)).merged()

    @cached_property
    def poly2(self) -> Any:
        return self._drawn(self.spec.poly2)

    @cached_property
    def sab(self) -> Any:
        return self._drawn(self.spec.sab)

    @cached_property
    def res_mk(self) -> Any:
        return self._drawn(self.spec.res_mk)

    @cached_property
    def resistor(self) -> Any:
        return self._drawn(self.spec.resistor)

    @cached_property
    def pplus(self) -> Any:
        return self._drawn(self.spec.pplus)

    @cached_property
    def comp(self) -> Any:
        return self._drawn(self.spec.comp)

    @cached_property
    def contact(self) -> Any:
        return self._drawn(self.spec.contact)

    @cached_property
    def marked_poly(self) -> Any:
        """``hres1_poly`` without its ``.interacting(pplus)``; empty without
        a ``Resistor`` shape to make any of it high-sheet."""
        import klayout.db as kdb

        # Markers first: a stream with no high-sheet resistor never pays for
        # merging its whole `Poly2`, once per rule.
        if self.resistor.is_empty() or self.sab.is_empty() or self.res_mk.is_empty():
            return kdb.Region()
        return self.poly2.interacting(self.sab).interacting(self.res_mk)

    @cached_property
    def bodies(self) -> Any:
        """``hres_poly``: the high-sheet resistor bodies."""
        return self.marked_poly.interacting(self.resistor)

    @cached_property
    def markers(self) -> Any:
        """``hres_resistor``: the ``Resistor`` shapes over a body."""
        return self.resistor.interacting(self.marked_poly)

    @cached_property
    def head_contacts(self) -> Any:
        """``hres_contact``: the parts of ``Contact`` on a body."""
        if self.bodies.is_empty():
            return self.bodies  # nor for merging its whole `Contact`
        return (self.contact & self.bodies).merged()

    @cached_property
    def resistor_marks(self) -> Any:
        """The ``RES_MK`` shapes under a ``Resistor`` (``HRES.12a``)."""
        return self.res_mk.interacting(self.resistor)

    def length(self, distance_um: float) -> int:
        """``distance_um`` in database units, never below one."""
        return max(1, _foundry_dbu(distance_um, self.dbu))


def _either(pairs: Any, region: Any) -> Any:
    """The runset's ``pairs.polygons(0.001.um).or(region)``."""
    return (pairs.polygons(1) | region).merged()


def _hres_1(g: _Geometry, d: int) -> Any:
    return g.markers.space_check(d).polygons(1)


def _hres_2(g: _Geometry, d: int) -> Any:
    return g.bodies.width_check(d).polygons(1)


def _hres_3(g: _Geometry, d: int) -> Any:
    return g.bodies.space_check(d).polygons(1)


def _hres_4(g: _Geometry, d: int) -> Any:
    escaped = g.bodies.not_outside(g.resistor) - g.resistor
    return _either(g.bodies.enclosed_check(g.resistor, d), escaped)


def _hres_5(g: _Geometry, d: int) -> Any:
    unrelated = g.poly2.not_interacting(g.sab)
    return g.markers.separation_check(unrelated, d).polygons(1)


def _hres_6(g: _Geometry, d: int) -> Any:
    return _either(g.markers.separation_check(g.comp, d), g.comp.not_outside(g.markers))


def _hres_7(g: _Geometry, d: int) -> Any:
    contacts = g.head_contacts
    return _either(contacts.enclosed_check(g.pplus, d), contacts - g.pplus)


def _hres_8(g: _Geometry, d: int) -> Any:
    contacts = g.head_contacts
    return _either(contacts.separation_check(g.sab, d), contacts.interacting(g.sab))


def _hres_9(g: _Geometry, d: int) -> Any:
    """``SAB`` past the body across its width: short of ``d``, ending inside
    the body from one side only, or holed over it."""
    cover = g.sab.interacting(g.res_mk).interacting(g.resistor)
    tip = g.length(_MARKER_UM)
    inside = cover.edges().inside_part(g.bodies).extended(0, 0, tip, tip, False)
    # An edge crossing the whole width meets the `SAB` outside the body twice.
    dangling = inside.interacting(cover - g.bodies, 1, 1)
    holes = cover.holes() & g.bodies
    return _either(g.bodies.enclosed_check(cover, d), dangling | holes)


def _hres_10(g: _Geometry, d: int) -> Any:
    """``Pplus`` over ``SAB`` is exactly ``d`` wide."""
    overlap = (g.pplus & g.sab).merged()
    # KLayout DRC's `drc(width != d)`: the edges closer than `d`, then the
    # edges with no partner within `d` (the negative output one unit up).
    wrong = overlap.width_check(d).edges()
    wrong += overlap.width_check(d + 1, negative=True).first_edges()
    wrong += g.pplus.not_overlapping(g.sab).edges()
    tip = g.length(_MARKER_UM)
    native = wrong.extended(0, 0, tip, tip, False).interacting(g.bodies)
    # Not in the runset: the parts of a `SAB` edge inside a body that no
    # overlap runs along. Subtracting edges drops only the covered length, so
    # an overlap touching an edge at a point hides none of it.
    bare = g.sab.edges().inside_part(g.bodies) - overlap.edges()
    return (native | bare.extended(0, 0, tip, tip, False)).merged()


def _hres_12a(g: _Geometry, d: int) -> Any:
    body = (g.poly2 - g.pplus) & g.sab
    stray = (g.res_mk.edges() - body.edges()).inside_part(g.poly2)
    return g.resistor_marks.interacting(stray)


def _hres_12b(g: _Geometry, d: int) -> Any:
    area = _foundry_dbu(g.spec.min_area_um2, g.dbu * g.dbu)
    large = g.res_mk.with_area(area, None, False).edges()
    sides = large.with_length(g.length(g.spec.min_length_um), None, False)
    return sides.separation_check(g.res_mk.edges(), d).polygons(1)


#: Statement -> (evaluation, the selection it constrains, the drawn layers it
#: measures or clips to). An empty selection in every top cell grades the rule
#: inapplicable rather than checked.
_STATEMENTS: dict[str, tuple[Callable[[_Geometry, int], Any], str, tuple[str, ...]]] = {
    "HRES.1": (_hres_1, "markers", ("resistor",)),
    "HRES.2": (_hres_2, "bodies", ("poly2",)),
    "HRES.3": (_hres_3, "bodies", ("poly2",)),
    "HRES.4": (_hres_4, "bodies", ("poly2", "resistor")),
    "HRES.5": (_hres_5, "markers", ("resistor", "poly2")),
    "HRES.6": (_hres_6, "markers", ("resistor", "comp")),
    "HRES.7": (_hres_7, "head_contacts", ("contact", "poly2", "pplus")),
    "HRES.8": (_hres_8, "head_contacts", ("contact", "poly2", "sab")),
    "HRES.9": (_hres_9, "bodies", ("poly2", "sab")),
    "HRES.10": (_hres_10, "bodies", ("pplus", "sab", "poly2")),
    "HRES.12a": (_hres_12a, "resistor_marks", ("res_mk", "poly2", "pplus", "sab")),
    "HRES.12b": (_hres_12b, "res_mk", ("res_mk",)),
}


def run_poly_res_check(
    rule: Any,
    layout: Any,
    top_cells: list[Any],
    layer_names: dict[tuple[int, int], str],
) -> list[dict[str, Any]] | None:
    """Evaluate one ``check="poly_res"`` rule, the same shape as
    ``drc._run_comp_coverage_check``: one record per marker, or ``None`` when
    the statement's selection is empty in every top cell."""
    # Local: `drc` imports this module.
    from .drc import DrcError, _polygon_violations

    spec = rule.region_spec
    if not isinstance(spec, PolyResSpec):
        raise DrcError(f"rule '{rule.id}': check '{CHECK}' requires region_spec")
    layer_label = layer_names.get(rule.layer, f"{rule.layer[0]}/{rule.layer[1]}")
    evaluate, selection, _ = _STATEMENTS[spec.statement]

    any_checked = False
    found: list[dict[str, Any]] = []
    for cell in top_cells:
        geometry = _Geometry(cell, spec)
        if getattr(geometry, selection).is_empty():
            continue
        any_checked = True
        region = evaluate(geometry, geometry.length(spec.distance_um))
        found.extend(_polygon_violations(rule, cell, region, layer_label))
    return found if any_checked else None
