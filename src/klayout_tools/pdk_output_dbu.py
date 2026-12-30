"""The dbu a GDS/OASIS **stream** for a resolved PDK must be written at
(issue #5721), split out of :mod:`klayout_tools.pdk` for that module's
file-size ratchet (issue #2766).

This and :func:`klayout_tools.pdk.resolve_pdk_dbu` answer **different
questions**, and both are needed:

- :func:`klayout_tools.pdk.resolve_pdk_dbu` is the tech LEF's
  ``DATABASE MICRONS`` truth -- what a DEF *reader* config must use (a DEF's
  coordinates are in 1/2000-um units for gf180mcu; re-interpreting them at
  0.001 would move geometry), and the finest-grid answer for every family
  with no declared stream requirement.
- :func:`resolve_output_dbu` (here) is "what dbu a stream **for** this PDK
  must be written at": the family's entry in :data:`_REQUIRED_STREAM_DBU_UM`
  when one is declared, falling through to :func:`klayout_tools.pdk.
  resolve_pdk_dbu` otherwise. ``klt gen`` writes at this value (issue
  #5721). ``klt place_and_route`` reads its DEF at ``resolve_pdk_dbu`` but,
  unless ``request.output_dbu_um`` says otherwise, converts its finished
  stream onto the declared requirement (issue #11211). The two disagree in
  both directions across the declared families: gf180mcu's stream is
  *coarser* than its LEF (0.001 vs 0.0005), asap7's is *finer* (0.00025 vs
  0.001, the grid its packaged FinFET extraction deck measures at, issue
  #12081).
- :func:`required_stream_dbu` (here too) is the narrower half of that
  answer -- only a *declared* requirement, ``None`` with no fall-through.
  ``klt gen-compose`` resolves its target with it: its fallback when no
  requirement is declared is the *finest block's* own dbu (issue #1514),
  not the tech LEF's, so falling through to ``resolve_pdk_dbu`` there would
  silently replace that refinement target for every family whose install
  ships a readable tech LEF (sky130 et al.). ``klt place-and-route`` uses
  the same accessor, for the same reason: with nothing declared it keeps
  the tech LEF dbu its merge ran at.
"""

from __future__ import annotations

from typing import Any

from .pdk import resolve_pdk_dbu
from .pdk_families import pdk_variant_family

#: Per-PDK-family required **stream** dbu (um) -- the database unit a GDS/OASIS
#: stream *for that family* must be written at, not the dbu its tech LEF's
#: ``DATABASE MICRONS`` declares. The two genuinely disagree on gf180mcu: its
#: tech LEFs declare ``DATABASE MICRONS 2000`` (=> 0.0005, what
#: :func:`klayout_tools.pdk.resolve_pdk_dbu` reports), while the family's
#: native DRC runset enforces an exact-equality DBU rule --
#: ``libs.tech/klayout/tech/drc/rule_decks/geom.rb``'s
#: ``extent.output('DBU', ...) if dbu != 0.001`` -- so a stream at 0.0005 is
#: rejected whole-cell by the PDK's own deck (and by every downstream tool
#: that enforces it). Every GDS the gf180mcu install itself ships, and its
#: runset's rule, sit at 0.001; the LEF's 2000 is headroom nothing in the
#: install uses.
#:
#: They disagree the *other* way on asap7 (issue #12081): the pinned
#: ``asap7_tech.lef`` declares ``DATABASE MICRONS 1000`` (=> 0.001), but the
#: packaged FinFET extraction deck measures gate length and fin pitch at
#: 0.00025 um (:data:`klayout_tools.decks.asap7.EXTRACTION_DECK`'s
#: ``nominal_dbu_um``, the pinned ``asap7.lyt`` technology's own dbu) and
#: refuses any other dbu outright (``finfet_dbu_mismatch``,
#: :func:`klayout_tools.extract_finfet.check_dbu`) rather than rescale -- so
#: a route stream at the LEF's 0.001 could be read by neither ``klt
#: extract`` nor ``klt lvs`` until the request set ``output_dbu_um:
#: 0.00025``. The conversion is a lossless x4 integer refinement of the
#: finished merge (the LEF grid divides the deck's), so nothing is rounded.
#: Families with no declared requirement are absent from this table and fall
#: through to :func:`klayout_tools.pdk.resolve_pdk_dbu`.
#:
#: This is deliberately **not** :func:`~klayout_tools.decks.get_nominal_dbu`:
#: that answers "the dbu klt's *curated* deck transcribed its thresholds
#: against", not "the dbu the PDK's stream must be at" -- and it raises for
#: every family without a registered DRC deck (asap7's entry here is its
#: *extraction* deck's grid, which that registry does not carry). Keeping
#: the two answers separate leaves the next PDK's requirement expressible
#: here without touching deck transcription.
_REQUIRED_STREAM_DBU_UM: dict[str, float] = {
    "gf180mcu": 0.001,
    "asap7": 0.00025,
}


def resolve_output_dbu(pdk_info: dict[str, Any]) -> float | None:
    """Resolve the database unit (dbu, in micrometres) a GDS/OASIS stream
    **written for this PDK** must be at -- e.g. ``0.001`` for gf180mcu,
    whose native DRC runset rejects any other dbu with a whole-cell ``DBU``
    marker, even though its tech LEF's ``DATABASE MICRONS 2000`` resolves
    (via :func:`klayout_tools.pdk.resolve_pdk_dbu`) to ``0.0005``; and
    ``0.00025`` for asap7, whose packaged FinFET extraction deck refuses the
    tech LEF's own ``0.001`` (issue #12081).

    Returns ``None`` -- never raises -- exactly when
    :func:`klayout_tools.pdk.resolve_pdk_dbu` itself would (no ``libs_ref``,
    no tech LEF, no parsable ``DATABASE MICRONS``) and the family declares no
    requirement; callers fall back to their own default, as they already do
    for ``resolve_pdk_dbu``.
    """
    family = pdk_variant_family(pdk_info.get("variant") or "")
    required = _REQUIRED_STREAM_DBU_UM.get(family)
    if required is not None:
        return required
    return resolve_pdk_dbu(pdk_info)


def required_stream_dbu(pdk_info: dict[str, Any]) -> float | None:
    """The family's *declared* required stream dbu -- its entry in
    :data:`_REQUIRED_STREAM_DBU_UM` -- or ``None`` when it declares none,
    with **no** fall-through to :func:`klayout_tools.pdk.resolve_pdk_dbu`.

    ``klt gen-compose`` resolves its composed-dbu target with this narrower
    accessor rather than :func:`resolve_output_dbu`: when no requirement is
    declared its fallback is the *finest block's* own dbu (issue #1514) --
    the refinement direction ``klt place_and_route``'s ``output_dbu_um``
    (#4482) exists to request -- and falling through to the tech LEF there
    would silently replace that fallback with the PDK's LEF dbu for every
    family whose install ships a readable tech LEF. ``klt gen`` keeps
    :func:`resolve_output_dbu`, whose fall-through is exactly
    behaviour-preserving there (#1496).
    """
    return _REQUIRED_STREAM_DBU_UM.get(
        pdk_variant_family(pdk_info.get("variant") or "")
    )
