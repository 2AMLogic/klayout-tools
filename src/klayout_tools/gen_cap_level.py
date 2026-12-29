"""``cap_array``'s ``level`` selector (issue #11775): which of a PDK's two MiM
levels a ``stack: 1`` array draws.

``level: 1`` (default) is the family's base MiM, unchanged. ``level: 2``
(sky130) draws the upper one alone: ``capm2`` over met4, ``via4``, met5
(``sky130_fd_pr__model__cap_mim_m4``). The independent and parallel layouts are
shared between the two; this module only swaps the layer roles and geometry
floors they are drawn with, and rejects what the upper level cannot draw.
It also holds the other request rules about which levels are drawn
(``stack``) and the level-dependent report notes.
"""

from __future__ import annotations

from typing import Any

from .gen_base import GenError
from .gen_layer_tables import _PDK_CAP_STACK_GEOMETRY_UM, PDK_ROLE_LAYERS

#: Families whose upper level is verified on its own, with the limits (um) that
#: come on top of :data:`_PDK_CAP_STACK_GEOMETRY_UM`'s via4/met5 floors.
_UPPER_LEVEL_LIMITS_UM: dict[str, dict[str, float]] = {
    "sky130": {
        # cap2m.4: 0.2um enclosure of the fixed 0.8um via4.
        "plate_min_w_um": 1.2,
        # via4.1_a (0.8um cut) + via4.2 (0.8um space).
        "top_via_min_pitch_um": 1.6,
        # cap2m.2b_a: between the met4 bottom plates of separate capacitors.
        "bottom_plate_space_um": 1.2,
        # met5.space.1: clearance the landing metal needs from foreign met5.
        "top_metal_space_um": 1.6,
    },
}


def _check_cap_stack_supported(family: str, params: dict[str, Any]) -> None:
    """Reject ``stack=2`` on a family it is not verified on, or without
    ``connect="parallel"`` (issue #3332). A no-op for ``stack=1``."""
    if params.get("stack", 1) != 2:
        return
    if family not in _PDK_CAP_STACK_GEOMETRY_UM:
        raise GenError(
            "generator 'cap_array': params.stack=2 is only supported on "
            f"{', '.join(sorted(_PDK_CAP_STACK_GEOMETRY_UM))}, not on PDK "
            f"family '{family}'"
        )
    if params.get("connect", "independent") != "parallel":
        raise GenError(
            "generator 'cap_array': params.stack=2 requires connect='parallel'"
        )


def cap_array_resolve_request(
    raw_params: dict[str, Any], resolved: dict[str, Any]
) -> None:
    """The ``cap_array`` rules that need the raw request, not just the
    defaulted one.

    ``num`` (4) defaults to a row. A request that lists ``sites`` and says
    nothing about ``num`` means one unit per site; an explicit conflicting
    value is left for ``validate_cap_sites`` to reject.

    A ``level`` given together with ``stack=2``, which draws both levels, is
    rejected -- an explicit ``level: 1`` included, rather than ignored."""
    sites = resolved.get("sites") or []
    if sites and "num" not in raw_params:
        resolved["num"] = len(sites)
    if "level" in raw_params and resolved.get("stack") == 2:
        raise GenError(
            "generator 'cap_array': params.level selects one MiM level and "
            "cannot be combined with stack=2, which draws both"
        )


def check_cap_level_supported(family: str, params: dict[str, Any]) -> None:
    """Reject ``level=2`` on an unverified family, or with a plate or via pitch
    the upper level cannot legally draw. A no-op for ``level=1``."""
    if params.get("level", 1) != 2:
        return
    limits = _UPPER_LEVEL_LIMITS_UM.get(family)
    if limits is None:
        raise GenError(
            "generator 'cap_array': params.level=2 is only supported on "
            f"{', '.join(sorted(_UPPER_LEVEL_LIMITS_UM))}, not on PDK family "
            f"'{family}'"
        )
    min_w = limits["plate_min_w_um"]
    for name in ("plate_w_um", "plate_h_um"):
        if params[name] < min_w:
            raise GenError(
                f"generator 'cap_array': params.{name} must be >= {min_w} for "
                "level=2, to enclose one via4 (cap2m.4)"
            )
    min_pitch = limits["top_via_min_pitch_um"]
    if 0 < params.get("top_via_pitch_um", 0.0) < min_pitch:
        raise GenError(
            f"generator 'cap_array': params.top_via_pitch_um must be >= {min_pitch} "
            "for level=2 (via4 size plus spacing), or 0 for the default"
        )


def cap_level_layers(
    family: str,
    params: dict[str, Any],
    base: dict[str, tuple[int, int] | None],
) -> dict[str, tuple[int, int] | None]:
    """The plate/via layer roles to draw: ``base`` for ``level=1``, else the
    second level's -- whose bottom plate is the base level's landing metal."""
    if params.get("level", 1) != 2:
        return base
    roles = PDK_ROLE_LAYERS[family]
    return {
        "cap_top_plate": roles["cap2_top_plate"],
        "cap_bottom_plate": roles["cap_top_via_metal"],
        "cap_top_via": roles["cap2_top_via"],
        "cap_top_via_metal": roles["cap2_top_via_metal"],
    }


def cap_level_floors(
    family: str, params: dict[str, Any], base: dict[str, float]
) -> dict[str, float]:
    """The geometry floors to draw with: ``base`` for ``level=1``. ``level=2``
    takes the via4/met5 sizes, and keeps the separate bottom plates of
    independent units apart (a parallel bank shares one plate)."""
    if params.get("level", 1) != 2:
        return base
    stack = _PDK_CAP_STACK_GEOMETRY_UM[family]
    floors = dict(
        base,
        cap_top_via_min_w_um=stack["cap2_via_side_um"],
        cap_top_via_metal_min_w_um=stack["cap2_metal_min_w_um"],
    )
    if params.get("connect", "independent") == "independent":
        floors["cap_min_spacing_um"] = _UPPER_LEVEL_LIMITS_UM[family][
            "bottom_plate_space_um"
        ]
    return floors


def cap_level_top_metal_space_um(family: str, params: dict[str, Any]) -> float:
    """Extra foreign-geometry clearance the upper level's landing metal needs
    (``0.0`` for ``level=1``)."""
    if params.get("level", 1) != 2:
        return 0.0
    return _UPPER_LEVEL_LIMITS_UM[family]["top_metal_space_um"]


def widened_spacing_reason(
    params: dict[str, Any], separate_bank: bool, *, contact_limited: bool
) -> str:
    """Why ``spacing_um`` was widened, for the ``drc_hints.notes`` entry."""
    if separate_bank:
        return "to fit the Metal5 trunks and clearance on grid"
    if contact_limited:
        return (
            "to keep neighbouring units' top-contact metal at the PDK's "
            "minimum TopMetal1 space (TM1.b)"
        )
    if params.get("level", 1) == 2:
        return (
            "-- the met4 bottom plates of separate upper-level MiM capacitors "
            "must be this far apart (cap2m.2b_a)"
        )
    return (
        "-- this PDK family's own minimum MiM capacitor spacing rule "
        "(gf180mcu's mim.space.1, between the oversized virtual bottom plates "
        "of adjacent units) binds above the requested value"
    )


def shared_plate_vacancy_notes(
    params: dict[str, Any], cells: list[dict[str, Any]]
) -> list[str]:
    """Note the ``sites`` grid positions of a shared-plate bank that hold no
    unit: unlike the separate-plate bank's, they are not free to route in."""
    if not params.get("sites"):
        return []
    cols = max(c["col"] for c in cells) + 1
    rows = max(c["row"] for c in cells) + 1
    vacant = cols * rows - len(cells)
    if not vacant:
        return []
    return [
        f"{vacant} site(s) left vacant by params.sites hold no unit but are "
        "still covered by the shared bottom plate"
    ]
