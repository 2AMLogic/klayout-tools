"""Global-connect pin patterns used to build and describe an OpenROAD PDN."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from .place_and_route_asap7 import RVT_LIBRARIES

#: Per-cell-library ``add_global_connection`` pin-pattern rules for the
#: optional ``request.power`` PDN stage (issue #1091) -- same not-derivable-
#: from-the-install, verified-not-guessed posture as
#: :data:`_CTS_BUFFER_CELLS`/:data:`_ROUTING_LAYER_RANGE`/
#: :data:`_ANTENNA_DIODE_CELLS` above, but sourced from each platform's own
#: PDN grid config rather than `config.mk`: `add_global_connection`'s own
#: `-pin_pattern` alias list (`VDDPE`/`VDDCE`/etc.) is a *platform*
#: convention describing how real macro/IO-ring instances name their PG
#: pins, not something derivable from a standard cell's own LEF `PIN ...
#: USE POWER/GROUND` entries.
#:
#: Each tuple is `(net_role, pin_pattern, is_primary)`. `net_role` selects
#: which of `request.power.power_net`/`.ground_net` the generated
#: `add_global_connection -net {...}` call names; exactly one entry per role
#: carries `is_primary=True`, emitting that call's `-power`/`-ground` flag --
#: the pin `pdngen` treats as that net's primary, connectivity-defining
#: port, mirroring `add_global_connection`'s own flag semantics (confirmed
#: live, `openroad -no_init`, `help add_global_connection`, this repo's own
#: sandboxed OpenROAD 26Q3-1278-g4421880472 install, 2026-08-17). The
#: pattern list itself is copied verbatim from each platform's own PDN
#: config, fetched 2026-08-17 from
#: `The-OpenROAD-Project/OpenROAD-flow-scripts` @ `master`:
#: - `sky130_fd_sc_hd` -> `platforms/sky130hd/pdn.tcl`
#: - `gf180mcu_fd_sc_mcu9t5v0` ->
#:   `platforms/gf180/openROAD/pdn/pdn_grid_strategy_9t_6M.cfg`
#: - `gf180mcu_fd_sc_mcu7t5v0` (issue #1649) ->
#:   `platforms/gf180/openROAD/pdn/pdn_grid_strategy_7t_6M.cfg`'s `global
#:   connections` section -- byte-for-byte the same `add_global_connection`
#:   pattern list as the `9t` config above (`PDN_TCL ?= .../pdn_grid_strategy_
#:   $(TRACK_OPTION)_6M.cfg` selects the sibling file per `TRACK_OPTION`, but
#:   both files' global-connection rules are identical), fetched 2026-09-11
#:   from the same `OpenROAD-flow-scripts` @ `master`.
#: - `sg13g2_stdcell` (issue #1784) -> IHP's own LibreLane platform config
#:   (`libs.tech/librelane/config.tcl`, IHP-Open-PDK v0.3.0) names exactly
#:   `SCL_POWER_PINS "VDD"` / `SCL_GROUND_PINS "VSS"` -- no macro/IO-ring
#:   pin-alias list at all, unlike sky130/gf180mcu's `VDDPE`/`VDDCE`/etc
#:   families (this platform's own PDN config has no macro-power-domain
#:   convention to alias). Cross-checked against the installed
#:   `libs.ref/sg13g2_stdcell/lef/sg13g2_stdcell.lef`: every standard cell's
#:   only power/ground pins are `VDD` (`USE POWER`) / `VSS` (`USE GROUND`),
#:   with no other `USE POWER`/`USE GROUND` pin name anywhere in the file --
#:   so this entry is deliberately just the two primary patterns, no
#:   `is_primary=False` aliases.
#: - `sg13cmos5l_stdcell` (issue #11310) -> the same two primaries, on the
#:   same two citations read from IHP-Open-PDK v.0.4.0's `ihp-sg13cmos5l/`
#:   tree: `libs.tech/librelane/config.tcl` names `SCL_POWER_PINS "VDD"` /
#:   `SCL_GROUND_PINS "VSS"`, and all 84 macros of the installed
#:   `libs.ref/sg13cmos5l_stdcell/lef/sg13cmos5l_stdcell.lef` carry only
#:   `VDD` (`USE POWER`) / `VSS` (`USE GROUND`) as power/ground pins.
_POWER_PIN_PATTERNS: dict[str, tuple[tuple[str, str, bool], ...]] = {
    "sky130_fd_sc_hd": (
        ("power", "^VDD$", True),
        ("power", "^VDDPE$", False),
        ("power", "^VDDCE$", False),
        ("power", "VPWR", False),
        ("power", "VPB", False),
        ("ground", "^VSS$", True),
        ("ground", "^VSSE$", False),
        ("ground", "VGND", False),
        ("ground", "VNB", False),
    ),
    "gf180mcu_fd_sc_mcu9t5v0": (
        ("power", "^VDD$", True),
        ("power", "^VDDPE$", False),
        ("power", "^VDDCE$", False),
        ("power", "^VDDP$", False),
        ("power", "^VDDC$", False),
        ("power", "^VNW$", False),
        ("ground", "^VSS$", True),
        ("ground", "^VSSE$", False),
        ("ground", "^VSSC$", False),
        ("ground", "^VPW$", False),
    ),
    "gf180mcu_fd_sc_mcu7t5v0": (
        ("power", "^VDD$", True),
        ("power", "^VDDPE$", False),
        ("power", "^VDDCE$", False),
        ("power", "^VDDP$", False),
        ("power", "^VDDC$", False),
        ("power", "^VNW$", False),
        ("ground", "^VSS$", True),
        ("ground", "^VSSE$", False),
        ("ground", "^VSSC$", False),
        ("ground", "^VPW$", False),
    ),
    "sg13g2_stdcell": (
        ("power", "^VDD$", True),
        ("ground", "^VSS$", True),
    ),
    "sg13cmos5l_stdcell": (
        ("power", "^VDD$", True),
        ("ground", "^VSS$", True),
    ),
}


def applied_power_pins(
    cell_library: str, library: dict[str, Any] | None
) -> Sequence[tuple[str, str, bool]]:
    if library is not None and "power_pins" in library:
        return library["power_pins"]
    return _POWER_PIN_PATTERNS[cell_library]


#: The ``(power, ground)`` pin/rail names each library's own cells draw, for
#: every library whose rail mapping the response echoes as
#: ``power.library_rail_labels``. The names match each library's primary
#: :data:`_POWER_PIN_PATTERNS` entries and the net-name text on its cell GDS
#: rails (sky130's ``VPWR``/``VGND``; ``VDD``/``VSS`` on the rest, ASAP7
#: from :data:`~klayout_tools.place_and_route_asap7.RVT_LIBRARY_DEFAULTS`).
#: ``klt erc --pnr-response`` reads the same table (issue #11813).
_LIBRARY_RAILS: dict[str, tuple[str, str]] = {
    "sky130_fd_sc_hd": ("VPWR", "VGND"),
    **dict.fromkeys(
        (
            "gf180mcu_fd_sc_mcu7t5v0",
            "gf180mcu_fd_sc_mcu9t5v0",
            "sg13g2_stdcell",
            "sg13cmos5l_stdcell",
            "asap7sc7p5t_28",
            *RVT_LIBRARIES,
        ),
        ("VDD", "VSS"),
    ),
}


def _may_rerail(rule: dict[str, Any], label: str, rail_net: str, net: str) -> bool:
    """True when a caller ``global_connections`` rule (issue #10923), binding
    to ``net``, can take ``label`` off ``rail_net``: the two differ and its
    pattern matches the label, or cannot be read here and might."""
    if net == rail_net:
        return False
    try:
        return re.search(rule["pin_pattern"], label) is not None
    except re.error:
        return True


def library_rail_labels(
    power: dict[str, Any],
    pins: Sequence[tuple[str, str, bool]],
    rails: tuple[str, str],
) -> dict[str, str] | None:
    """Identify only independently known rail labels with unambiguous rules.

    ``rails`` is the library's ``(power, ground)`` rail names. Arbitrary
    OpenROAD regular expressions stay opaque. A literal that only partly
    matches a rail is also inconclusive without the engine's matcher. So is a
    table a caller's ``global_connections`` rule may re-rail: one that can
    match either rail and binds another net than that rail's -- the other
    role's, or a secondary one (issue #12386).
    """
    roles_by_rail = dict(zip(rails, ("power", "ground"), strict=True))
    primary = {role: power[f"{role}_net"] for role in ("power", "ground")}
    if any(
        _may_rerail(
            rule, label, primary[role], rule.get("net", primary[rule["net_role"]])
        )
        for rule in power.get("global_connections", ())
        for label, role in roles_by_rail.items()
    ):
        return None
    matched: dict[str, set[str]] = {label: set() for label in rails}
    for role, pattern, _primary in pins:
        literal = re.fullmatch(r"\^?([A-Za-z0-9_]+)\$?", pattern)
        if literal is None:
            return None
        name = literal.group(1)
        for label, roles in matched.items():
            if label == name:
                roles.add(role)
            elif name in label:
                return None
    if matched != {label: {role} for label, role in roles_by_rail.items()}:
        return None
    return {rails[0]: power["power_net"], rails[1]: power["ground_net"]}


def rail_label_evidence(
    power: dict[str, Any], cell_library: str, library: dict[str, Any] | None
) -> dict[str, Any]:
    rails = _LIBRARY_RAILS.get(cell_library)
    if rails is None:
        return {}
    return {
        "library_rail_labels": library_rail_labels(
            power, applied_power_pins(cell_library, library), rails
        )
    }
