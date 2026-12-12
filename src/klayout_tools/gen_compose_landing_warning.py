"""Landing warnings for ``klt gen-compose`` label-derived ports (#9528).

:func:`_search_landing` (``gen_compose_port_search.py``) reports each landing's
``distance_from_label_um``; :func:`_far_landing_warning` turns a landing
farther from its label than one ladder footprint (one search grid step for
a landing without a ladder) into a ``warnings[]`` entry,
and :func:`_landing_warnings` returns that entry after the candidate-cap one
(both can fire). Split out of ``gen_compose_port_search.py`` and
``gen_compose_port_access.py`` to keep them under the per-file size ratchet
(as #5608 did for the latter): the cap-hit warning moved here unchanged so
that a landing warning no longer grows ``derive_label_ports``. It reads only
the landing dict, so it imports nothing from its siblings.
"""

from __future__ import annotations

from typing import Any

#: Allow for rounding in the distance computed from DBU coordinates.
_DISTANCE_TOL_UM = 1e-9


def _far_landing_warning(
    block_id: str, name: str, landing: dict[str, Any]
) -> str | None:
    """Warn beyond the largest pad side, or one search grid step with no pads.

    The port net is extracted over the deck's ``metals``/``vias`` only, with
    no devices, so it can include a conductor ``klt extract`` keeps separate
    and the nearest legal point can stand on that other conductor, reported
    as a success. This only makes it visible; which point is chosen is
    :func:`_search_landing`'s alone.
    """
    distance_um = landing["distance_from_label_um"]
    threshold_um = max(landing["pad_sides_um"].values(), default=0.0)
    measure = "ladder footprint"
    if threshold_um == 0.0:
        threshold_um = landing["grid_step_um"]
        measure = "search grid step"
    if distance_um <= threshold_um + _DISTANCE_TOL_UM:
        return None
    return (
        f"block '{block_id}' port '{name}': landing is {distance_um:.3g} um from "
        f"its label (more than one {measure}, {threshold_um:.3g} um) -- a "
        "derived landing is expected on the label's own pad, but the "
        "metals/vias-only net has no devices, so where a device (a capacitor, "
        "say) joins it the conductor it landed on may be a different net in "
        "`klt extract`; prove the landing's net with `klt extract --probe`"
    )


def _landing_warnings(block_id: str, name: str, landing: dict[str, Any]) -> list[str]:
    """Every ``warnings[]`` entry one landing earns: the candidate-cap one
    (the search stopped early, so a legal point farther out may exist), then
    the far-landing one. Worded separately, so both can fire (#9528)."""
    warnings: list[str] = []
    if landing["truncated"]:
        warnings.append(
            f"block '{block_id}' port '{name}': landing search hit its "
            "candidate cap; a legal point farther from the label may exist"
        )
    far = _far_landing_warning(block_id, name, landing)
    if far is not None:
        warnings.append(far)
    return warnings
