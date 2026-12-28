"""Device-class partition of a top cell's bbox for ``klt economy
--device-classes`` (issue #8990).

``klt economy --attribute`` partitions a top bbox into child instance
bboxes, which says nothing about a leaf cell: it has no children. This
module answers what a leaf's box is *made of* -- the flattened bbox split,
disjointly, into ``mos``, ``resistor``, ``capacitor``, ``tap``, ``routing``
and ``spacing`` -- because a cell over its area budget needs a different
fix depending on which of those is oversized.

Which layers make a device is the deck's knowledge, never a hardcoded
table. One resolved :class:`DeviceClassSpec` drives the partition, built
from either of two inputs that share the field names of
:class:`~klayout_tools.decks.extraction.ExtractionDeck`:

- ``--deck NAME``: a registered extraction deck (:func:`spec_from_deck`);
- ``--device-class-map FILE``: a JSON "partial deck" for a PDK without a
  curated deck (:func:`spec_from_map`).

Every class is a 2D region over the flattened layout, carved out of what
the classes before it already took (priority ``capacitor``, ``resistor``,
``mos``, ``tap``, ``routing``), so the classes are disjoint by
construction and ``spacing`` -- the bbox minus their union -- closes the
sum:

``capacitor``
    Every ``capacitors[]`` entry's ``top_plate`` plus the ``bottom_plate``
    polygons that interact with it.
``resistor``
    Every ``resistors[]`` entry's ``body & marker``, narrowed by its
    ``requires`` layers and minus its ``excludes`` layers. An
    ``abutting_heads`` entry (its ``body`` layer is only the two terminal
    heads) takes ``marker`` instead of ``body & marker``.
``mos``
    The merged ``active`` polygons that interact with ``active & poly`` --
    the whole diffusion, source/drain included.
``tap``
    ``tap`` (where the deck declares a distinct one) plus ``active``,
    minus the three classes above: diffusion with no gate over it and
    outside any recognised device.
``routing``
    ``poly`` plus the deck's conductors (``metals``, ``vias``,
    ``contact``, ``poly_interconnect``) minus the four classes above, so a
    conductor drawn over a device is the device, not routing.
``spacing``
    The bbox minus everything above. Wells and implants are neither
    conductors nor classes, so their area is reported here.

Bipolar, diode, inductor and MOS-capacitor families are not classes
either: their area falls into ``tap``/``routing``/``spacing``.

Pure library; ``klayout.db`` and the deck registry are imported lazily.
Split out of :mod:`klayout_tools.economy` to keep that module under the
file-size ratchet; used by ``economy_report(..., device_classes=True)``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._layout import region
from ._paths import load_spec_json, parse_layer_datatype, reject_unknown_keys

if TYPE_CHECKING:
    from .decks.extraction import ExtractionDeck

#: The reported classes, in output order; ``spacing`` closes the partition.
DEVICE_CLASSES: tuple[str, ...] = (
    "mos",
    "resistor",
    "capacitor",
    "tap",
    "routing",
    "spacing",
)

#: Absolute tolerance (um^2) within which the class areas must sum to the
#: bbox area. The partition is exact in integer dbu^2, so the residual
#: leaves zero only through the float conversion.
DEVICE_CLASS_TOLERANCE_UM2 = 1e-3

_MAP_KEYS: tuple[str, ...] = (
    "active",
    "poly",
    "tap",
    "conductors",
    "resistors",
    "capacitors",
)
_RESISTOR_KEYS: tuple[str, ...] = ("body", "marker", "requires", "excludes", "topology")
_CAPACITOR_KEYS: tuple[str, ...] = ("top_plate", "bottom_plate")


@dataclass(frozen=True)
class ResistorMarker:
    """One drawn-resistor recognition entry: ``ResistorDevice``'s geometry
    fields, or one ``resistors[]`` map entry."""

    body: tuple[int, int]
    marker: tuple[int, int]
    requires: tuple[tuple[int, int], ...] = ()
    excludes: tuple[tuple[int, int], ...] = ()
    topology: str = "overlap"


@dataclass(frozen=True)
class CapacitorPlates:
    """One MiM recognition entry: ``CapacitorDevice``'s two plate layers."""

    top_plate: tuple[int, int]
    bottom_plate: tuple[int, int]


@dataclass(frozen=True)
class DeviceClassSpec:
    """The layers a device-class partition reads (see the module doc)."""

    active: tuple[int, int]
    poly: tuple[int, int]
    tap: tuple[int, int] | None
    conductors: tuple[tuple[int, int], ...]
    resistors: tuple[ResistorMarker, ...] = ()
    capacitors: tuple[CapacitorPlates, ...] = ()


def _economy_error() -> type[Exception]:
    from .economy import EconomyError  # lazy: economy imports this module

    return EconomyError


def deck_conductors(deck: ExtractionDeck) -> tuple[tuple[int, int], ...]:
    """The deck's routing conductors: ``metals``, ``vias`` and ``contact``,
    plus ``poly_interconnect`` where the deck declares one."""
    conductors = (*deck.metals, *deck.vias, deck.contact)
    if deck.poly_interconnect is not None:
        conductors += (deck.poly_interconnect,)
    return conductors


def spec_from_deck(deck: ExtractionDeck) -> DeviceClassSpec:
    """The partition spec for a registered extraction deck."""
    return DeviceClassSpec(
        active=deck.active,
        poly=deck.poly,
        tap=deck.tap,
        conductors=deck_conductors(deck),
        resistors=tuple(
            ResistorMarker(r.body, r.marker, r.requires, r.excludes, r.topology)
            for r in deck.resistors
        ),
        capacitors=tuple(
            CapacitorPlates(c.top_plate, c.bottom_plate) for c in deck.capacitors
        ),
    )


def _layer_list(
    raw: Any, path: str, field: str, error: type[Exception]
) -> tuple[tuple[int, int], ...]:
    """A ``"<layer>/<datatype>"`` array; absent/``null`` reads as empty."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise error(
            f"spec '{path}': {field} must be an array of '<layer>/<datatype>' strings"
        )
    return tuple(
        parse_layer_datatype(item, path, f"{field}[{i}]", error)
        for i, item in enumerate(raw)
    )


def _required_layer(
    obj: dict[str, Any], key: str, path: str, where: str, error: type[Exception]
) -> tuple[int, int]:
    field = f"{where}.{key}" if where else key
    if key not in obj:
        raise error(f"spec '{path}': {field} is required")
    return parse_layer_datatype(obj[key], path, field, error)


def _objects(
    raw: Any,
    path: str,
    field: str,
    allowed: tuple[str, ...],
    error: type[Exception],
) -> list[tuple[dict[str, Any], str]]:
    """``(object, path)`` per entry of the optional object array ``field``
    (absent/``null`` reads as empty), each already checked for unknown
    keys."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise error(f"spec '{path}': {field} must be an array of JSON objects")
    entries: list[tuple[dict[str, Any], str]] = []
    for i, entry in enumerate(raw):
        where = f"{field}[{i}]"
        if not isinstance(entry, dict):
            raise error(f"spec '{path}': {where} must be a JSON object")
        reject_unknown_keys(entry, allowed, path, where, error)
        entries.append((entry, where))
    return entries


def _topology(raw: Any, path: str, where: str, error: type[Exception]) -> str:
    from .decks.extraction import RESISTOR_TOPOLOGIES

    if raw is None:
        return "overlap"
    if raw not in RESISTOR_TOPOLOGIES:
        raise error(
            f"spec '{path}': {where}.topology must be one of "
            f"{', '.join(RESISTOR_TOPOLOGIES)} (got {raw!r})"
        )
    return str(raw)


def _resistors(
    raw: Any, path: str, error: type[Exception]
) -> tuple[ResistorMarker, ...]:
    return tuple(
        ResistorMarker(
            body=_required_layer(entry, "body", path, where, error),
            marker=_required_layer(entry, "marker", path, where, error),
            requires=_layer_list(
                entry.get("requires"), path, f"{where}.requires", error
            ),
            excludes=_layer_list(
                entry.get("excludes"), path, f"{where}.excludes", error
            ),
            topology=_topology(entry.get("topology"), path, where, error),
        )
        for entry, where in _objects(raw, path, "resistors", _RESISTOR_KEYS, error)
    )


def _capacitors(
    raw: Any, path: str, error: type[Exception]
) -> tuple[CapacitorPlates, ...]:
    return tuple(
        CapacitorPlates(
            top_plate=_required_layer(entry, "top_plate", path, where, error),
            bottom_plate=_required_layer(entry, "bottom_plate", path, where, error),
        )
        for entry, where in _objects(raw, path, "capacitors", _CAPACITOR_KEYS, error)
    )


def spec_from_map(path: str) -> DeviceClassSpec:
    """The partition spec for a ``--device-class-map`` JSON file, raising
    :class:`~klayout_tools.economy.EconomyError` for an unreadable,
    malformed or incomplete map.

    The map is a JSON object with ``active``, ``poly`` and ``conductors``
    (an array of ``"<layer>/<datatype>"`` strings) required, and ``tap``,
    ``resistors[]`` (``body``, ``marker``, ``requires``, ``excludes``,
    ``topology``) and ``capacitors[]`` (``top_plate``, ``bottom_plate``)
    optional. Fields are checked in that order, so the first missing or
    malformed one is the one named. An optional field set to ``null`` reads
    as absent; any other key is rejected rather than ignored.
    """
    error = _economy_error()
    data = load_spec_json(path, error)
    reject_unknown_keys(data, _MAP_KEYS, path, "", error)
    active = _required_layer(data, "active", path, "", error)
    poly = _required_layer(data, "poly", path, "", error)
    tap = (
        None
        if data.get("tap") is None
        else parse_layer_datatype(data["tap"], path, "tap", error)
    )
    if data.get("conductors") is None:
        raise error(f"spec '{path}': conductors is required")
    conductors = _layer_list(data["conductors"], path, "conductors", error)
    resistors = _resistors(data.get("resistors"), path, error)
    capacitors = _capacitors(data.get("capacitors"), path, error)
    return DeviceClassSpec(
        active=active,
        poly=poly,
        tap=tap,
        conductors=conductors,
        resistors=resistors,
        capacitors=capacitors,
    )


def check_device_class_args(
    deck: str | None, device_class_map: str | None, device_classes: bool
) -> None:
    """Refuse an invalid ``--device-classes`` flag combination with
    :class:`~klayout_tools.economy.EconomyError`: the block needs exactly
    one layer source, and a source named without the block is an error
    rather than a silent no-op."""
    sources = [
        flag
        for flag, value in (("--deck", deck), ("--device-class-map", device_class_map))
        if value is not None
    ]
    if len(sources) == 2:
        problem = (
            "--device-classes takes exactly one of --deck or "
            "--device-class-map, not both"
        )
    elif not device_classes:
        problem = f"{sources[0]} requires --device-classes" if sources else ""
    else:
        problem = (
            ""
            if sources
            else "--device-classes requires exactly one of --deck or --device-class-map"
        )
    if problem:
        raise _economy_error()(problem)


def resolve_device_class_spec(
    deck: str | None, device_class_map: str | None
) -> tuple[DeviceClassSpec, str]:
    """``(spec, source)`` from the one layer source that is set; ``source``
    is the deck name or the map path as given."""
    if deck is not None:
        from .decks import UnknownExtractionDeckError, get_extraction_deck

        try:
            return spec_from_deck(get_extraction_deck(deck)), deck
        except UnknownExtractionDeckError as exc:
            raise _economy_error()(str(exc)) from exc
    if device_class_map is None:
        raise _economy_error()(
            "--device-classes requires exactly one of --deck or --device-class-map"
        )
    return spec_from_map(device_class_map), device_class_map


def attach_device_classes(
    report: dict[str, Any],
    kdb: Any,
    layout: Any,
    top_cell: Any,
    bbox: Any,
    dbu: float,
    device_classes: bool,
    deck: str | None,
    device_class_map: str | None,
) -> None:
    """Add ``device_classes`` to ``report`` when ``device_classes`` is on;
    without the flag ``report`` is left untouched. The flag combination has
    already been vetted by :func:`check_device_class_args`."""
    if not device_classes:
        return
    spec, source = resolve_device_class_spec(deck, device_class_map)
    report["device_classes"] = device_class_block(
        kdb, layout, top_cell, bbox, dbu, spec, source
    )


def _capacitor_plates(get: Any, capacitors: tuple[CapacitorPlates, ...]) -> list[Any]:
    """Per entry, its ``top_plate`` plus the ``bottom_plate`` polygons that
    interact with it."""
    plates = []
    for capacitor in capacitors:
        top = get(capacitor.top_plate).merged()
        plates.append(top + get(capacitor.bottom_plate).merged().interacting(top))
    return plates


def _resistor_segments(get: Any, resistors: tuple[ResistorMarker, ...]) -> list[Any]:
    """Per entry, its recognised segment: ``body & marker`` (``marker``
    alone for ``abutting_heads``), inside every ``requires`` layer and
    outside every ``excludes`` layer."""
    segments = []
    for resistor in resistors:
        segment = get(resistor.marker)
        if resistor.topology == "overlap":
            segment = segment & get(resistor.body)
        for layer in resistor.requires:
            segment = segment & get(layer)
        for layer in resistor.excludes:
            segment = segment - get(layer)
        segments.append(segment)
    return segments


def class_regions(
    kdb: Any, layout: Any, top_cell: Any, bbox: Any, spec: DeviceClassSpec
) -> dict[str, Any]:
    """The six disjoint class regions (database units) that partition
    ``bbox``; the module doc gives the definitions and the priority.

    Each layer is flattened once -- a deck names the same layer several
    times over (``poly`` is the gate and every poly resistor's ``body``) --
    and the cached ``Region`` is never mutated: only the boolean operators
    are used, each of which returns a new region. The conductor union is
    merged before it is carved: subtracting from the unmerged union of a
    routed layout is several times slower for the same areas.
    """

    flattened: dict[tuple[int, int], Any] = {}

    def get(layer: tuple[int, int]) -> Any:
        if layer not in flattened:
            flattened[layer] = region(layout, top_cell, layer)
        return flattened[layer]

    capacitor = kdb.Region()
    for plates in _capacitor_plates(get, spec.capacitors):
        capacitor = capacitor + plates
    resistor = kdb.Region()
    for segment in _resistor_segments(get, spec.resistors):
        resistor = resistor + segment
    resistor = resistor - capacitor
    active = get(spec.active)
    mos = active.merged().interacting(active & get(spec.poly)) - capacitor - resistor
    devices = capacitor + resistor + mos
    tap_layer = kdb.Region() if spec.tap is None else get(spec.tap)
    tap = (tap_layer + active) - devices
    conductors = get(spec.poly)
    for layer in spec.conductors:
        conductors = conductors + get(layer)
    routing = conductors.merged() - devices - tap
    spacing = kdb.Region(bbox) - devices - tap - routing
    return {
        "mos": mos,
        "resistor": resistor,
        "capacitor": capacitor,
        "tap": tap,
        "routing": routing,
        "spacing": spacing,
    }


def device_class_block(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    bbox: Any,
    dbu: float,
    spec: DeviceClassSpec,
    source: str,
) -> dict[str, Any]:
    """The ``device_classes`` report block: each class's area in um^2
    (from its own ``Region``, in integer dbu^2), the bbox area, and the
    ``sums_to_total`` check of one against the other."""
    regions = class_regions(kdb, layout, top_cell, bbox, spec)
    areas_dbu2 = {name: regions[name].area() for name in DEVICE_CLASSES}
    total_dbu2 = sum(areas_dbu2.values())
    residual_um2 = (bbox.area() - total_dbu2) * dbu * dbu
    return {
        "source": source,
        "classes": {name: areas_dbu2[name] * dbu * dbu for name in DEVICE_CLASSES},
        "sum_um2": total_dbu2 * dbu * dbu,
        "bbox_area_um2": bbox.area() * dbu * dbu,
        "residual_um2": residual_um2,
        "tolerance_um2": DEVICE_CLASS_TOLERANCE_UM2,
        "sums_to_total": abs(residual_um2) <= DEVICE_CLASS_TOLERANCE_UM2,
    }
