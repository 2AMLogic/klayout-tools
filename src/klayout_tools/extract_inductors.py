"""Spiral-inductor recognition and extraction for ``klt extract`` (issues
#6726, #10071, #10235).

IHP's ``inductor2`` and ``inductor3`` PyCells are plain top metal under an
``IND`` marker, so a generic extraction shorts each winding's terminals
through the spiral. This module adds what the metal stack cannot: it
recognises the windings (:func:`cut_inductor_windings`), removes them -- with
the vias that join a recognised winding's own layers (issue #10235) -- from
the conductor layers so the terminals stay separate nets, and extracts them
as devices (:func:`connect_inductors`) between their port nets and the
substrate or well beneath them -- three-terminal ``A``/``B``/``SUB`` for a
two-terminal winding, four-terminal ``A``/``B``/``C``/``SUB`` for a
centre-tapped one -- the device class and its extractor live in
:mod:`klayout_tools.extract_inductor_device`. See
:class:`~klayout_tools.decks.InductorDevice` for the recognition rules and
what is not transcribed from the PDK.

The two entry points bracket the metal registration in ``extract.py``'s
``_extract_netlist`` -- the cut must precede it (the cut metal and vias are
what gets registered), the wiring follows it (the ports connect to registered
layers).
Inductance, EM and the winding's geometry parameters (``w``/``s``/``d``/
turns) are not measured: the device carries connectivity only.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from ._layout import region as _region
from ._layout import texts as _texts
from .erc_islands import partition_region_by_islands
from .extract_inductor_device import build_inductor_extractor, port_layers
from .extract_spef import ExtractError

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, InductorDevice


@dataclass(frozen=True)
class InductorRecognition:
    """What one :class:`~klayout_tools.decks.InductorDevice` entry recognised
    on one layout: the marker polygons that became devices, their winding
    metal, whole conductive ports and marker-local terminal shapes, both in
    :attr:`InductorDevice.terminals` order, plus diagnostics for the markers
    this entry was the right one to explain (see :func:`cut_inductor_windings`)."""

    entry: InductorDevice
    markers: kdb.Region
    core: kdb.Region
    ports: tuple[kdb.Region, ...]
    terminals: tuple[kdb.Region, ...]
    shrink_dbu: int
    warnings: tuple[str, ...] = ()


def _case_insensitive_glob(glob: str) -> str:
    """``glob`` with every letter widened to a ``[Xx]`` class -- KLayout's
    ``Texts.with_match`` is case-sensitive and the PDK rule matches labels
    case-insensitively (``glob_to_case_insensitive_glob`` upstream)."""
    return "".join(f"[{c.upper()}{c.lower()}]" if c.isalpha() else c for c in glob)


def _labelled(texts: kdb.Texts, glob: str) -> kdb.Texts:
    return texts.with_match(_case_insensitive_glob(glob), False)


def _check_entry(deck: ExtractionDeck, entry: InductorDevice) -> None:
    """Deck-authoring validation, run unconditionally like the MoM-capacitor
    loop's: ``windings``, ``port_metal`` and every port's required layer
    must be ``deck.metals`` levels."""
    for layer in (
        *entry.windings,
        entry.port_metal,
        *(m for m in entry.port_metals if m),
    ):
        if layer not in deck.metals:
            raise ExtractError(
                f"inductor '{entry.name}': layer {layer[0]}/{layer[1]} is not "
                "one of the deck's metals[] layers"
            )


class _Found(NamedTuple):
    """What the label and pin tests found on the whole layout for one entry:
    ``labelled`` the marker polygons over winding metal carrying any family's
    inductor label, ``text`` the device-text labels matching the entry's own
    glob, ``ports`` each signal label's pin polygons on their required metal,
    ``drawn`` the same before that restriction,
    ``pin_shapes`` the physical pin polygons before clipping to the winding,
    ``tap`` the centre-tap pins and ``core`` the winding components touching
    every port."""

    labelled: kdb.Region
    text: kdb.Texts
    ports: tuple[kdb.Region, ...]
    drawn: tuple[kdb.Region, ...]
    pin_shapes: kdb.Region
    tap: kdb.Region
    core: kdb.Region

    def physical_pins(self, drawn: kdb.Region, markers: kdb.Region) -> kdb.Region:
        """Select whole conductive pins by their labelled parts on these windings."""
        return self.pin_shapes.overlapping(drawn.interacting(markers))


def _find(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    entry: InductorDevice,
    metals: Sequence[kdb.Region],
) -> _Found | None:
    """The label and pin tests' material for ``entry`` over the whole layout,
    or ``None`` when no winding metal lies under its marker layer. The pins
    are the ``pin`` shapes on the winding that touch the marker's edge (the
    PDK's ``ind_ports_``); a port's required layer keeps only the pins
    overlapping it (``ind_la_tm1`` and siblings)."""
    import klayout.db as kdb

    marker = _region(layout, top_cell, entry.marker).merged()
    winding = kdb.Region()
    for layer in entry.windings:
        winding += metals[deck.metals.index(layer)]
    core_all = (winding & marker).merged()
    if core_all.is_empty():
        return None
    pin_shapes = _region(layout, top_cell, entry.pin).merged()
    pins = (pin_shapes & core_all).merged()
    pins = pins.interacting(marker.edges())
    labels = _texts(layout, top_cell, entry.pin_label)
    drawn = tuple(
        pins.interacting(_labelled(labels, label)) for label in entry.port_labels
    )
    ports = tuple(
        pin if metal is None else pin & metals[deck.metals.index(metal)]
        for pin, metal in zip(drawn, entry.port_metals, strict=True)
    )
    core = core_all
    for port in ports:
        core = core.interacting(port)
    device_texts = _texts(layout, top_cell, entry.device_text)
    return _Found(
        labelled=marker.interacting(
            _labelled(device_texts, entry.any_family_text_glob)
        ).overlapping(core_all),
        text=_labelled(device_texts, entry.device_text_glob),
        ports=ports,
        drawn=drawn,
        pin_shapes=pin_shapes,
        tap=pins.interacting(_labelled(labels, entry.centre_tap_label)),
        core=core,
    )


def _listed(items: Sequence[str]) -> str:
    """``items`` as a prose list: ``x``, ``x and y``, ``x, y and z``."""
    if len(items) < 3:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _reject_reason(
    entry: InductorDevice,
    polygon: kdb.Region,
    found: _Found,
    family_globs: Sequence[str],
) -> str | None:
    """Why the ``polygon`` marker (a single-polygon ``Region``) is not an
    ``entry.name``, or ``None`` when it is."""
    if polygon.interacting(found.text).is_empty():
        return (
            "its device text matches none of the recognised inductor families ("
            + _listed([f"'{glob}'" for glob in family_globs])
            + "): a different inductor family"
        )
    if not entry.centre_tap and not found.tap.interacting(polygon).is_empty():
        return (
            f"it has a '{entry.centre_tap_label}' (centre-tap) pin, which the "
            f"two-terminal '{entry.device_text_glob}' family does not take"
        )
    problems = []
    physical_pins: set[kdb.Polygon] = set()
    ports = zip(
        entry.port_labels, found.ports, found.drawn, entry.port_metals, strict=True
    )
    for label, port, drawn, metal in ports:
        pins = found.physical_pins(drawn, polygon)
        physical_pins.update(pins.each())
        drawn_count = pins.count()
        if drawn_count != 1:
            problems.append(
                f"no '{label}' pin"
                if drawn_count == 0
                else f"{drawn_count} '{label}' pins"
            )
        elif metal is not None and port.interacting(polygon).is_empty():
            problems.append(f"its '{label}' pin is not on {metal[0]}/{metal[1]}")
    if problems:
        wanted = [f"one '{label}'" for label in entry.port_labels]
        return (
            f"it needs exactly {_listed(wanted)} pin on its winding at the "
            f"marker edge ({'; '.join(problems)})"
        )
    if len(physical_pins) != len(entry.port_labels):
        return "each signal terminal needs a distinct pin polygon"
    if found.core.interacting(polygon).is_empty():
        ends = "both pins" if len(entry.port_labels) == 2 else "all three pins"
        return f"no winding metal touches {ends}"
    return None


def _judge(
    deck: ExtractionDeck,
    candidates: Sequence[tuple[int, _Found]],
    marker: kdb.Region,
) -> int | tuple[int, str]:
    """The index of the entry that recognises the ``marker`` polygon (a
    single-polygon ``Region``), else ``(index, reason)`` of the entry that
    explains why none does: the family whose text the label claims, or the
    first entry that saw the marker when no family's text does."""
    globs = tuple(deck.inductors[index].device_text_glob for index, _ in candidates)
    reasons: list[tuple[int, str]] = []
    claimed: list[tuple[int, str]] = []
    for index, item in candidates:
        reason = _reject_reason(deck.inductors[index], marker, item, globs)
        if reason is None:
            return index
        reasons.append((index, reason))
        if not marker.interacting(item.text).is_empty():
            claimed.append((index, reason))
    return (claimed or reasons)[0]


def _warning(layout: kdb.Layout, entry: InductorDevice, polygon, reason: str) -> str:
    centre = polygon.bbox().center()
    return (
        f"{entry.marker[0]}/{entry.marker[1]} marker near "
        f"({centre.x * layout.dbu:.3f}, {centre.y * layout.dbu:.3f}) um "
        f"carries an inductor label but is not extracted as an "
        f"'{entry.name}': {reason}. Its winding metal extracts as plain "
        "wire, which joins the winding's terminals into one net."
    )


def _recognitions(
    deck: ExtractionDeck,
    found: Sequence[_Found | None],
    valid: Sequence[kdb.Region],
    warnings: Sequence[Sequence[str]],
    shrink: int,
) -> tuple[InductorRecognition, ...]:
    """One :class:`InductorRecognition` per entry: its recognised markers with
    their winding and ports, and the diagnostics attributed to it."""
    import klayout.db as kdb

    empty = kdb.Region()
    recognitions = []
    for entry, item, good, messages in zip(
        deck.inductors, found, valid, warnings, strict=True
    ):
        if item is None or good.is_empty():
            recognitions.append(
                InductorRecognition(
                    entry, empty, empty, (), (), shrink, tuple(messages)
                )
            )
            continue
        recognitions.append(
            InductorRecognition(
                entry,
                good,
                item.core.interacting(good),
                tuple(item.physical_pins(drawn, good) for drawn in item.drawn),
                tuple(drawn & good for drawn in item.drawn),
                shrink,
                tuple(messages),
            )
        )
    return tuple(recognitions)


def cut_inductor_windings(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    metals: list[kdb.Region],
    vias: list[kdb.Region],
) -> tuple[list[kdb.Region], list[kdb.Region], tuple[InductorRecognition, ...]]:
    """Recognise every ``deck.inductors`` entry's windings and remove each
    recognised winding's metal from its ``windings`` layers (the same
    cut-then-extract order ``_resolve_resistors`` uses for a resistor body),
    so the port nets are no longer joined through the spiral, and its own
    vias from ``vias``: on the via layer between two adjacent ``windings``
    levels, the footprint that lands on the recognised core at *both* levels
    (issue #10235). Returns the cut ``metals`` and ``vias`` (the same lists
    when nothing is recognised) and one :class:`InductorRecognition` per
    entry, for :func:`connect_inductors`.

    Every inductor-labelled marker over winding metal is offered to the
    entries that found it until one recognises it, so only a family's own rule
    explains a marker its label claims: a recognised ``inductor3`` earns no
    "different family" diagnostic from the ``inductor2`` entry, and a
    malformed marker is reported once, by :func:`_judge`. Only *recognised*
    windings are cut: metal under a marker that fails recognition stays as
    drawn (and is reported), so a bad marker can never open a net.

    The via cut is just as narrow: left in, those vias land on the cut metal
    only, so they joined no net and ``dead_metal[]`` reported a recognised
    device's own underpass array as a missing connection. Only what joins
    recognised winding metal at both of its levels is the device's: a via
    that leaves the winding for other routing keeps that part, and one that
    merely shares the marker -- or sits under a marker no entry recognised --
    is untouched and stays eligible for ``dead_metal[]`` like any other
    routing.
    """
    import klayout.db as kdb

    if not deck.inductors:
        return metals, vias, ()
    for entry in deck.inductors:
        _check_entry(deck, entry)
    found = [_find(layout, top_cell, deck, entry, metals) for entry in deck.inductors]
    valid = [kdb.Region() for _ in deck.inductors]
    warnings: list[list[str]] = [[] for _ in deck.inductors]
    candidates: dict[
        tuple[tuple[int, int], kdb.PolygonWithProperties], list[tuple[int, _Found]]
    ] = {}
    for index, item in enumerate(found):
        if item is None:
            continue
        for polygon in item.labelled.each():
            key = (deck.inductors[index].marker, polygon)
            candidates.setdefault(key, []).append((index, item))
    for (_, polygon), entries in candidates.items():
        marker = kdb.Region(polygon)
        verdict = _judge(deck, entries, marker)
        if isinstance(verdict, int):
            valid[verdict] += marker
        else:
            index, reason = verdict
            warnings[index].append(
                _warning(layout, deck.inductors[index], polygon, reason)
            )
    recognitions = _recognitions(
        deck, found, valid, warnings, max(1, round(0.001 / layout.dbu))
    )
    cut, cut_vias = _cut_conductors(deck, metals, vias, recognitions)
    return cut, cut_vias, recognitions


def _cut_conductors(
    deck: ExtractionDeck,
    metals: list[kdb.Region],
    vias: list[kdb.Region],
    recognitions: Sequence[InductorRecognition],
) -> tuple[list[kdb.Region], list[kdb.Region]]:
    """``metals`` and ``vias`` with every recognised winding removed: its core
    from each ``windings`` layer and, from the via layer between two adjacent
    ``windings`` levels, the footprint on the core at both of them. Neither
    input is mutated."""
    cut = list(metals)
    cut_vias = list(vias)
    for recognition in recognitions:
        if recognition.core.is_empty():
            continue
        core: dict[int, kdb.Region] = {}
        for layer in recognition.entry.windings:
            level = deck.metals.index(layer)
            core[level] = metals[level] & recognition.core
            cut[level] = cut[level] - recognition.core
        for index in range(min(len(cut_vias), len(deck.metals) - 1)):
            if index in core and index + 1 in core:
                cut_vias[index] = cut_vias[index] - (core[index] & core[index + 1])
    return cut, cut_vias


def _log_warning(l2n: kdb.LayoutToNetlist, message: str) -> None:
    import klayout.db as kdb

    l2n.add_log_entry(kdb.LogEntryData(kdb.Severity.Warning, message))


def _wire_port(
    l2n: kdb.LayoutToNetlist,
    port: kdb.Region,
    levels: Sequence[int],
    metals: Sequence[kdb.Region],
    metal_labels: Sequence[Any],
) -> None:
    """Make a port pin conductor: it joins the routing of every ``levels``
    metal and any net label drawn on that metal's label layer."""
    l2n.connect(port)
    for level in levels:
        l2n.connect(port, metals[level])
        label = metal_labels[level] if level < len(metal_labels) else None
        if label is not None:
            l2n.connect(port, label)


def _substrate_layers(
    recognition: InductorRecognition,
    deck: ExtractionDeck,
    nwell: kdb.Region,
    isolation_islands: list[kdb.Region],
) -> list[tuple[kdb.Region, str | None]]:
    """The ``SUB`` candidates under the recognised markers, highest priority
    first, as ``(region, global net name)`` -- ``None`` meaning "joins the
    well net": the substrate outside every isolation island (the deck's
    ``substrate_net``), one per island (``<substrate_net>_iso<n>``, the same
    identities the MOS bodies there take), then the well, last, so it is only
    reached for a marker with no substrate or island under it. The well
    overlap is shrunk by 1 nm, which drops overlap slivers under 2 nm wide
    (a marker that merely abuts a well has no overlap to begin with)."""
    plain = recognition.markers - nwell
    outside, per_island = partition_region_by_islands(plain, isolation_islands)
    layers: list[tuple[kdb.Region, str | None]] = [(outside, deck.substrate_net)]
    layers += [
        (island, f"{deck.substrate_net}_iso{index}")
        for index, island in enumerate(per_island)
    ]
    layers.append(((recognition.markers & nwell).sized(-recognition.shrink_dbu), None))
    return layers


def connect_inductors(
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    recognitions: Sequence[InductorRecognition],
    metals: Sequence[kdb.Region],
    metal_labels: Sequence[Any],
    nwell: kdb.Region,
    isolation_islands: list[kdb.Region],
) -> None:
    """Wire and extract the recognised inductors into ``l2n`` (after the
    ``metals``/``metal_labels`` layers are registered).

    Each port pin is conductor: it joins the external routing on the entry's
    ``port_metal`` and any net label drawn on that metal's label layer, so a
    terminal is named and routed like any other net -- and, for a port the
    rule ties to one ``windings`` layer, on that layer too (the PCell
    declares ``inductor3``'s tap pin on TopMetal2, the PDK's LVS deck connects
    its pins on TopMetal1: a lead on either reaches the terminal). The winding
    itself is deliberately never connected. Every region handed to the
    extractor is registered first: ``extract_devices`` accepts a flat region
    only through the alias its registration creates. Also logs the
    diagnostics of every inductor-labelled marker that was not recognised.
    """
    for recognition in recognitions:
        for message in recognition.warnings:
            _log_warning(l2n, message)
        if recognition.markers.is_empty():
            continue
        entry = recognition.entry
        port_metal = deck.metals.index(entry.port_metal)
        regions: dict[str, kdb.ShapeCollection] = {"marker": recognition.markers}
        l2n.register(recognition.markers, f"{entry.name}_marker")
        ports = zip(
            port_layers(entry),
            recognition.ports,
            recognition.terminals,
            entry.port_metals,
            strict=True,
        )
        for layer, port, terminal, metal in ports:
            l2n.register(port, f"{entry.name}_{layer}_pin")
            l2n.register(terminal, f"{entry.name}_{layer}")
            # The extractor groups devices using the local terminal shape.
            # The whole pin can carry a net beyond the marker boundary.
            regions[layer] = terminal
            l2n.connect(terminal, port)
            levels = [port_metal]
            if metal is not None and metal != entry.port_metal:
                levels.append(deck.metals.index(metal))
            _wire_port(l2n, port, levels, metals, metal_labels)
        substrates = _substrate_layers(recognition, deck, nwell, isolation_islands)
        for index, (region, net) in enumerate(substrates):
            l2n.register(region, f"{entry.name}_sub{index}")
            regions[f"sub{index}"] = region
            if net is None:
                l2n.connect(region, nwell)
            else:
                l2n.connect_global(region, net)
        l2n.extract_devices(build_inductor_extractor(entry, len(substrates)), regions)
