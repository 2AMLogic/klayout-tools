"""``request.power`` validation for ``klt place-and-route`` (issue #1091):
power/ground net names, PDN preset resolution, strap and via-stack connect
geometry, and the ``tapcell`` distance override.

Split out of ``place_and_route_request.py`` to keep that module under its
file-size ceiling; ``_validate_power``, ``_validate_tapcell`` and
``_effective_tapcell_distance`` are re-exported from it (and from
:mod:`klayout_tools.place_and_route`) so existing imports resolve unchanged.
The preset table itself lives in
:mod:`klayout_tools.place_and_route_pdn_presets`.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number, is_int, is_number
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_cell_libraries import _NO_TAPCELL_LIBRARIES
from .place_and_route_pdn_presets import _PDN_PRESETS
from .place_and_route_power_supplies import validate_global_connections
from .place_and_route_power_supplies import (
    validate_require_connected_supplies as _validate_supply_gate,
)


def _required_positive_number(value: Any, where: str) -> int | float:
    """``value`` when it is a positive number, else a :class:`PlaceAndRouteError`
    naming ``where`` as "required and must be a positive number"."""
    if not is_number(value) or value <= 0:
        raise PlaceAndRouteError(f"{where} is required and must be a positive number")
    return value


def _resolve_pdn_preset(
    power: dict[str, Any], cell_library: str | None
) -> tuple[str | None, Any, Any]:
    """Resolve ``request.power.preset`` (issue #2123) into the raw
    ``straps``/``connects`` values :func:`_validate_power` then validates
    exactly as if the caller had written them out by hand.

    Returns ``(preset_name, straps, connects)``. With no ``preset`` key the
    caller's own ``straps``/``connects`` are passed straight through and
    ``preset_name`` is ``None`` -- byte-for-byte the behaviour from before
    this field existed.

    **``preset`` and explicit ``straps`` are mutually exclusive**, not
    merged per-field. An explicit ``connects`` (issue #4348) is the one
    allowed override: it replaces the preset's connect entries wholesale
    (``[]`` = no tuning) and the response flags it as
    ``power.connects_overridden``. The rationale below applies to ``straps``.
    That decision is deliberate and is
    this issue's own open question resolved: a per-field override would
    reintroduce exactly the failure mode presets exist to remove -- a
    request that looks like it cites a platform config but silently carries
    one hand-edited field, "half-working silently" (issue #2086). Mutual
    exclusion makes the two modes distinguishable at a glance and makes any
    deviation from the cited config an explicit, whole-recipe choice. A
    caller wanting a tweaked variant copies the preset's straps out of the
    documented table (``docs/cli/place-and-route.md``, "Power delivery")
    and supplies them explicitly -- the response's own
    ``power.preset: null`` then records that this run is *not* the
    platform recipe.

    The preset's own ``cell_library`` must match ``request.pdk.cell_library``
    (when known): a ``gf180mcu_*`` recipe's ``Metal4``/``Metal5`` straps on a
    sky130 stack would otherwise reach ``pdngen`` as an obscure engine error
    or, worse, draw nothing at all and grade ``"partial"`` under issue
    #2086's audit. ``also_cell_libraries`` (issues #6029, #4559) adds same-stack names.
    """
    preset_name = power.get("preset")
    if preset_name is None:
        return None, power.get("straps"), power.get("connects")
    if not (isinstance(preset_name, str) and preset_name):
        raise PlaceAndRouteError(
            "request.power.preset must be a non-empty string when given"
        )
    if preset_name not in _PDN_PRESETS:
        raise PlaceAndRouteError(
            f"unknown request.power.preset '{preset_name}' "
            f"(supported: {', '.join(sorted(_PDN_PRESETS))})"
        )
    if "straps" in power:
        raise PlaceAndRouteError(
            f"request.power.preset '{preset_name}' and explicit "
            "request.power.straps are mutually exclusive "
            "-- supply one or the other, not both"
        )
    preset = _PDN_PRESETS[preset_name]
    accepted = (preset["cell_library"], *preset.get("also_cell_libraries", ()))
    if cell_library not in (None, *accepted):
        raise PlaceAndRouteError(
            f"request.power.preset '{preset_name}' is a '{preset['cell_library']}'"
            f" recipe ({preset['source']}), but request.pdk.cell_library is "
            f"'{cell_library}' -- a preset may only be used with the transcribed "
            f"standard-cell library (accepted: {', '.join(accepted)})"
        )
    if "connects" in power:
        # Issue #4348: an explicit `connects` list replaces the preset's
        # connect entries wholesale (no per-entry merge); `[]` = no tuning.
        return (
            preset_name,
            [dict(strap) for strap in preset["straps"]],
            power["connects"],
        )
    return (
        preset_name,
        [dict(strap) for strap in preset["straps"]],
        [
            {
                **connect,
                "layers": list(connect["layers"]),
                "ongrid": (list(connect["ongrid"]) if connect.get("ongrid") else None),
                "split_cuts": (
                    dict(connect["split_cuts"]) if connect.get("split_cuts") else None
                ),
            }
            for connect in preset["connects"]
        ],
    )


def _validate_power_net_names(power: dict[str, Any]) -> tuple[str, str]:
    """The validated ``request.power.power_net``/``.ground_net`` pair, in that
    order: each a non-empty string when given (``"VDD"``/``"VSS"`` by default),
    and the two must differ."""
    power_net = power.get("power_net", "VDD")
    if not isinstance(power_net, str) or not power_net:
        raise PlaceAndRouteError(
            "request.power.power_net must be a non-empty string when given"
        )
    ground_net = power.get("ground_net", "VSS")
    if not isinstance(ground_net, str) or not ground_net:
        raise PlaceAndRouteError(
            "request.power.ground_net must be a non-empty string when given"
        )
    if power_net == ground_net:
        raise PlaceAndRouteError(
            "request.power.power_net and request.power.ground_net must differ"
        )
    return power_net, ground_net


def _validate_power_strap(strap: Any, i: int) -> dict[str, Any]:
    """Validate ``request.power.straps[i]`` and return its normalized dict
    (every numeric field a ``float``, ``spacing_um`` ``None`` when omitted)."""
    if not isinstance(strap, dict):
        raise PlaceAndRouteError(f"request.power.straps[{i}] must be an object")

    layer = strap.get("layer")
    if not isinstance(layer, str) or not layer:
        raise PlaceAndRouteError(
            f"request.power.straps[{i}].layer is required and must be a "
            "non-empty string"
        )

    width_um = _required_positive_number(
        strap.get("width_um"), f"request.power.straps[{i}].width_um"
    )
    pitch_um = _required_positive_number(
        strap.get("pitch_um"), f"request.power.straps[{i}].pitch_um"
    )

    offset_um = strap.get("offset_um", 0.0)
    if not is_number(offset_um):
        raise PlaceAndRouteError(
            f"request.power.straps[{i}].offset_um must be a number when given"
        )

    # `spacing_um` (issue #1133) -> `add_pdn_stripe -spacing` -- the
    # paired power/ground stripe spacing on this strap's own layer, used
    # when a grid draws power and ground as an adjacent pair on a single
    # layer rather than on a single pitch (e.g. gf180's own
    # `pdn_grid_strategy_9t_6M.cfg`: `add_pdn_stripe -layer {Metal4}
    # -width {4.480} -spacing {0.56} -pitch {44.8} -offset {22.4}`).
    # Optional, `None` by default -- omitted entirely from the emitted
    # `add_pdn_stripe` call rather than defaulted, preserving this
    # module's prior Tcl byte-for-byte when not given. Deliberately not
    # required to have >= 2 straps: it describes this stripe's own
    # power/ground pairing, independent of any other strap.
    spacing_um = strap.get("spacing_um")
    if spacing_um is not None and (not is_number(spacing_um) or spacing_um <= 0):
        raise PlaceAndRouteError(
            f"request.power.straps[{i}].spacing_um must be a positive number when given"
        )

    followpins = strap.get("followpins", False)
    if not isinstance(followpins, bool):
        raise PlaceAndRouteError(
            f"request.power.straps[{i}].followpins must be a boolean when given"
        )

    # `extend_to_boundary` (issue #9946) -> `add_pdn_stripe
    # -extend_to_boundary`: draw this strap to the *die* bounds rather than
    # the core, for a block whose supplies must abut its neighbours' copies.
    # Opt-in and per strap, `False` by default, so the emitted call gains no
    # token unless the caller asked and preset geometry is unchanged.
    extend_to_boundary = strap.get("extend_to_boundary", False)
    if not isinstance(extend_to_boundary, bool):
        raise PlaceAndRouteError(
            f"request.power.straps[{i}].extend_to_boundary must be a boolean when given"
        )

    return {
        "layer": layer,
        "width_um": float(width_um),
        "pitch_um": float(pitch_um),
        "offset_um": float(offset_um),
        "spacing_um": float(spacing_um) if spacing_um is not None else None,
        "followpins": followpins,
        "extend_to_boundary": extend_to_boundary,
    }


def _connect_layer_pair(connect: dict[str, Any], i: int) -> tuple[str, str]:
    """``request.power.connects[i].layers`` as a ``(lower, upper)`` pair."""
    layers = connect.get("layers")
    if (
        not isinstance(layers, list)
        or len(layers) != 2
        or not all(isinstance(entry, str) and entry for entry in layers)
    ):
        raise PlaceAndRouteError(
            f"request.power.connects[{i}].layers is required and must "
            "be a 2-element list of non-empty strings"
        )
    return layers[0], layers[1]


def _connect_max_columns(connect: dict[str, Any], i: int) -> int | None:
    """``request.power.connects[i].max_columns``: optional, a positive integer
    when given; returned as written (not coerced)."""
    max_columns = connect.get("max_columns")
    if max_columns is not None and (not is_int(max_columns) or max_columns <= 0):
        raise PlaceAndRouteError(
            f"request.power.connects[{i}].max_columns must be a "
            "positive integer when given"
        )
    return max_columns


def _connect_ongrid(connect: dict[str, Any], i: int) -> list[str] | None:
    """``request.power.connects[i].ongrid``: optional, a non-empty list of
    non-empty strings when given."""
    ongrid = connect.get("ongrid")
    if ongrid is not None and (
        not isinstance(ongrid, list)
        or not ongrid
        or not all(isinstance(entry, str) and entry for entry in ongrid)
    ):
        raise PlaceAndRouteError(
            f"request.power.connects[{i}].ongrid must be a non-empty "
            "list of non-empty strings when given"
        )
    return ongrid


def _validate_split_cuts(split_cuts: Any, i: int) -> dict[str, Any] | None:
    """``request.power.connects[i].split_cuts``: optional; when given, an
    object with a non-empty string ``layer`` and a positive ``width_um``,
    normalized to exactly ``{"layer", "width_um"}`` (any other key dropped)."""
    if split_cuts is None:
        return None
    if not isinstance(split_cuts, dict):
        raise PlaceAndRouteError(
            f"request.power.connects[{i}].split_cuts must be an object when given"
        )
    sc_layer = split_cuts.get("layer")
    if not isinstance(sc_layer, str) or not sc_layer:
        raise PlaceAndRouteError(
            f"request.power.connects[{i}].split_cuts.layer is "
            "required and must be a non-empty string"
        )
    sc_width_um = _required_positive_number(
        split_cuts.get("width_um"), f"request.power.connects[{i}].split_cuts.width_um"
    )
    return {"layer": sc_layer, "width_um": float(sc_width_um)}


def _validate_power_connect(
    connect: Any,
    i: int,
    strap_pairs: set[tuple[str, str]],
    seen_pairs: set[tuple[str, str]],
) -> dict[str, Any]:
    """Validate ``request.power.connects[i]`` against the consecutive pairs of
    the already-validated straps (recording its pair in ``seen_pairs`` so a
    later duplicate is rejected) and return its normalized dict."""
    if not isinstance(connect, dict):
        raise PlaceAndRouteError(f"request.power.connects[{i}] must be an object")

    pair = _connect_layer_pair(connect, i)
    if pair not in strap_pairs:
        raise PlaceAndRouteError(
            f"request.power.connects[{i}].layers {list(pair)} does not "
            "match any consecutive pair in request.power.straps"
        )
    if pair in seen_pairs:
        raise PlaceAndRouteError(
            f"request.power.connects[{i}].layers {list(pair)} "
            "duplicates an earlier request.power.connects entry"
        )
    seen_pairs.add(pair)

    max_columns = _connect_max_columns(connect, i)
    ongrid = _connect_ongrid(connect, i)
    split_cuts = _validate_split_cuts(connect.get("split_cuts"), i)

    return {
        "layers": [pair[0], pair[1]],
        "max_columns": max_columns,
        "ongrid": list(ongrid) if ongrid is not None else None,
        "split_cuts": split_cuts,
    }


def _validate_power_connects(
    connects: Any, validated_straps: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Validate the optional ``request.power.connects`` list against the
    validated straps; ``[]`` when omitted."""
    if connects is None:
        return []
    if not isinstance(connects, list):
        raise PlaceAndRouteError("request.power.connects must be a list when given")

    strap_pairs = {
        (lower["layer"], upper["layer"])
        for lower, upper in zip(validated_straps, validated_straps[1:], strict=False)
    }
    seen_pairs: set[tuple[str, str]] = set()
    return [
        _validate_power_connect(connect, i, strap_pairs, seen_pairs)
        for i, connect in enumerate(connects)
    ]


def _validate_power(
    power: Any,
    cell_library: str | None = None,
    library: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Validate the optional ``request.power`` block (issue #1091) -- power
    delivery net names and PDN strap geometry, driving ``tapcell``/
    ``add_global_connection``/``global_connect``/``pdngen``/
    ``filler_placement``. See "Power delivery" in ``docs/cli/place-and-route.md``.
    ``None`` (the default, field omitted) preserves this module's
    original v1 behavior byte-for-byte: no power-delivery Tcl is ever
    emitted, unchanged from before this field existed.

    ``cell_library`` (issue #2123) is ``request.pdk.cell_library``, used
    only to reject a ``preset`` transcribed for a different standard-cell
    library -- see :func:`_resolve_pdn_preset`. ``None`` (the default)
    skips that cross-check, for callers validating a power block in
    isolation.

    ``global_connections[]`` and ``require_connected_supplies`` (issue
    #10923) are validated by
    :mod:`klayout_tools.place_and_route_power_supplies`: additive
    ``add_global_connection`` rules for pins no library table matches, or
    that belong to a secondary supply net (issue #12386), and the opt-in that
    fails the floorplan stage while any supply pin has no net.
    """
    if power is None:
        return None
    if not isinstance(power, dict):
        raise PlaceAndRouteError("request.power must be a JSON object")

    power_net, ground_net = _validate_power_net_names(power)

    preset_name, straps, connects = _resolve_pdn_preset(power, cell_library)
    if not isinstance(straps, list) or not straps:
        raise PlaceAndRouteError(
            "request.power.straps is required and must be a non-empty list"
        )
    validated_straps = [
        _validate_power_strap(strap, i) for i, strap in enumerate(straps)
    ]

    # `connects[]` (issue #1133) -> per-pair `add_pdn_connect` via-stack
    # tuning (`-max_columns`/`-ongrid`/`-split_cuts`) -- the platform's own
    # answer to a DRC question (cut splitting, on-grid landing, column
    # count) for the via stack between two strap layers. Optional; omitted
    # (the default, `[]`) preserves this module's prior bare
    # `add_pdn_connect -grid {grid} -layers {lower upper}` call for every
    # consecutive strap pair, byte-for-byte. Each entry's `layers` must name
    # one of `straps[]`'s own consecutive pairs, in that pair's own order --
    # this rejects a typo'd/nonexistent layer pair at validation time rather
    # than silently emitting a call this module never intended.
    validated_connects = _validate_power_connects(connects, validated_straps)

    # `tapcell.distance_um` (issue #3051) -> `tapcell -distance` -- overrides
    # the per-library pitch in `_TAPCELL_CELLS`. Optional; omitted (the
    # default, `None`) falls back to the table value, so the emitted Tcl is
    # byte-for-byte unchanged. It is a placement input, not evidence of any
    # diffusion-to-tap distance. A `_NO_TAPCELL_LIBRARIES` library emits no
    # `tapcell` line, so an override there is rejected rather than silently
    # ignored.
    tapcell_distance_um = _validate_tapcell(power.get("tapcell"), cell_library, library)

    return {
        "preset": preset_name,
        "connects_overridden": preset_name is not None and "connects" in power,
        "power_net": power_net,
        "ground_net": ground_net,
        "tapcell_distance_um": tapcell_distance_um,
        "straps": validated_straps,
        "connects": validated_connects,
        "global_connections": validate_global_connections(
            power.get("global_connections"), power_net, ground_net
        ),
        "require_connected_supplies": _validate_supply_gate(
            power.get("require_connected_supplies", False)
        ),
    }


def _validate_tapcell(
    tapcell: Any, cell_library: str | None, library: dict[str, Any] | None = None
) -> int | float | None:
    """Validate ``request.power.tapcell`` (issue #3051); return its
    ``distance_um`` override, or ``None`` when ``tapcell`` is omitted."""
    if tapcell is None:
        return None
    if not isinstance(tapcell, dict):
        raise PlaceAndRouteError(
            "request.power.tapcell must be a JSON object when given "
            "(request.power.tapcell.distance_um is its only field)"
        )
    unknown = sorted(set(tapcell) - {"distance_um"})
    if unknown:
        raise PlaceAndRouteError(
            f"request.power.tapcell has unknown key(s) {unknown}; "
            "only distance_um is supported"
        )
    distance_um = tapcell.get("distance_um")
    if not is_finite_number(distance_um) or distance_um <= 0:
        raise PlaceAndRouteError(
            "request.power.tapcell.distance_um is required and must be a "
            "positive number"
        )
    if (
        library["tapcell"][0] is None
        if library is not None and "tapcell" in library
        else cell_library in _NO_TAPCELL_LIBRARIES
    ):
        raise PlaceAndRouteError(
            f"request.power.tapcell.distance_um cannot be honored: "
            f"standard-cell library '{cell_library}' has no tap/endcap "
            "cells, so no tapcell call is emitted"
        )
    return distance_um


def _effective_tapcell_distance(
    power: dict[str, Any], table_distance_um: int | float | None
) -> int | float | None:
    """The ``tapcell -distance`` pitch: the validated override, else the
    per-library table value."""
    override = power.get("tapcell_distance_um")
    return table_distance_um if override is None else override
