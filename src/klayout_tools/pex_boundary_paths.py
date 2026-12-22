"""Boundary paths disclosed by coupled PEX runs and checked by item 7."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .extract_base import PARASITIC_MODEL_SCOPE


def critical_net_reach(
    names: Sequence[str], nets: Sequence[Mapping[str, Any]]
) -> tuple[bool, bool]:
    """Whether the selection reached an emitted net and a distributed ladder."""
    selected = set(names)
    matched = [net for net in nets if net["net"] in selected]
    return bool(matched), any(net.get("rc_model") == "distributed" for net in matched)


#: Why the shared supply/ground entry is ``modelled: false`` although every
#: net carries a series R: the R is per tap, and the star's centre is the pin
#: an ideal source drives, so nothing one block draws moves the other's taps.
_NO_SHARED_IMPEDANCE = (
    " -- so no shared supply or ground path is claimed: in the star model "
    "each tap's R ends at the net's own hub, which for a supply or ground pin "
    "is held by the testbench's ideal source, and the two blocks' taps share "
    "no impedance; a --distributed-rc ladder orders taps by a device-placement "
    "proxy, and this run does not establish that it shares a segment between "
    "the blocks; not a power-grid solve"
)

_SUBSTRATE_SCOPE = (
    "one synthesized substrate net with a DC tie per extraction; no substrate "
    "network between the blocks' taps. Every net's ground capacitance returns "
    "to that one node, so in transient it couples nets across the block "
    "boundary unless the tie holds it (at the default shunt it is capacitively "
    "floating; see --substrate-tie-ohms) -- a common-node artifact of the "
    "model, not a substrate prediction"
)


def boundary_paths(
    *,
    lateral_coupling: bool,
    distributed_rc: bool,
    substrate_dc_tie: Mapping[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    """A modelled / not-modelled entry for each path that crosses the block
    boundary, as the current parasitic model has it.

    Reported, never re-derived: the coupling and supply entries quote
    :data:`~klayout_tools.extract_base.PARASITIC_MODEL_SCOPE`, the one
    statement of the model's limits that ``extraction.model`` and the written
    netlist's header already carry, so this block cannot describe a different
    model than the extraction it rode in on.

    - ``inter_block_coupling`` -- modelled, because one extraction holds both
      blocks' nets: vertical-overlap coupling between any two of them is
      computed unconditionally, and ``lateral`` says whether the lateral pass
      had a selected net with parasitic geometry and a deck coefficient.
    - ``shared_supply_ground`` -- **not modelled**: every net has its own
      first-order series R, but the two blocks' taps on a supply pin share no
      impedance, so supply noise does not cross between them.
      ``distributed_rc`` says whether extraction emitted a ladder for a selected net.
    - ``substrate`` -- **not modelled**: one synthesized net with a DC tie,
      whose ``substrate_dc_tie`` is quoted so a reader sees the tie the
      blocks do share. That common node does couple the blocks in transient
      when it floats, which the scope says. A substrate network is its own
      capability.
    """
    return {
        "inter_block_coupling": {
            "modelled": True,
            "lateral": lateral_coupling,
            "scope": PARASITIC_MODEL_SCOPE["coupling"],
        },
        "shared_supply_ground": {
            "modelled": False,
            "distributed_rc": distributed_rc,
            "scope": PARASITIC_MODEL_SCOPE["resistance"] + _NO_SHARED_IMPEDANCE,
        },
        "substrate": {
            "modelled": False,
            "scope": _SUBSTRATE_SCOPE,
            "dc_tie": dict(substrate_dc_tie) if substrate_dc_tie else None,
        },
    }
