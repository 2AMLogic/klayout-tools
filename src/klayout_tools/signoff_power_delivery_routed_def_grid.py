"""What T1 item 11 reads of the grid measured from a committed routed DEF
(issue #11569): the shape of the ``power`` and ``from_def.gds`` facts, which
supplies have a grid of their own, and whether the ERC stackup covers the
layers the straps are drawn on. The refusals themselves are ordered by
:mod:`~klayout_tools.signoff_power_delivery_routed_def`.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_int
from ._layer_spec import parse_layer_datatype_strict
from .signoff_power_delivery_supply_pairing import _closed_over_tie_groups


def is_name_list(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(name, str) and name.strip() for name in value
    )


def _valid_net(net: Any) -> bool:
    return (
        isinstance(net, dict)
        and isinstance(net.get("name"), str)
        and bool(net["name"].strip())
        and all(
            is_int(net.get(field)) and net[field] >= 0
            for field in ("stripe_segments", "vias")
        )
    )


def _valid_straps(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(strap, dict)
        and isinstance(strap.get("layer"), str)
        and strap["layer"].strip()
        for strap in value
    )


def _layer_pair(value: Any) -> tuple[int, int] | None:
    try:
        return parse_layer_datatype_strict(value)
    except (TypeError, ValueError):
        return None


def _grid_error(gds: dict[str, Any]) -> str | None:
    if not is_name_list(gds.get("verified_grid_nets")):
        return "from_def.gds.verified_grid_nets"
    shared = gds.get("shared_grid_nets")
    if not isinstance(shared, list) or not all(
        is_name_list(pair) and len(pair) == 2 for pair in shared
    ):
        return "from_def.gds.shared_grid_nets"
    drawn = gds.get("strap_gds_layers")
    if (
        not isinstance(drawn, list)
        or not _valid_straps(drawn)
        or not all(_layer_pair(entry.get("gds_layer")) for entry in drawn)
    ):
        return "from_def.gds.strap_gds_layers"
    return None


def measurement_error(power: dict[str, Any], gds: dict[str, Any]) -> str | None:
    """Validate the fields item 11 consumes before it reads any counts."""
    placed = power.get("placed")
    if not isinstance(placed, dict):
        return "power.placed"
    nets = placed.get("special_nets")
    if not isinstance(nets, list) or not all(_valid_net(net) for net in nets):
        return "power.placed.special_nets"
    error = _grid_error(gds)
    if error:
        return error
    if not isinstance(power.get("pdn"), bool):
        return "power.pdn"
    return _pdn_error(power, placed, gds) or _tap_error(power, placed)


def _pdn_error(
    power: dict[str, Any], placed: dict[str, Any], gds: dict[str, Any]
) -> str | None:
    if not power["pdn"]:
        return None
    if power.get("evidence") != "def" or placed.get("evidence") != "def":
        return "power.placed.evidence"
    if not _valid_straps(power.get("straps")):
        return "power.straps"
    drawn = {entry["layer"] for entry in gds["strap_gds_layers"]}
    if any(strap["layer"] not in drawn for strap in power["straps"]):
        return "from_def.gds.strap_gds_layers"
    return None


def _tap_error(power: dict[str, Any], placed: dict[str, Any]) -> str | None:
    if power.get("tapcell_master") is not None and not (
        isinstance(power["tapcell_master"], str)
        and power["tapcell_master"].strip()
        and is_int(placed.get("tapcells"))
        and placed["tapcells"] > 0
    ):
        return "power.placed.tapcells"
    return None


def supply_grid_refusal(
    power: dict[str, Any], gds: dict[str, Any], supply_spec: dict[str, Any]
) -> dict[str, Any] | None:
    """The ``no_pdn`` detail when an ERC-declared supply has no grid of its
    own, else ``None``. A supply needs a special net -- under its own name or
    one it declares ``same_net_as`` -- with a stripe and a via, verified on the
    committed stream. Two nets that are not declared aliases and share a
    conductor credit neither."""
    ties = supply_spec["same_net_as"]
    gridded = {
        net["name"]
        for net in power["placed"]["special_nets"]
        if net["stripe_segments"] > 0 and net["vias"] > 0
    }.intersection(gds["verified_grid_nets"])
    shared = [
        [first, second]
        for first, second in gds["shared_grid_nets"]
        if second not in _closed_over_tie_groups({first}, ties)
    ]
    gridded.difference_update(*shared)
    uncovered = [
        name
        for name in supply_spec["supply_nets"]
        if not _closed_over_tie_groups({name}, ties) & gridded
    ]
    if not uncovered:
        return None
    detail = {
        "supplies_without_grid": uncovered,
        "gridded_special_nets": sorted(gridded),
    }
    if shared:
        detail["nets_sharing_a_conductor"] = shared
    return detail


def outside_stackup(
    strap_layers: list[str], drawn: list[dict[str, str]], stackup: set[str]
) -> dict[str, Any] | None:
    """The ``supply_spec_incomplete`` detail when the ERC stackup does not
    cover a strap layer -- by name, or (``drawn``, a routed-DEF part) by the
    GDS layer/datatype the strap is on -- else ``None``."""
    if not strap_layers or any(layer not in stackup for layer in strap_layers):
        return {}
    mapped = {_layer_pair(value) for value in stackup}
    missing = [
        entry for entry in drawn if _layer_pair(entry["gds_layer"]) not in mapped
    ]
    return {"strap_layers_outside_stackup": missing} if missing else None
