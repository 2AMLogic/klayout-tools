"""``device.property`` entries for one device pair whose parameters differ.

Split out of ``lvs_mismatch.py`` (issue #9385) to keep that module under its
per-file size ceiling. Functions that need ``lvs_mismatch`` or ``lvs`` import
them locally to keep the import graph acyclic.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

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
    # Implies the epsilon test: the bare `!=` the degraded pair was proved on
    # would report the round-trip noise that epsilon exists to swallow.
    differs = _values_differ_beyond_float_noise if degraded_pair else _values_differ
    # Issue #9428: index the other device only by parameters both classes declare.
    for param in shared_parameter_definitions(a.device_class(), b.device_class()) or ():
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
        entries.append(
            _mismatch(
                CATEGORY_DEVICE_PROPERTY,
                "error",
                f"matched device parameter '{display_name}' differs",
                "both",
                device=device,
                property_={
                    "name": display_name,
                    "layout": a_value,
                    "reference": b_value,
                },
                details=details,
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
