"""Landing warnings for ``klt gen-compose`` label-derived ports (#9528).

:func:`_search_landing` (``gen_compose_port_search.py``) reports each landing's
``distance_from_label_um``; :func:`_far_landing_warning` turns a landing
farther from its label than one ladder footprint into a ``warnings[]`` entry,
and :func:`_landing_warnings` returns that entry after the candidate-cap one
(both can fire). Split out of ``gen_compose_port_search.py`` and
``gen_compose_port_access.py`` to keep them under the per-file size ratchet
(as #5608 did for the latter): the cap-hit warning moved here unchanged so
that a landing warning no longer grows ``derive_label_ports``. It reads only
the landing dict, so it imports nothing from its siblings.
"""

from __future__ import annotations

from typing import Any

#: A landing this much beyond one ladder footprint still counts as at it: the
#: distance is a ``hypot`` of two DBU multiples, exact to far better than this.
_FOOTPRINT_TOL_UM = 1e-9


def _far_landing_warning(
    block_id: str, name: str, landing: dict[str, Any]
) -> str | None:
    """The ``warnings[]`` entry for a landing more than one ladder footprint
    (the largest ``pad_sides_um`` entry) from its label: ``None`` at or within
    it, and with no ladder (#9528).

    The port net is extracted over the deck's ``metals``/``vias`` only, with
    no devices, so it can include a conductor ``klt extract`` keeps separate
    and the nearest legal point can stand on that other conductor, reported
    as a success. This only makes it visible; which point is chosen is
    :func:`_search_landing`'s alone. With no ladder (``up_to`` the label's own
    metal) every candidate is legal and the landing is the label's nearest
    grid point: there is no footprint to be off.
    """
    distance_um = landing["distance_from_label_um"]
    footprint_um = max(landing["pad_sides_um"].values(), default=0.0)
    if footprint_um <= 0.0 or distance_um <= footprint_um + _FOOTPRINT_TOL_UM:
        return None
    return (
        f"block '{block_id}' port '{name}': landing is {distance_um:.3g} um from "
        f"its label (more than one ladder footprint, {footprint_um:.3g} um) -- a "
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
