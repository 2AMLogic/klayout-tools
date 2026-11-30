"""Series-order and parallel-stack normalisation for ``klt lvs`` (issue #8191).

Opt-in through ``options.normalize_stacks`` (FinFET decks only). ASAP7 draws
28 RVT masters with a different stack topology than their CDL: the same
series devices in another order, or parallel series stacks with distinct
internal nodes where the CDL folds them into one wider stack. Both are the
same switch-level circuit, so this module reduces **both** netlists to one
canonical form before the comparer runs -- per circuit pair, before any
flatten, so the cost is per library cell and not per placement. The
read-only half (which nets are chain nodes, how chains are found and keyed)
lives in :mod:`klayout_tools.lvs_stack_analysis`.

Three reductions, each electrically neutral on its own:

* **Series chain** -- the devices of a chain joined through *chain nodes*
  (nothing but two same-class MOS source/drain terminals) are re-ordered by
  gate key between the chain's two end nets.
* **Parallel fold** -- chains with the same two end nets, the same device
  class and ``L`` per position and the *same gate net* per position are
  parallel copies: their internal nodes are joined and the now-parallel
  devices folded by KLayout's own combiner (``NFIN`` summed).
* **Series stages** -- a *pure* node touched by exactly two groups of
  devices is a series cut; the groups on either side are two-terminal
  sub-networks in series, so along a path of such cuts the groups are sorted
  by their key.

A circuit pair is rewritten **only when its two sides are drawn differently**
(the analysis module's ``_plan`` compares how each side's stacks are drawn,
in terms that do not depend on net names). A cell whose layout and CDL
already agree -- the 181 ASAP7 masters that match today -- is left untouched
and gets no entry. Every rewrite that is applied is disclosed as
``topology.stack_normalised`` (:func:`stack_disclosures`), so a ``"match"``
reached this way is never indistinguishable from an identity match.
``NetlistComparer.join_symmetric_nets`` is not used.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .lvs_base import CATEGORY_TOPOLOGY_STACK_NORMALISED, LvsError
from .lvs_stack_analysis import (
    _Analysis,
    _bundle_key,
    _Chain,
    _dev_key,
    _fold_groups,
    _orient,
    _plan,
    _stage_paths,
)

if TYPE_CHECKING:
    import klayout.db as kdb

KIND_SERIES_ORDER = "series-order"
KIND_PARALLEL_FOLD = "parallel-fold"

#: Bounded fixed-point passes per circuit: a fold or a stage permutation
#: changes the node structure, so the cheaper reductions run again after one.
MAX_PASSES = 12
#: Independent ``combine_devices()`` attempts for a folded circuit (KLayout's
#: combiner can trip an internal-consistency error on a partial-match device
#: group, issues #466/#1185).
COMBINE_ATTEMPTS = 5


def parse_normalize_stacks(options: Mapping[str, Any], finfet: bool) -> bool:
    """``options.normalize_stacks`` (default ``False``). A non-boolean is a
    request error; the option is refused on a non-FinFET deck."""
    value = options.get("normalize_stacks", False)
    if not isinstance(value, bool):
        raise LvsError("options.normalize_stacks must be a JSON boolean")
    if value and not finfet:
        raise LvsError(
            "options.normalize_stacks requires a FinFET layout.deck (e.g. asap7): "
            "series-order and parallel-stack normalisation is defined only for "
            "the FinFET comparison path"
        )
    return value


def stack_replay_options(echoed: Mapping[str, Any]) -> dict[str, Any]:
    """``{"normalize_stacks": True}`` when the committed report echoed it on
    (``false`` is the default, so it is left out of the reconstructed request)."""
    return {"normalize_stacks": True} if echoed.get("normalize_stacks") is True else {}


def stack_disclosures(
    records: list[dict[str, Any]], category: str = CATEGORY_TOPOLOGY_STACK_NORMALISED
) -> list[dict[str, Any]]:
    """``severity: "warning"`` ``mismatches[]`` entries, one per record, so a
    ``"match"`` reached under the normalisation is never silent."""
    from .lvs_mismatch import _mismatch

    entries = []
    for record in records:
        if record["kind"] == KIND_PARALLEL_FOLD:
            action = f"folded {record['chains']} parallel series stack(s)"
            if record.get("status") == "combine_incomplete":
                action += " (KLayout's combine_devices() left some copies unmerged)"
        else:
            action = " and ".join(
                f"{verb} {record[key]} {noun}"
                for verb, key, noun in (
                    ("reordered", "chains", "series chain(s)"),
                    ("permuted", "stages", "series stage path(s)"),
                )
                if record.get(key)
            )
        entries.append(
            _mismatch(
                category,
                "warning",
                f"options.normalize_stacks {action} in circuit "
                f"'{record['circuit']}' on the {record['side']} netlist before "
                "comparing -- the two sides draw that stack differently while "
                "the switch-level circuit is the same, so this verdict rests "
                "on the normalisation",
                record["side"],
                details=dict(record),
            )
        )
    return entries


def _reference_master(layout_name: str, names: Mapping[str, str]) -> str | None:
    """Resolve an exact master first. The routed ASAP7 GDS can contain placed
    variants such as INVx1_ASAP7_75t_R$VAR1 of one CDL master. Pairing selects
    the circuits to normalise; the comparer still checks their devices."""
    upper = layout_name.upper()
    if upper in names:
        return names[upper]
    variant = re.fullmatch(r"(.+_ASAP7_75T_(?:R|L|SL))\$VAR[0-9]+", upper)
    return names.get(variant[1]) if variant else None


def _pairs(
    layout_netlist: kdb.Netlist,
    reference_netlist: kdb.Netlist,
    layout_top: str | None,
    reference_top: str | None,
) -> list[tuple[str, str]]:
    """``(layout circuit, reference circuit)`` for every circuit the two
    netlists share by name (case insensitive; the SPICE reader upper-cases),
    the selected tops paired first even when their names differ."""
    layout_names = _reachable_names(layout_netlist, layout_top)
    reference_names = _reachable_names(reference_netlist, reference_top)
    by_upper = {name.upper(): name for name in reference_names}
    pairs = []
    for name in layout_names:
        target = _reference_master(name, by_upper)
        if target is not None:
            pairs.append((name, target))
    tops = (
        [(layout_names[0], reference_names[0])]
        if layout_names and reference_names
        else []
    )
    if tops and pairs[:1] != tops:
        pairs[:0] = tops
    return pairs


def pairs_cover_devices(
    layout_netlist: kdb.Netlist,
    reference_netlist: kdb.Netlist,
    layout_top: str | None,
    reference_top: str | None,
) -> bool:
    """Whether every device-bearing circuit beneath either top is paired, so
    the per-circuit reduction sees the whole design. A flat side against a
    hierarchical one fails this: its lone top holds every device while the
    other side's cells have no counterpart, and rewriting the top alone
    would canonicalise one side of a stack and not the other."""
    pairs = _pairs(layout_netlist, reference_netlist, layout_top, reference_top)
    paired = {layout for layout, _ in pairs} | {reference for _, reference in pairs}
    for netlist, top in (
        (layout_netlist, layout_top),
        (reference_netlist, reference_top),
    ):
        for name in _reachable_names(netlist, top):
            circuit = netlist.circuit_by_name(name)
            if _has_devices(circuit) and name not in paired:
                return False
    return True


def _has_devices(circuit: kdb.Circuit | None) -> bool:
    return circuit is not None and any(True for _ in circuit.each_device())


def is_flat(netlist: kdb.Netlist, top: str | None) -> bool:
    """Whether every device beneath ``top`` sits in ``top`` itself."""
    names = _reachable_names(netlist, top)
    if not names:
        return False
    root = netlist.circuit_by_name(names[0])
    if not _has_devices(root):
        return False
    return not any(_has_devices(netlist.circuit_by_name(name)) for name in names[1:])


def normalise_stacks_pairs(
    layout_netlist: kdb.Netlist,
    reference_netlist: kdb.Netlist,
    layout_top: str | None,
    reference_top: str | None,
) -> list[dict[str, Any]]:
    """Normalise every circuit pair the two netlists share by name.

    A pair is rewritten only when its two sides draw their stacks differently
    (``_plan``); a pair that already agrees is left exactly as drawn, so the
    option never adds an entry to a cell that needed no normalisation. An
    unresolvable ``top`` yields no pairs and leaves the authoritative error
    to circuit selection."""
    records: list[dict[str, Any]] = []
    for layout_name, reference_name in _pairs(
        layout_netlist, reference_netlist, layout_top, reference_top
    ):
        layout_circuit = layout_netlist.circuit_by_name(layout_name)
        reference_circuit = reference_netlist.circuit_by_name(reference_name)
        if layout_circuit is None or reference_circuit is None:
            continue
        if _plan(_Analysis(layout_circuit, labelled_nets_are_ports=True)) == _plan(
            _Analysis(reference_circuit)
        ):
            continue
        records.extend(normalise_circuit(layout_netlist, layout_circuit, "layout"))
        records.extend(
            normalise_circuit(reference_netlist, reference_circuit, "reference")
        )
    return records


def _reachable_names(netlist: kdb.Netlist, top: str | None) -> list[str]:
    """Circuit names beneath ``top`` in breadth-first order (``top`` first);
    ``[]`` when ``top`` does not resolve to one circuit."""
    root = None
    if top is not None:
        root = netlist.circuit_by_name(top)
    else:
        tops = list(netlist.top_circuits())
        if len(tops) == 1:
            root = tops[0]
    if root is None:
        return []
    names = [root.name]
    seen = {root.name}
    pending = [root.name]
    while pending:
        circuit = netlist.circuit_by_name(pending.pop(0))
        if circuit is None:
            continue
        for sub in circuit.each_subcircuit():
            child = sub.circuit_ref()
            if child is not None and child.name not in seen:
                seen.add(child.name)
                names.append(child.name)
                pending.append(child.name)
    return names


def normalise_circuit(
    netlist: kdb.Netlist, circuit: kdb.Circuit, side: str
) -> list[dict[str, Any]]:
    """Reduce one circuit in place and return its records (empty when nothing
    was applied). ``netlist`` is only needed for the folded circuit's
    ``combine_devices()`` retry."""
    name = circuit.name
    before = sum(1 for _ in circuit.each_device())
    totals = {"chains": 0, "stages": 0, "folds": 0}
    status = "applied"
    for _ in range(MAX_PASSES):
        analysis = _Analysis(circuit, labelled_nets_are_ports=side == "layout")
        if not analysis.chains:
            break
        reordered = _reorder_chains(analysis)
        if reordered:
            totals["chains"] += reordered
            continue
        folded = _fold_parallel(analysis)
        if folded:
            totals["folds"] += folded
            if not _combine_folded(netlist, name):
                status = "combine_incomplete"
            circuit = netlist.circuit_by_name(name)
            continue
        permuted = _permute_stages(analysis)
        if not permuted:
            break
        totals["stages"] += permuted
    after = sum(1 for _ in circuit.each_device())
    record = {"circuit": name, "side": side}
    records: list[dict[str, Any]] = []
    if totals["chains"] or totals["stages"]:
        records.append(
            {
                **record,
                "kind": KIND_SERIES_ORDER,
                "chains": totals["chains"],
                "stages": totals["stages"],
                "devices_before": before,
                "devices_after": after,
            }
        )
    if totals["folds"]:
        records.append(
            {
                **record,
                "kind": KIND_PARALLEL_FOLD,
                "chains": totals["folds"],
                "devices_before": before,
                "devices_after": after,
                "status": status,
            }
        )
    return records


def _reorder_chains(analysis: _Analysis) -> int:
    """Sort every multi-device chain by device key; how many chains changed
    (the caller re-analyses when any did)."""
    changed = 0
    for chain in analysis.chains:
        if len(chain.devs) < 2:
            continue
        oriented = _orient(analysis, chain)
        order = sorted(
            range(len(oriented.devs)),
            key=lambda i: _dev_key(analysis, oriented.devs[i]),
        )
        if order == list(range(len(oriented.devs))):
            continue
        shuffled = _Chain(
            [oriented.devs[i] for i in order],
            oriented.nets,
            [oriented.prev[i] for i in order],
            [oriented.next[i] for i in order],
        )
        for i, dev in enumerate(shuffled.devs):
            dev.obj.connect_terminal(shuffled.prev[i], analysis.net(shuffled.nets[i]))
            dev.obj.connect_terminal(
                shuffled.next[i], analysis.net(shuffled.nets[i + 1])
            )
        changed += 1
    return changed


def _fold_parallel(analysis: _Analysis) -> int:
    """Join the internal nodes of parallel chain copies (the caller folds the
    now-parallel devices); how many chains were folded."""
    folded = 0
    for copies in _fold_groups(analysis).values():
        if len(copies) < 2:
            continue
        master = copies[0]
        for copy in copies[1:]:
            for keep, gone in zip(master.nets[1:-1], copy.nets[1:-1], strict=True):
                analysis.circuit.join_nets(analysis.net(keep), analysis.net(gone))
        folded += len(copies)
    return folded


def _combine_folded(netlist: kdb.Netlist, name: str) -> bool:
    """``combine_devices()`` on the folded circuit: the first attempt in
    place, retries on independent netlist copies (issues #466/#1185).
    ``False`` when every attempt hit KLayout's internal-consistency error."""
    for attempt in range(COMBINE_ATTEMPTS):
        candidate = netlist if attempt == 0 else netlist.dup()
        try:
            candidate.circuit_by_name(name).combine_devices()
        except RuntimeError:
            continue
        if candidate is not netlist:
            netlist.assign(candidate)
        return True
    return False


def _permute_stages(analysis: _Analysis) -> int:
    """Sort the device groups along every path of series cuts; how many paths
    changed."""
    permuted = 0
    for path, sequence, bundles in _stage_paths(analysis):
        canonical = sorted(sequence, key=lambda b: _bundle_key(analysis, bundles[b]))
        if canonical == sequence:
            continue
        for new_pos, bundle in enumerate(canonical):
            old_pos = sequence.index(bundle)
            for chain in bundles[bundle]:
                _rehome(
                    analysis,
                    chain,
                    path[old_pos],
                    path[old_pos + 1],
                    path[new_pos],
                    path[new_pos + 1],
                )
        permuted += 1
    return permuted


def _rehome(
    analysis: _Analysis,
    chain: _Chain,
    lo: int,
    hi: int,
    new_lo: int,
    new_hi: int,
) -> None:
    """Move a chain from between ``(lo, hi)`` to between ``(new_lo,
    new_hi)``: the end that sat on ``lo`` goes to ``new_lo``."""
    on_lo = chain if chain.nets[0] == lo else chain.reversed()
    on_lo.devs[0].obj.connect_terminal(on_lo.prev[0], analysis.net(new_lo))
    on_lo.devs[-1].obj.connect_terminal(on_lo.next[-1], analysis.net(new_hi))
