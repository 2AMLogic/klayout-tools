"""Deck-driven device-marker auto-detection for ``klt erc`` (issue #2204).

Split out of :mod:`klayout_tools.erc` to keep that module under its
file-size ceiling (issue #8931); ``erc.py`` imports the functions back.
Resolves a curated extraction deck's own device-marker declarations into
``stackup``/``vias`` role carve-outs, the deck-driven analogue of the
hand-declared ``devices[]`` section, and resolves the ``--deck`` name itself
(``_resolve_deck``, a pure move out of ``erc.py`` for the same reason, issue
#10122).
"""

from __future__ import annotations

from typing import Any

from ._layout import region as _region
from .decks import (
    ExtractionDeck,
    ResistorDevice,
    UnknownExtractionDeckError,
    get_extraction_deck,
)
from .erc_spec import ErcError
from .extract import (
    capacitor_plate_regions,
    capacitor_top_via_overlap_region,
    resistor_body_region,
)
from .extract_passive_regions import sever_terminal_enclosure_bands


def _carved_role(
    roles_by_layer: dict[tuple[int, int], list[str]],
    declared_roles: dict[str, str],
    layer: tuple[int, int],
) -> str | None:
    """The first role on ``layer`` the deck itself carves -- ``None`` when
    the layer names no role, or a hand-declared ``devices[]`` entry won
    every role on it."""
    for role in roles_by_layer.get(layer, []):
        if role not in declared_roles:
            return role
    return None


def _band_targets(
    recognised: list[tuple[ResistorDevice, Any]],
    roles_by_layer: dict[tuple[int, int], list[str]],
    declared_roles: dict[str, str],
) -> list[tuple[ResistorDevice, Any, tuple[int, int], str]]:
    """``(spec, body, terminal_layer, role)`` for every recognised resistor
    whose enclosure band is severed (issue #11508): it declares
    ``terminal_enclosure_um``, and both its body layer and its terminal
    layer (``terminal``, defaulting to ``body``) are roles the deck still
    carves. A superseded role keeps today's behaviour, band and all."""
    targets = []
    for spec, body in recognised:
        if body.is_empty() or spec.terminal_enclosure_um <= 0.0:
            continue
        terminal_layer = spec.terminal if spec.terminal is not None else spec.body
        role = _carved_role(roles_by_layer, declared_roles, terminal_layer)
        if role is not None and _carved_role(roles_by_layer, declared_roles, spec.body):
            targets.append((spec, body, terminal_layer, role))
    return targets


def _enclosure_band_cuts(
    layout: Any,
    top_cell: Any,
    recognised: list[tuple[ResistorDevice, Any]],
    roles_by_layer: dict[tuple[int, int], list[str]],
    declared_roles: dict[str, str],
    cuts: dict[str, Any],
) -> dict[tuple[int, int], Any]:
    """Per terminal layer, the enclosure-band flanks to cut from the roles
    on it (issue #11508) -- ``klt extract``'s own
    :func:`~klayout_tools.extract_passive_regions.sever_terminal_enclosure_bands`
    applied to the conductor ``klt erc`` walks.

    The conductor each band is severed against is the role's own, *after*
    every cut so far (all bodies on the layer, capacitor plates included),
    so what this returns is exactly what leaves the graph's conductor."""
    import klayout.db as kdb

    targets = _band_targets(recognised, roles_by_layer, declared_roles)
    bases: dict[tuple[int, int], Any] = {}
    for _spec, _body, terminal_layer, role in targets:
        if terminal_layer not in bases:
            bases[terminal_layer] = _region(
                layout, top_cell, terminal_layer
            ) - cuts.get(role, kdb.Region())
    if not bases:
        return {}
    before = {layer: conductor.dup() for layer, conductor in bases.items()}
    sever_terminal_enclosure_bands(
        layout, [(spec, body, layer) for spec, body, layer, _role in targets], bases
    )
    return {layer: before[layer] - bases[layer] for layer in bases}


def _fold_band_cuts(
    cuts: dict[str, Any],
    bands: dict[tuple[int, int], Any],
    roles_by_layer: dict[tuple[int, int], list[str]],
    declared_roles: dict[str, str],
) -> None:
    """Add each layer's severed band to every role on it the deck carves."""
    import klayout.db as kdb

    for layer, band in bands.items():
        if band.is_empty():
            continue
        for role in roles_by_layer[layer]:
            if role not in declared_roles:
                cuts[role] = (cuts.get(role, kdb.Region()) + band).merged()


def _deck_device_cuts(
    layout: Any,
    top_cell: Any,
    deck: ExtractionDeck,
    role_layers: dict[str, tuple[int, int]],
    declared_roles: dict[str, str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Resolve a curated extraction ``deck``'s own device-marker
    declarations into ``(cuts, applied)`` -- the deck-driven analogue of
    :func:`klayout_tools._devices.device_body_cuts` (issue #2204, built on
    #2183's hand-declared ``devices[]``).

    **The mapping rule** (this issue's own "Marker-to-role mapping" design
    note): a deck device applies to a declared ``stackup``/``vias`` role
    *only when the device's conducting-body layer equals that role's
    ``(layer, datatype)`` exactly* -- no name-guessing, no partial-overlap
    heuristics. The subtracted region is computed the *same* way ``klt
    extract``'s own device recognition computes it, factored out of
    ``extract.py`` for exactly this reuse (issue #2204):

    - :class:`~klayout_tools.decks.ResistorDevice` -- conducting-body layer
      is ``body``; region is ``body & marker`` narrowed by ``requires``/
      ``excludes`` (:func:`~klayout_tools.extract.resistor_body_region`).
      For a ``topology="abutting_heads"`` entry (sg13g2's poly resistors,
      issue #2679) the region is instead the narrowed ``marker`` body that
      touches two separate ``body``-layer heads -- the same region ``klt
      extract`` recognises. Cutting it from the matching ``body`` role then
      removes only whatever ``body`` geometry the marker actually covers (a
      continuous bar's resistive span), never the abutting heads, so a
      PDK-PCell-drawn resistor's two head nets stay distinct here too.
    - :class:`~klayout_tools.decks.CapacitorDevice` -- two independent
      conducting-body layers, each checked separately:

      - ``top_plate`` -- region is the recognised top-plate region itself
        (:func:`~klayout_tools.extract.capacitor_plate_regions`'s first
        return value), narrowed by ``top_plate_requires``/
        ``top_plate_excludes``.
      - ``top_plate_via`` (when the deck declares one) -- region is *only*
        the geometric overlap between that via's own footprint and this
        capacitor's recognised bottom plate
        (:func:`~klayout_tools.extract.capacitor_top_via_overlap_region`,
        issue #364/#1388's own derivation) -- **not** the whole via layer,
        which is typically also this deck's ordinary inter-metal via role
        (e.g. gf180mcu's Via4 both lands a MiM cap's top plate on Metal5
        *and* routes ordinary Metal4-Metal5 vias everywhere else): cutting
        the entire layer from a matching ``vias`` role would silently
        disconnect every legitimate via on it, not just the ones under a
        capacitor.
      - ``bottom_plate`` is deliberately **not** a matched layer: unlike a
        resistor body or a MiM top plate, a capacitor's bottom plate is
        ordinary conductor that genuinely carries the same net's real
        routing (``klt extract`` ties it into the metal's own connectivity
        node rather than cutting it out) -- subtracting it here would
        introduce a false disconnect, not fix one.

    Only `~klayout_tools.decks.ResistorDevice`/`CapacitorDevice` entries are
    matched -- `BipolarDevice`/`DiodeDevice`/`MomCapacitorDevice` are a
    candidate follow-on, not a silent omission (matching this repo's own
    "name every deliberately-uncovered case" convention).

    **A device whose conducting-body layer matches no declared role is
    still listed** (``on: None``, ``body_area_um2: 0.0``) whenever that
    layer actually carries geometry on this layout -- so a spec that
    declares the wrong role name, or omits the role a real device sits on
    entirely, is visible rather than silently invisible (issue #2204's own
    acceptance criterion). A device whose layer carries *no* geometry at
    all here is omitted outright: every curated deck carries dozens of
    resistor/capacitor flavours a given design never draws, and listing
    every one of them on every ``--deck``-selected run would bury the
    signal this criterion exists to surface.

    **An explicit ``devices[]`` entry wins** (this issue's own acceptance
    criterion): ``declared_roles`` (role name -> the hand-declared device
    name that already covers it, built by the caller from the *validated*
    ``devices[]`` list) marks a role as already spoken for. A deck device
    that would otherwise apply there is still listed, with
    ``body_area_um2: 0.0`` and ``superseded_by`` naming the declared entry
    that won -- so the precedence is visible in the report, not just
    implied by its absence from ``cuts``.

    Every entry additionally carries ``"source": "deck"``, distinguishing
    it from a hand-declared entry's own ``"source": "declared"`` (added by
    ``run_erc`` only when a deck is selected -- see that function for why
    the field is conditional).

    **The terminal-enclosure band is severed too (issue #11508).** A
    resistor whose deck entry declares ``terminal_enclosure_um`` (gf180mcu's
    SB.10/SB.7, 220 nm) is drawn with conductor extending past its marker,
    and that unmarked band would otherwise wrap the body as one conductor
    touching both leads -- merging every gate net that reaches either
    terminal. ``klt extract`` severs those band flanks
    (:func:`~klayout_tools.extract_passive_regions.sever_terminal_enclosure_bands`,
    #5889) and keeps the leads crossing it; this applies the *same* function
    to the carved conductor of every role such a resistor sits on
    (:func:`_enclosure_band_cuts`), so the two verbs agree on what a
    terminal is. Like the bodies, the severed flanks land in ``cuts`` and
    reach both the net graph and the tie graph. They are *not* added to
    ``body_area_um2``, which stays the recognised body's own area: the band
    is a per-layer result shared by every resistor on the role, so it cannot
    be attributed to one entry.
    """
    dbu2_um2 = layout.dbu * layout.dbu
    roles_by_layer: dict[tuple[int, int], list[str]] = {}
    for role, layer in role_layers.items():
        roles_by_layer.setdefault(layer, []).append(role)

    cuts: dict[str, Any] = {}
    applied: list[dict[str, Any]] = []
    recognised: list[tuple[ResistorDevice, Any]] = []

    def _record(name: str, layer: tuple[int, int], region: Any) -> None:
        region = region.merged()
        if region.is_empty():
            return
        layer_str = f"{layer[0]}/{layer[1]}"
        matched_roles = roles_by_layer.get(layer, [])
        if not matched_roles:
            applied.append(
                {
                    "name": name,
                    "body_layer": layer_str,
                    "on": None,
                    "body_area_um2": 0.0,
                    "source": "deck",
                    "superseded_by": None,
                }
            )
            return
        for role in matched_roles:
            declared_name = declared_roles.get(role)
            if declared_name is not None:
                applied.append(
                    {
                        "name": name,
                        "body_layer": layer_str,
                        "on": role,
                        "body_area_um2": 0.0,
                        "source": "deck",
                        "superseded_by": declared_name,
                    }
                )
                continue
            cuts[role] = (cuts[role] + region).merged() if role in cuts else region
            applied.append(
                {
                    "name": name,
                    "body_layer": layer_str,
                    "on": role,
                    "body_area_um2": round(region.area() * dbu2_um2, 9),
                    "source": "deck",
                    "superseded_by": None,
                }
            )

    for resistor in deck.resistors:
        body = resistor_body_region(layout, top_cell, resistor).merged()
        recognised.append((resistor, body))
        _record(resistor.name, resistor.body, body)

    for capacitor in deck.capacitors:
        top_region, _bottom_region = capacitor_plate_regions(
            layout, top_cell, capacitor
        )
        _record(capacitor.name, capacitor.top_plate, top_region)
        if capacitor.top_plate_via is not None:
            _record(
                capacitor.name,
                capacitor.top_plate_via,
                capacitor_top_via_overlap_region(layout, top_cell, capacitor),
            )

    _fold_band_cuts(
        cuts,
        _enclosure_band_cuts(
            layout, top_cell, recognised, roles_by_layer, declared_roles, cuts
        ),
        roles_by_layer,
        declared_roles,
    )
    return cuts, applied


def _resolve_deck(deck: str | None) -> ExtractionDeck | None:
    """Resolve ``--deck`` to its curated :class:`~klayout_tools.decks.ExtractionDeck`
    (issue #2204) -- the deck-driven device-marker auto-detection
    :mod:`klayout_tools.erc`'s own ``devices[]`` carve-out (#2183) otherwise
    requires a caller to hand-transcribe. Moved here from that module (issue
    #10122, which needed the lines there): a pure move, no behaviour change.

    Deliberately the *same* curated, name-keyed registry lookup ``klt
    extract --deck``/``klt lvs --deck`` use
    (:func:`~klayout_tools.decks.get_extraction_deck`), not an installed PDK
    resolved via ``--pdk-root`` -- see :mod:`klayout_tools.erc`'s own
    docstring ("Device bodies", "Deck-driven device-marker auto-detection") for why
    that is enough: the curated deck already names every device-recognition
    marker layer a spec author would otherwise transcribe by hand, and
    needs no filesystem PDK install to read. Deliberately a *separate* flag
    from ``--pdk`` (which selects only the built-in antenna-ratio limit
    table, see :func:`_resolve_antenna_limits`) -- the two answer unrelated
    questions: ``--pdk gf180mcu`` and ``--deck gf180mcu`` are independent.

    Returns ``None`` when ``deck`` is ``None`` -- no auto-detection is
    attempted, and every device-related output (``gates[]``, every antenna
    ratio, every finding, ``provenance.deck``, ``provenance.devices``) is
    byte-identical to a run before this feature existed (issue #2204's own
    acceptance criteria).

    Raises :class:`ErcError` for an unrecognised deck name, matching
    :func:`_resolve_antenna_limits`'s own convention for an unrecognised
    ``--pdk``: a clean exit-1 error, not an argparse usage error, checked
    eagerly before any layout is even loaded.
    """
    if deck is None:
        return None
    try:
        return get_extraction_deck(deck)
    except UnknownExtractionDeckError as exc:
        raise ErcError(str(exc)) from exc
