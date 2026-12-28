"""``device.property`` entries for one device pair whose parameters differ.

Split out of ``lvs_mismatch.py`` (issue #9385) to keep that module under its
per-file size ceiling. Functions that need ``lvs_mismatch`` or ``lvs`` import
them locally to keep the import graph acyclic.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .extract_base import MOM_FEED_TOKENS
from .extract_mom_capacitor_class import mom_capacitor_has_feed, mom_marker_axes
from .lvs_base import _PARAM_DISPLAY_NAMES, _PARAM_REL_EPSILON, CATEGORY_DEVICE_PROPERTY

if TYPE_CHECKING:
    from .lvs_mismatch import ExcludedParameters


def _values_differ_beyond_float_noise(a_value: float, b_value: float) -> bool:
    """:func:`~klayout_tools.lvs_mismatch._values_differ` without its absolute
    floor (issue #9385).

    ``_PARAM_ABS_EPSILON`` is micron-scale, so as a floor it reads every
    farad-scale capacitance difference as equal. The round-trip noise that
    floor exists to swallow is *relative* and is still swallowed here, at any
    parameter scale; zero against nonzero counts as a difference, as
    :func:`~klayout_tools.lvs_mismatch_tolerance._relative_delta` has it.
    """
    return abs(a_value - b_value) > _PARAM_REL_EPSILON * max(abs(a_value), abs(b_value))


def _mom_marker_extent_notes(a: Any, b: Any) -> dict[str, tuple[str, dict[str, Any]]]:
    """``{<property name>: (<description suffix>, <details>)}`` for the
    ``w_um``/``l_um`` of a ``cap_cmomi`` layout device ``a`` paired with
    reference device ``b`` (issue #11789).

    Those values are the recognition marker's extents, not the PCell's
    ``w``/``l``, so a reference carrying the cell's own parameters mismatches;
    this says so and relates the two. Explanation only: the verdict and the
    reported values are unchanged. Empty unless the layout marker reads as
    that PCell's (:func:`~klayout_tools.extract_mom_capacitor_class.mom_marker_axes`).
    """
    if not mom_capacitor_has_feed(a.device_class().name.lower()):
        return {}
    ids = {p.name: p.id() for p in a.device_class().parameter_definitions()}
    if not {"W", "L", "FEED"} <= ids.keys():
        return {}
    feed = round(a.parameter(ids["FEED"]))
    axes = mom_marker_axes(feed, {name: a.parameter(ids[name]) for name in ("W", "L")})
    notes: dict[str, tuple[str, dict[str, Any]]] = {}
    for name, axis in axes.items():
        display_name = _PARAM_DISPLAY_NAMES[name]
        pcell_name = name.lower()
        relation = f"{display_name} = n*{axis.tile_um:g}"
        if axis.overhang_um:
            relation += f" + {axis.overhang_um:g}"
        floor = f"floor({pcell_name}/{axis.tile_um:g})"
        if axis.min_tiles > 1:
            floor = f"max({axis.min_tiles}, {floor})"
        note = (
            "; the layout value is the cap_cmomi recognition marker's extent, "
            f"not the PCell's '{pcell_name}' (feed={MOM_FEED_TOKENS[feed]}: "
            f"{relation}, n = {floor}; this layout has n={axis.tiles}"
        )
        extent = {
            "feed": MOM_FEED_TOKENS[feed],
            "pcell_parameter": pcell_name,
            "tile_um": axis.tile_um,
            "overhang_um": axis.overhang_um,
            "layout_tiles": axis.tiles,
        }
        reference_value = b.parameter(ids[name])
        if reference_value > 0:
            tiles = axis.requested_tiles(reference_value)
            extent["reference_as_pcell_tiles"] = tiles
            note += (
                f", and the reference value read as the PCell's '{pcell_name}' "
                f"gives n={tiles}"
            )
        notes[display_name] = (note + ")", {"marker_extent": extent})
    return notes


def _classify_param_mismatch(
    a: Any,
    b: Any,
    excluded_parameters: ExcludedParameters | None = None,
    details: dict[str, Any] | None = None,
    degraded_pair: bool = False,
) -> list[dict[str, Any]]:
    """Turn one ``match_devices_with_different_parameters`` event into one
    ``device.property`` mismatch entry per parameter that actually differs:
    the comparer flags the *device pair*, not which specific parameter, so
    this function identifies that itself.

    A parameter this run explicitly excluded from the compare
    (``excluded_parameters``, issue #2461) is skipped: it is already
    disclosed as ``device.placeholder_value``/``device.parameter_excluded``,
    and the engine never compared it, so an error-severity finding on it
    would contradict the same report's own disclosure. ``details`` is
    attached to every entry (the fold-lineage evidence, issue #9208).

    ``degraded_pair`` (issue #9385): ``a``/``b`` are the issue #282 pair
    that :func:`~klayout_tools.lvs_mismatch._degraded_param_pair`
    reconstructed from the unmatched cascade, on a bare ``!=`` -- the
    comparer itself emitted no parameter event for it. There a parameter is
    named when it differs beyond *relative* float noise
    (:func:`_values_differ_beyond_float_noise`) rather than by the epsilon,
    whose micron-scale floor swallows a farad-scale capacitance and left only
    the nameless generic entry below. Pairs the comparer itself matched keep
    the epsilon.
    """
    from .lvs import _name_or_none
    from .lvs_mismatch import (
        _fold_derived_param_entries,
        _mismatch,
        _param_pair_is_comparable,
        _values_differ,
    )
    from .lvs_resistor_bends import shared_parameter_definitions

    class_name = a.device_class().name
    device = {
        "layout": _name_or_none(a),
        "reference": _name_or_none(b),
        "class": class_name,
    }
    entries: list[dict[str, Any]] = []
    # Issue #9428: index the other device only by parameters both classes declare.
    shared = shared_parameter_definitions(a.device_class(), b.device_class()) or ()
    marker_notes = _mom_marker_extent_notes(a, b) if shared else {}
    # Implies the epsilon test: the bare `!=` the degraded pair was proved on
    # would report the round-trip noise that epsilon exists to swallow.
    differs = _values_differ_beyond_float_noise if degraded_pair else _values_differ
    for param in shared:
        a_value = a.parameter(param.id())
        b_value = b.parameter(param.id())
        if not _param_pair_is_comparable(
            param.name,
            a_value,
            b_value,
            class_name=class_name,
            excluded_parameters=excluded_parameters,
        ):
            continue
        if not differs(a_value, b_value):
            continue
        display_name = _PARAM_DISPLAY_NAMES.get(param.name, param.name.lower())
        description = f"matched device parameter '{display_name}' differs"
        entry_details = details
        if display_name in marker_notes:
            note, extent_details = marker_notes[display_name]
            description += note
            entry_details = {**(details or {}), **extent_details}
        entries.append(
            _mismatch(
                CATEGORY_DEVICE_PROPERTY,
                "error",
                description,
                "both",
                device=device,
                property_={
                    "name": display_name,
                    "layout": a_value,
                    "reference": b_value,
                },
                details=entry_details,
            )
        )
    entries = _fold_derived_param_entries(entries)
    if not entries:
        # The comparer's own (stricter) tolerance flagged a difference this
        # module's epsilon didn't reproduce -- report the device pair generically
        # (the `run_lvs` empty-mismatches guard's safety-net principle).
        entries.append(
            _mismatch(
                CATEGORY_DEVICE_PROPERTY,
                "error",
                "matched device parameters differ",
                "both",
                device=device,
                details=details,
            )
        )
    return entries
