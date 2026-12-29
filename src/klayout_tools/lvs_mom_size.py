"""``cap_cmomi`` size compare by PCell tile count (issue #11832).

A ``cap_cmomi`` layout device's ``W``/``L`` are its recognition marker's
extents, not the PCell's ``w``/``l`` (issue #11789), so comparing the numbers
mismatches a cell instantiated with exactly the schematic's parameters. The
PCell floors ``w``/``l`` to whole unit tiles, so the tile counts are what both
sides can state, and ``NetlistComparer`` is given a parameter compare over
those. (The PDK's own deck does not compare the size at all.)

One function of a device's ``(W, L)`` reads either side:

* a pair equal to a layout marker that does *not* read as the PCell's
  (unmeasured feed, undrawable or ambiguous extents) stays two plain numbers,
  so it matches those extents and nothing else;
* a value equal to the extent of a layout marker that does read as the PCell's
  (what ``klt extract`` writes) is that marker's tile count;
* any other positive value is a PCell ``w``/``l``.

Reading both sides alike keeps the compare a consistent ordering, which the
comparer needs to pair devices. No netlist value is changed, and ``compare()``
stays the only source of the verdict.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from typing import Any

from .extract_base import MOM_FEED_TOKENS
from .extract_mom_capacitor_class import (
    MomMarkerAxis,
    mom_capacitor_has_feed,
    mom_marker_axes,
)
from .lvs_base import _PARAM_DISPLAY_NAMES, find_device_class

#: The disclosure of a pair accepted on equal tile counts, not equal values.
CATEGORY_DEVICE_PARAMETER_TILE_MATCHED = "device.parameter_tile_matched"

_AXES = ("W", "L")


def marker_extent_details(feed: int, name: str, axis: MomMarkerAxis) -> dict[str, Any]:
    """``details.marker_extent`` for axis ``name`` (``"W"``/``"L"``) of a layout
    marker with feed code ``feed``."""
    return {
        "feed": MOM_FEED_TOKENS[feed],
        "pcell_parameter": name.lower(),
        "tile_um": axis.tile_um,
        "overhang_um": axis.overhang_um,
        "layout_tiles": axis.tiles,
    }


def _nm(value_um: float) -> float:
    """``value_um`` in whole nanometres, as ``mom_marker_axes`` fits extents."""
    return round(value_um * 1000) if math.isfinite(value_um) else value_um


def _parameter_ids(device_class: Any) -> dict[str, int]:
    return {p.name: p.id() for p in device_class.parameter_definitions()}


def _devices(netlist: Any, class_name: str) -> Iterator[Any]:
    for circuit in netlist.each_circuit():
        for device in circuit.each_device():
            if device.device_class().name.lower() == class_name:
                yield device


def _marker_reading(
    device: Any, ids: Mapping[str, int]
) -> tuple[int, dict[str, MomMarkerAxis]]:
    """``(feed code, axes)`` of one layout device; no axes unless its marker
    reads as the PCell's."""
    feed = round(device.parameter(ids["FEED"]))
    extents = {name: device.parameter(ids[name]) for name in _AXES}
    return feed, mom_marker_axes(feed, extents)


def _tile_compare(devices: list[Any], ids: Mapping[str, int]) -> Any | None:
    """The ``kdb.GenericDeviceParameterCompare`` for one class, built from its
    layout ``devices``; ``None`` when no marker reads as the PCell's, which
    leaves the class on the ordinary numeric compare."""
    import klayout.db as kdb

    pcell_axes: dict[str, MomMarkerAxis] = {}
    extent_tiles: dict[str, dict[float, int]] = {name: {} for name in _AXES}
    plain_pairs: set[tuple[float, ...]] = set()
    for device in devices:
        _, axes = _marker_reading(device, ids)
        if not axes:
            plain_pairs.add(tuple(_nm(device.parameter(ids[n])) for n in _AXES))
            continue
        # Any feed's axes will do: `requested_tiles` reads only the tile pitch
        # and floor, which no feed changes.
        pcell_axes = axes
        for name in _AXES:
            extent_tiles[name][_nm(device.parameter(ids[name]))] = axes[name].tiles
    if not pcell_axes:
        return None

    def read(name: str, value: float, plain: bool) -> tuple[int, float]:
        if plain or not 0 < value < math.inf:
            return 1, round(value, 6)
        tiles = extent_tiles[name].get(_nm(value))
        return 0, pcell_axes[name].requested_tiles(value) if tiles is None else tiles

    class _TileCompare(kdb.GenericDeviceParameterCompare):
        def sizes(self, device: Any) -> tuple[tuple[int, float], ...]:
            """``(W, L)`` as ``(0, tiles)``, or ``(1, um)`` for a plain number."""
            values = [device.parameter(ids[name]) for name in _AXES]
            plain = tuple(map(_nm, values)) in plain_pairs
            return tuple(
                read(name, value, plain)
                for name, value in zip(_AXES, values, strict=True)
            )

        def less(self, a: Any, b: Any) -> bool:
            return self.sizes(a) < self.sizes(b)

    # The stub requires a `param_id`; a custom comparer takes none (passing one
    # aborts the interpreter).
    return _TileCompare()  # type: ignore[call-arg]


def apply_mom_size_compare(
    compare_parameters: Mapping[str, Any] | None,
    layout_netlist: Any,
    reference_netlist: Any,
) -> None:
    """Compare ``cap_cmomi`` size by tile count, on both netlists' classes.

    Must run before the comparer is built. A class named in
    ``options.compare_parameters`` is left to that option, which compares the
    named parameters as plain numbers.
    """
    named = {name.lower() for name in compare_parameters or {}}
    for layout_class in list(layout_netlist.each_device_class()):
        name = layout_class.name.lower()
        if not mom_capacitor_has_feed(name) or name in named:
            continue
        reference_class = find_device_class(reference_netlist, name)
        if reference_class is None:
            continue
        ids = _parameter_ids(layout_class)
        reference_ids = _parameter_ids(reference_class)
        if not {*_AXES, "FEED"} <= ids.keys() or any(
            reference_ids.get(axis) != ids[axis] for axis in _AXES
        ):
            continue
        rule = _tile_compare(list(_devices(layout_netlist, name)), ids)
        if rule is not None:
            layout_class.equal_parameters = rule
            reference_class.equal_parameters = rule


def mom_size_agrees(a: Any, b: Any, parameter: str) -> bool:
    """Whether the tile compare installed on layout device ``a``'s class reads
    ``a`` and ``b`` as the same size on ``parameter``. ``False`` for any other
    parameter or class, so the ordinary numeric test decides there."""
    if parameter not in _AXES:
        return False
    rule = getattr(a.device_class(), "equal_parameters", None)
    sizes = getattr(rule, "sizes", None)
    if sizes is None:
        return False
    index = _AXES.index(parameter)
    return sizes(a)[index] == sizes(b)[index]


def mom_size_disclosures(logger: Any) -> list[dict[str, Any]]:
    """One ``warning`` per matched device pair and axis whose values differ but
    draw the same tile count, so that ``match`` is not read as equal values."""
    from .lvs import _name_or_none
    from .lvs_mismatch import _mismatch, _values_differ

    entries: list[dict[str, Any]] = []
    for a, b in logger.device_matches:
        for name in _AXES:
            if not mom_size_agrees(a, b, name):
                continue
            ids = _parameter_ids(a.device_class())
            a_value, b_value = a.parameter(ids[name]), b.parameter(ids[name])
            if not _values_differ(a_value, b_value):
                continue
            feed, axes = _marker_reading(a, ids)
            if not axes:
                continue
            axis = axes[name]
            display_name = _PARAM_DISPLAY_NAMES[name]
            entries.append(
                _mismatch(
                    CATEGORY_DEVICE_PARAMETER_TILE_MATCHED,
                    "warning",
                    f"matched device parameter '{display_name}' was compared by "
                    "PCell tile count: the layout value is the cap_cmomi "
                    "recognition marker's extent, and the reference value draws "
                    f"the same n={axis.tiles} tiles, n = "
                    f"{axis.tile_count_formula(name.lower())} -- a size "
                    "difference inside one tile is not verified (see "
                    "docs/cli/lvs.md, 'device.parameter_tile_matched')",
                    "both",
                    device={
                        "layout": _name_or_none(a),
                        "reference": _name_or_none(b),
                        "class": a.device_class().name,
                    },
                    property_={
                        "name": display_name,
                        "layout": a_value,
                        "reference": b_value,
                    },
                    details={"marker_extent": marker_extent_details(feed, name, axis)},
                )
            )
    return entries
