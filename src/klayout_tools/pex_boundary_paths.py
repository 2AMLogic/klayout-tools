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

    This is the curated engine's statement. The merged runset leg writes a
    different network and gets its own: :func:`merged_boundary_paths`.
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


#: The merged leg's coupling: the curated leg's rows, carried between the
#: nets the correspondence matched and nowhere else. ``--critical-net`` is
#: refused on this route, so there is no lateral pass to describe.
_MERGED_COUPLING_SCOPE = (
    "the curated deck's vertical-overlap coupling, carried between matched "
    "nets only: one capacitor between two nets' capacitor hubs per curated "
    "coupling row whose two labels each resolve to one matched net. No lateral "
    "pass (--critical-net is refused on this route). A net the correspondence "
    "left unmatched carries no parasitics at all, so nothing couples to or "
    "from it, and a row with an ambiguous or unmatched label is left out "
    "(coverage.omitted_couplings)"
)

#: The merged writer's R (issue #11528): a star over the runset device
#: terminals the terminal join mapped -- each on its own leg node with the
#: curated star's own per-terminal value back to the net, which is the hub
#: -- or, for a net nothing mapped, either the older node -> hub form with
#: every terminal on the node (the default; the R screens the capacitance in
#: AC and transient analysis, issue #12071) or, under
#: ``--unmapped-net-resistance unwritten``, no R with the capacitors on the
#: net's own node.
_MERGED_RESISTANCE_SCOPE = (
    "per matched net, a star over the runset device terminals the terminal "
    "join mapped by connectivity (same terminal name, same device terminal "
    "set, and agreement on every matched net): each mapped terminal sits on "
    "its own leg node with one series resistor carrying the curated star's "
    "own per-terminal value back to the net, which is the hub (parallel "
    "units nothing can tell apart pair as a group, each leg taking an even "
    "share of the group's curated values) -- so the R "
    "lies between the net's terminals, and between a terminal and the port "
    "or testbench drive on the hub. A terminal that could not be mapped "
    "unambiguously is never guessed: it stays on the hub with no leg and "
    "its share of R is left out. A net with no mappable terminal takes one "
    "of two forms: by default one lumped series resistance between the net's "
    "node, where every terminal stays, and the hub holding its capacitors "
    "-- no signal crosses it at DC, but in AC and transient analysis the "
    "capacitors' current does, so above 1/(2 pi R C) it screens a "
    "capacitance to AC ground and the net loads its driver as R rather than "
    "C (coupled loading also depends on the other end), which can be "
    "optimistic for stability and delay; or, with --unmapped-net-"
    "resistance unwritten, no R at all and the capacitors on the net's own "
    "node. extraction.net_correspondence.series_resistance says, per matched "
    "net, which form was written, which terminals stayed on the hub and why, "
    "and how much R was left out, and the report warns about every net left "
    "in the screening form with a capacitor behind its R. Counted from the "
    "sheet resistance of the net's conductor fragments (poly and the metal "
    "stack) only, contact and via "
    "(cut) resistance not included; an unmatched net carries no R"
)

_MERGED_NO_SHARED_IMPEDANCE = (
    " -- so no shared supply or ground path is claimed: where the join "
    "mapped a supply or ground net's terminals, each tap's leg R ends at the "
    "net's own hub, which for a supply or ground pin is held by the "
    "testbench's ideal source, so the taps share no impedance; a net whose "
    "terminals could not be mapped keeps every tap on one node, with the "
    "single R between that node and its capacitor hub -- not between the "
    "taps -- or, unwritten, with no R at all, so supply noise the digital "
    "block makes does not reach the analog block through this model; not a "
    "power-grid solve"
)

#: The merged leg's return node: the runset's substrate net where the
#: correspondence matched it, otherwise a separate global node with the
#: deck's DC tie. ``dc_tie`` is the writer's own ``substrate_return`` record.
_MERGED_SUBSTRATE_SCOPE = (
    "one substrate return node carrying every matched net's ground "
    "capacitance -- the runset's own substrate net where the correspondence "
    "matched it, otherwise a separate global node with the deck's DC tie to "
    "SPICE ground (dc_tie names the node and the tie written) -- with no "
    "substrate network between the blocks' taps. That one node couples nets "
    "across the block boundary in transient unless the tie holds it (at the "
    "default shunt it is capacitively floating) -- a common-node artifact of "
    "the model, not a substrate prediction"
)

#: The merged leg's ``shared_supply_ground`` scope as written before issue
#: #12071, byte for byte. ``klt signoff`` compares a quoted scope for exact
#: equality, so a saved report keeps grading only while this text is frozen:
#: never edit it and never write it. Rewording the current statement above
#: needs the text it replaces kept the same way.
_PRE_12071_SUPPLY_SCOPE = (
    "per matched net, a star over the runset device terminals the terminal "
    "join mapped by connectivity (same terminal name, same device terminal "
    "set, and agreement on every matched net): each mapped terminal sits on "
    "its own leg node with one series resistor carrying the curated star's "
    "own per-terminal value back to the net, which is the hub (parallel "
    "units nothing can tell apart pair as a group, each leg taking an even "
    "share of the group's curated values) -- so the R "
    "lies between the net's terminals, and between a terminal and the port "
    "or testbench drive on the hub. A terminal that could not be mapped "
    "unambiguously is never guessed: it stays on the hub with no leg and "
    "its share of R is left out. A net with no mappable terminal keeps one "
    "lumped series resistance between the net's node, where every terminal "
    "stays, and the hub holding its capacitors, which no signal crosses; "
    "extraction.net_correspondence.series_resistance says, per matched net, "
    "which form was written, which terminals stayed on the hub and why, and "
    "how much R was left out. Counted from the sheet resistance of the net's "
    "conductor fragments (poly and the metal stack) only, contact and via "
    "(cut) resistance not included; an unmatched net carries no R"
    " -- so no shared supply or ground path is claimed: where the join "
    "mapped a supply or ground net's terminals, each tap's leg R ends at the "
    "net's own hub, which for a supply or ground pin is held by the "
    "testbench's ideal source, so the taps share no impedance; a net whose "
    "terminals could not be mapped keeps every tap on one node, with the "
    "single R between that node and its capacitor hub -- not between the "
    "taps -- so supply noise the digital block makes does not reach the "
    "analog block through this model; not a power-grid solve"
)


def legacy_merged_boundary_paths(
    correspondence: Mapping[str, Any],
) -> dict[str, dict[str, Any]] | None:
    """:func:`merged_boundary_paths` as a release before issue #12071 wrote
    it, or ``None`` when ``correspondence`` is not from one: every merge
    since publishes ``shielding_resistance_nets``, empty or not. Only the
    supply scope differs; every flag, count and tie is still recomputed."""
    if "shielding_resistance_nets" in correspondence:
        return None
    paths = merged_boundary_paths(correspondence)
    paths["shared_supply_ground"]["scope"] = _PRE_12071_SUPPLY_SCOPE
    return paths


def merged_boundary_paths(
    correspondence: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """The merged runset leg's statement (issue #11089): the same three
    entries as :func:`boundary_paths`, each describing the cards
    :func:`~klayout_tools.pex_merged_leg.merge_parasitics` actually wrote,
    read off the ``extraction.net_correspondence`` block it published.

    - ``inter_block_coupling`` -- ``modelled`` exactly when the merged leg
      carries the whole curated network: every curated parasitic island
      matched and no coupling row was dropped. Anything left out makes it
      ``false``, and ``coverage`` beside it says what: how many nets matched,
      how many runset nets and curated islands did not, and each omitted
      coupling with its reason. A fixed ``true`` would overstate a run whose
      unmatched nets carry no parasitics at all.
    - ``shared_supply_ground`` -- **not modelled**: a mapped terminal's leg
      R ends at the net's hub, which a supply or ground pin's ideal source
      holds, and an unmapped net's single R sits between its node and its
      capacitor hub (or is left out under ``--unmapped-net-resistance
      unwritten``, issue #12071) -- never between the blocks' taps
      (issue #11528).
      ``distributed_rc`` is always ``false`` (``--distributed-rc`` is
      refused on this route).
    - ``substrate`` -- **not modelled**: one return node. ``dc_tie`` is the
      writer's own ``substrate_return`` (``{curated, runset, node,
      tie_resistance_ohm}``) when it wrote a tie card, ``null`` when it wrote
      no ground capacitor and so no tie.
    """
    omitted = list(correspondence.get("omitted_couplings") or [])
    islands = len(correspondence.get("unmatched_curated_clusters") or [])
    complete = not omitted and not islands
    tie = correspondence.get("substrate_return")
    return {
        "inter_block_coupling": {
            "modelled": complete,
            "lateral": False,
            "scope": _MERGED_COUPLING_SCOPE,
            "coverage": {
                "complete": complete,
                "matched_nets": len(correspondence.get("matched") or []),
                "unmatched_runset_net_count": len(
                    correspondence.get("unmatched_runset_nets") or []
                ),
                "unmatched_curated_island_count": islands,
                "omitted_couplings": omitted,
            },
        },
        "shared_supply_ground": {
            "modelled": False,
            "distributed_rc": False,
            "scope": _MERGED_RESISTANCE_SCOPE + _MERGED_NO_SHARED_IMPEDANCE,
        },
        "substrate": {
            "modelled": False,
            "scope": _MERGED_SUBSTRATE_SCOPE,
            "dc_tie": dict(tie) if isinstance(tie, Mapping) else None,
        },
    }


def format_coverage(coverage: object) -> str:
    """One text token for a merged leg's ``coverage`` block, for the
    ``--format text`` lines of ``klt pex`` and ``klt signoff``:
    ``complete``, or ``partial`` with what was left out. ``unknown`` for a
    block of any other shape, so a malformed report renders, never raises."""
    if not isinstance(coverage, dict):
        return "unknown"
    if coverage.get("complete") is True:
        return "complete"

    def count(key: str) -> str:
        value = coverage.get(key)
        return str(value) if type(value) is int else "?"

    omitted = coverage.get("omitted_couplings")
    return (
        f"partial ({count('unmatched_runset_net_count')} runset nets unmatched, "
        f"{count('unmatched_curated_island_count')} curated islands unmatched, "
        f"{len(omitted) if isinstance(omitted, list) else '?'} couplings omitted)"
    )
