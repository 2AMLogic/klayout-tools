"""Which nodes ``klt sim --op-lint`` treats as ground and positive supply."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .op_sanity import ParsedNetlist
    from .sim_corner_point import CornerPoint

#: Node names always treated as ground, independent of what the request
#: declares. ``0`` is SPICE's own global ground; the rest are the
#: conventional spellings sky130/gf180mcu netlists and this repo's own
#: extracted netlists use.
_DEFAULT_GROUND_NODES = frozenset(
    {"0", "gnd", "gnd!", "gnda", "gndd", "vss", "vssa", "vssd", "vgnd", "vsubs"}
)

#: Node names treated as the positive supply when the request declares no
#: ``corners.supply_v`` axis to derive it from (see :func:`_classify_rails`).
_DEFAULT_SUPPLY_NODES = frozenset(
    {"vdd", "vdda", "vddd", "vcc", "vcca", "vccd", "vpwr", "vpb"}
)


def _rail_supply_v(
    corners_spec: dict[str, Any], point: CornerPoint
) -> dict[str, float]:
    """``point.supply_v`` minus the sources only ``corners.variants`` added:
    those are bias arrangements, not declared rails. A variant that overrides
    a ``corners.supply_v`` key keeps that key, at the variant's value."""
    declared = corners_spec.get("supply_v") or {}
    bias = {
        name
        for variant in corners_spec.get("variants") or []
        for name in variant["sources"]
        if name not in declared
    }
    return {key: volts for key, volts in point.supply_v.items() if key not in bias}


def _classify_rails(
    parsed: ParsedNetlist,
    supply_v: dict[str, float],
    overrides: dict[str, Any],
) -> tuple[set[str], set[str]]:
    """Ground and positive-supply node sets for this netlist.

    Three sources, in increasing precedence: the conventional node-name
    spellings (:data:`_DEFAULT_GROUND_NODES`/:data:`_DEFAULT_SUPPLY_NODES`),
    the request's own ``corners.supply_v`` keys -- which name **source
    elements** ``klt sim`` ``alter``s, so each one's positive terminal is by
    construction a declared supply rail -- and an explicit
    ``op_lint.rails`` override.

    ``supply_v`` maps each such key (the source's full element name) to its
    value at the linted corner. That value, not the netlist literal, is what
    the source drives, so a ``DC 0`` placeholder is not a 0 V tie. A 0 V
    corner (a powered-down rail) leaves the literal in charge.

    Deliberately narrow: a node is *not* promoted to "supply" merely because
    some voltage source drives it. A testbench's own stimulus source (``Vin
    in 0 DC 0.9``) drives a node to a nonzero DC voltage without that node
    being a rail, and treating it as one would turn every input-driven
    drain into a false ``drain_tied_to_rail`` finding.
    """
    ground = {node for node in _DEFAULT_GROUND_NODES if node in parsed.nodes}
    ground.add("0")
    supply = {node for node in _DEFAULT_SUPPLY_NODES if node in parsed.nodes}

    sources = dict(parsed.sources)
    for key, volts in supply_v.items():
        name = key.lower()
        if name not in sources:
            continue
        plus, minus, literal = sources[name]
        value = volts or literal
        sources[name] = (plus, minus, value)
        if value is not None and value < 0:
            plus, minus = minus, plus
        if minus in ground or minus == "0":
            supply.add(plus)

    _propagate_zero_volt_ground(sources, ground)

    declared_ground = overrides.get("ground")
    if isinstance(declared_ground, list):
        ground |= {str(node).lower() for node in declared_ground}
    declared_supply = overrides.get("supply")
    if isinstance(declared_supply, list):
        supply |= {str(node).lower() for node in declared_supply}

    return ground, supply - ground


def _propagate_zero_volt_ground(
    sources: dict[str, tuple[str, str, float | None]], ground: set[str]
) -> None:
    """A source tied across two nodes with a resolvable 0 V value is a
    short -- the far node is the same rail as the near one (this is how
    ``Vvsubs vsubs 0 DC 0`` style substrate ties read). Updates ``ground``
    in place, walking ``sources`` once in declaration order."""
    for plus, minus, value in sources.values():
        if value == 0.0:
            if minus in ground:
                ground.add(plus)
            elif plus in ground:
                ground.add(minus)
