"""``device_map`` object-entry field parsing for the netlist normalizer
(issues #2459, #8242).

Split out of :mod:`klayout_tools.netlist_normalize`, which owns the rest of
the ``device_map`` resolution, for the same reason
:mod:`klayout_tools._capacitor_mf` was: one self-contained validation rule,
in a module that is already among the package's largest. ``NormalizeError``
is imported *inside* the functions -- ``netlist_normalize`` imports this
module at module level, so the deferred import is what keeps the pair
acyclic, the idiom ``_capacitor_mf`` and ``_diode_card`` use for the same
exception.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ._jsonnum import is_number

if TYPE_CHECKING:
    from .pdk_models import DeviceLookup

#: What a ``length_um``/``width_um`` key states, for its error message.
_FIXED_DIMENSION_MEANING = (
    "the fixed dimension in micrometres this subcircuit's name bakes in"
)

AREA_KEY = "emitter_area_um2"
PERIMETER_KEY = "emitter_perimeter_um"
_EMITTER_KEYS = (AREA_KEY, PERIMETER_KEY)


def parse_device_map_number(
    name: str, value: dict[str, object], key: str, *, meaning: str | None = None
) -> float | None:
    """Parse one ``device_map`` object entry's optional number-valued field
    (``"length_um"``/``"width_um"``, issue #2459; the bipolar emitter keys
    of :func:`with_device_map_emitter`) into a positive float, or ``None``
    when the key is absent (the common case -- nothing stated). Rejects a
    non-numeric or non-positive value with a named error, the same
    discipline as every other object-entry field; ``meaning`` completes the
    "must be a number" message with what the key states (the
    fixed-dimension wording by default).
    """
    from .netlist_normalize import NormalizeError

    if key not in value:
        return None
    raw = value[key]
    if not is_number(raw):
        raise NormalizeError(
            f"device_map entry '{name}': '{key}' must be a number "
            f"({meaning or _FIXED_DIMENSION_MEANING}), found {type(raw).__name__}"
        )
    if raw <= 0:
        raise NormalizeError(
            f"device_map entry '{name}': '{key}' must be a positive number, "
            f"found {raw!r}"
        )
    return float(raw)


def with_device_map_emitter(
    lookup: DeviceLookup, name: str, value: dict[str, object]
) -> DeviceLookup:
    """``lookup`` carrying the emitter geometry a ``device_map`` object entry
    states (issue #8242), or ``lookup`` itself when it states none.

    ``emitter_area_um2`` names the nominal emitter area in square
    micrometres: ``AE`` is a *compared* parameter of
    ``DeviceClassBJT3Transistor``, so a bipolar binding that cannot state it
    compares as zero against the layout side's extracted area. The optional
    ``emitter_perimeter_um`` (micrometres) replaces the square-emitter
    ``PE = 4 * sqrt(AE)`` the converted card derives from the area, for a
    non-square emitter -- ``PE`` is a *secondary* parameter, so this refines
    the card's stated geometry, not the default verdict. It requires the
    area, since a perimeter alone leaves ``AE`` -- the parameter that
    matters -- unstated. Both keys are refused on any other ``kind``:
    nothing else has an emitter, and a silently ignored key in a sign-off
    tool's request is the trap the object form exists to avoid.
    """
    from .netlist_normalize import NormalizeError

    if not any(key in value for key in _EMITTER_KEYS):
        return lookup
    if lookup.kind != "bipolar":
        raise NormalizeError(
            f"device_map entry '{name}': '{AREA_KEY}'/'{PERIMETER_KEY}' are only "
            f"supported for kind 'bipolar' -- '{lookup.kind}' has no emitter "
            "geometry to state"
        )
    if PERIMETER_KEY in value and AREA_KEY not in value:
        raise NormalizeError(
            f"device_map entry '{name}': '{PERIMETER_KEY}' requires '{AREA_KEY}' "
            "-- AE is the compared parameter, so state the emitter area as well "
            "(the perimeter only refines its shape)"
        )
    return replace(
        lookup,
        emitter_area_um2=parse_device_map_number(
            name,
            value,
            AREA_KEY,
            meaning="the nominal emitter area in square micrometres",
        ),
        emitter_perimeter_um=parse_device_map_number(
            name, value, PERIMETER_KEY, meaning="the emitter perimeter in micrometres"
        ),
    )
