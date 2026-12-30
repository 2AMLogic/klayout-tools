"""Build an editable ERC supply spec from one routed standard-cell response."""

from __future__ import annotations

import os
import re
from typing import Any

from .erc_spec import ErcError
from .place_and_route_supply_profiles import (
    SUPPLY_LIBRARIES,
    Layer,
    SupplyProfile,
    supply_profile,
)


def _object(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ErcError(f"{field} must be a JSON object")
    return value


def _check_profile(report: dict[str, Any]) -> SupplyProfile:
    status = report.get("status")
    if report.get("stage_reached") != "route" or status not in ("ok", "ok_partial"):
        raise ErcError(
            "--pnr-response requires a successful run with stage_reached 'route'"
        )
    if report.get("macros", []) != []:
        raise ErcError("--pnr-response supports one standard-cell block without macros")
    provenance = _object(report.get("provenance"), "provenance")
    variant = _object(provenance.get("pdk"), "provenance.pdk").get("name")
    deck = _object(provenance.get("deck"), "provenance.deck").get("name")
    library, _, corner = deck.partition("__") if isinstance(deck, str) else ("", "", "")
    profile = supply_profile(library)
    if profile is None or not corner:
        raise ErcError(
            f"unsupported provenance.deck.name {deck!r}; expected "
            "<cell_library>__<corner> for a library with a verified tap "
            f"convention ({', '.join(SUPPLY_LIBRARIES)})"
        )
    if not isinstance(variant, str) or not re.fullmatch(profile.variants, variant):
        raise ErcError(
            f"unsupported provenance.pdk.name {variant!r}; expected "
            f"{profile.expected_variants} for {library}"
        )
    layer_map = _object(report.get("layer_map"), "layer_map")
    expected_map = {"exact": f"{variant}.map", "family": profile.family_map}
    resolution = layer_map.get("resolution")
    path = layer_map.get("path")
    if (
        not isinstance(resolution, str)
        or not isinstance(path, str)
        or expected_map.get(resolution) != os.path.basename(path)
    ):
        maps = f"{variant}.map or {profile.family_map}"
        raise ErcError(f"layer_map must identify the resolved {maps}")
    return profile


def _supplies(power: dict[str, Any], rails: tuple[str, str]) -> list[dict[str, str]]:
    aliases = {}
    for label, field in zip(rails, ("power_net", "ground_net"), strict=True):
        name = power.get(field)
        if (
            not isinstance(name, str)
            or not name.strip()
            or name.strip() != name
            or "," in name
        ):
            raise ErcError(f"power.{field} must be a single non-empty layout label")
        aliases[label] = name
    power_rail, ground_rail = rails
    if (
        len(set(aliases.values())) != 2
        or aliases[power_rail] == ground_rail
        or aliases[ground_rail] == power_rail
    ):
        raise ErcError(
            "power.power_net and power.ground_net collide with each other "
            "or the opposite library rail"
        )
    native = {rail: rail for rail in rails}
    if power.get("library_rail_labels", native) != aliases:
        raise ErcError(
            f"power.library_rail_labels must confirm {power_rail} and "
            f"{ground_rail} map to the configured nets. Regenerate the response "
            "or write the aliases explicitly in your spec."
        )
    nets = [{"name": name, "kind": "supply"} for name in aliases.values()]
    nets.extend(
        {"name": label, "kind": "supply", "same_net_as": name}
        for label, name in aliases.items()
        if label != name
    )
    return nets


def _check_power(power: dict[str, Any], profile: SupplyProfile) -> None:
    if power.get("pdn") is not True or power.get("global_connect") is not True:
        raise ErcError(
            "power.pdn and power.global_connect must be true. "
            "Route with an explicit power grid."
        )
    master = profile.tapcell_master
    if "tapcell_master" not in power or power["tapcell_master"] != master:
        expected = master or f"null ({profile.platform} cells draw their own ties)"
        raise ErcError(f"unsupported power.tapcell_master; expected {expected}")
    straps = power.get("straps")
    if not isinstance(straps, list) or not straps:
        raise ErcError("power.straps must be a non-empty array of applied straps")
    for index, strap in enumerate(straps):
        layer = _object(strap, f"power.straps[{index}]").get("layer")
        if layer not in profile.strap_layers:
            raise ErcError(
                f"power.straps[{index}].layer {layer!r} is outside the "
                f"{profile.platform} ladder"
            )


def _layer(pair: Layer) -> str:
    return f"{pair[0]}/{pair[1]}"


def _stackup(profile: SupplyProfile) -> list[dict[str, str]]:
    stackup = []
    for index, (name, layer, label) in enumerate(profile.levels):
        entry = {"name": name}
        if index == 0:
            entry["role"] = "gate"
        entry["layer"] = _layer(layer)
        if index == 0:
            entry["active_layer"] = _layer(profile.active)
        if label is not None:
            entry["label_layer"] = _layer(label)
        stackup.append(entry)
    return stackup


def _ties(profile: SupplyProfile, power: dict[str, Any]) -> list[dict[str, Any]]:
    nwell = _layer(profile.nwell)
    ties = []
    for name, region, rule, net in (
        ("nwell_tap", {"well_layer": nwell}, profile.well_tap, "power_net"),
        (
            "substrate_tap",
            {"well_layer": None, "well_complement_of": nwell},
            profile.substrate_tap,
            "ground_net",
        ),
    ):
        selector: dict[str, Any] = (
            {"tap_is_dedicated": True} if rule is None else {rule[0]: [_layer(rule[1])]}
        )
        ties.append(
            {
                "name": name,
                **region,
                "tap_layer": _layer(profile.tap_layer),
                **selector,
                # The first conductor above the gate, reached by the first cut.
                "connect_to": profile.levels[1][0],
                "through": profile.cuts[0][0],
                "net": power[net],
            }
        )
    return ties


def supply_spec_from_pnr(response: Any) -> dict[str, Any]:
    report = _object(response, "--pnr-response")
    profile = _check_profile(report)
    power = _object(report.get("power"), "power")
    _check_power(power, profile)
    names = [name for name, _, _ in profile.levels]
    return {
        "stackup": _stackup(profile),
        "vias": [
            {"name": name, "layer": _layer(cut), "between": [lower, upper]}
            for (name, cut), lower, upper in zip(
                profile.cuts, names[:-1], names[1:], strict=True
            )
        ],
        "nets": _supplies(power, profile.rails),
        "ties": _ties(profile, power),
    }
