"""The declared-supply antenna exemption of `klt erc` (issue #9453).

Split out of :mod:`klayout_tools.erc_antenna` to respect the per-file size
ratchet, like :mod:`klayout_tools.erc_antenna_gf180mcu`. A gate net that is
a declared supply is exempt from antenna grading; :func:`_supply_nets`
resolves which declared names say so and :func:`_supply_net_exemption`
matches one gate net against them. The coverage side (the ``supply_net``
``inapplicable`` record) lives in :func:`klayout_tools.erc_antenna.
_antenna_coverage`.
"""

from __future__ import annotations

from typing import Any

from .erc_ties import _declared_same_net_pairs, _same_net_group_ids

#: ``coverage.inapplicable`` reason and ``gates[].antenna_exemption.reason``:
#: the gate net is a declared supply (a ``nets[]`` entry with
#: ``kind: "supply"``, or a name tied to one by ``same_net_as``). A supply
#: rail is tied to diffusion by construction (taps, driver diffusion), so the
#: cumulative-area/gate-area ratio says nothing about it -- and since a gate
#: on the rail inherits the whole rail's conductor area, the ratio is
#: deterministic and can never pass. The gate is exempt from grading, never
#: *skipped*: no antenna work was requested that failed to run.
REASON_SUPPLY_NET = "supply_net"


def _supply_nets(nets_decl: list[dict[str, Any]]) -> dict[str, tuple[str, ...]]:
    """Which declared ``nets[]`` names make a gate net a declared supply:
    every name whose ``same_net_as`` group holds at least one
    ``kind: "supply"`` entry, mapped to that group's supply names (sorted).

    The grouping is the transitive closure of the declared ties -- the same
    one the short rules grade through (:func:`_same_net_group_ids`) -- so an
    alias a spec tied to a supply (``{"name": "D", "same_net_as": "VPWR"}``)
    exempts exactly as the supply's own label does. A spec that declares no
    supply yields ``{}``, and every gate is graded as before."""
    groups = _same_net_group_ids(nets_decl, _declared_same_net_pairs(nets_decl))
    supplies: dict[int, list[str]] = {}
    for decl in nets_decl:
        if decl["kind"] == "supply":
            supplies.setdefault(groups[decl["name"]], []).append(decl["name"])
    return {
        decl["name"]: tuple(sorted(supplies[groups[decl["name"]]]))
        for decl in nets_decl
        if groups[decl["name"]] in supplies
    }


def _supply_net_exemption(
    net_name: str | None, supply_nets: dict[str, tuple[str, ...]]
) -> dict[str, Any] | None:
    """``gates[].antenna_exemption`` for a gate net, or ``None`` for a net no
    declared supply names.

    ``net_name`` is the extracted net's comma-joined label set (the same
    ``Net.expanded_name()`` :func:`~klayout_tools.erc_ties.match_net_clusters`
    splits), so a rail carrying ``"D,HI,VPWR"`` matches through ``VPWR`` --
    or through ``D``, had the spec tied ``D`` to ``VPWR`` with
    ``same_net_as``. ``nets`` names the supply declarations the match rests
    on, so the exemption is readable from the report without the spec."""
    if not net_name or not supply_nets:
        return None
    matched: set[str] = set()
    for label in net_name.split(","):
        matched.update(supply_nets.get(label, ()))
    if not matched:
        return None
    return {"reason": REASON_SUPPLY_NET, "nets": sorted(matched)}
