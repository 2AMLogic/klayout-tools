"""Net-to-net coupling capacitance for ``klt extract --parasitics``: the
vertical-overlap pass (issue #760, Extract Stage 2a) and the
critical-net-scoped lateral sidewall pass (issue #976, Epic #709 Phase 2a)
of ``_compute_parasitics`` (:mod:`klayout_tools.extract_parasitics`), split
out of that size-ratchet-capped module as a leaf (issue #8256) the way
issue #6899 split the terminal-topology helpers into
:mod:`klayout_tools.extract_terminal_topology`. The passes need nothing
from the ground pass but each net's raw per-level ``Region`` and identity
(its cluster id, plus its name for the lateral pass's ``--critical-net``
check). :func:`compute_coupling` is the entry point; each pass's docstring
carries its model.

It imports only ``klayout.db``, the deck types, ``spice_safe_net_name``, the
candidate search of :mod:`klayout_tools.extract_parasitics_neighbours`, the
progress phases of :mod:`klayout_tools.extract_progress_phases` and the
capacitor plate rules of :mod:`klayout_tools.extract_cap_top_plate`, never
``extract_parasitics`` or ``extract`` (pinned by
``tests/test_extract_base_imports.py``) -- and, like the rest of the
parasitics subsystem, is a **private implementation module, not part of the
public API**.
"""

from __future__ import annotations

from operator import itemgetter
from typing import TYPE_CHECKING, Any

from .extract_base import spice_safe_net_name
from .extract_cap_top_plate import (
    add_shielded_landing_deductions,
    capacitor_plate_masks,
)
from .extract_parasitics_neighbours import neighbour_index
from .extract_progress_phases import checked, detail, detailed, phase, phase_counter

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck


def _bbox_overlap(a: kdb.Box, b: kdb.Box) -> bool:
    """Whether a candidate pair's per-level net bounding boxes intersect, the
    last cheap test before the (expensive, C++-side) ``Region & Region``
    boolean. It runs once per candidate the box-tree query returns, not once
    per net pair (issue #12187)."""
    return a.overlaps(b)


def _net_pair_key(id_a: int, id_b: int) -> tuple[int, int]:
    """Canonical (order-independent) key for an unordered net pair -- the
    two nets' cluster ids, sorted so ``(A, B)`` and ``(B, A)`` collide into
    the same accumulator entry. Keyed by net id, never by name: two
    distinct nets can share one layout label (issue #9516)."""
    return (id_a, id_b) if id_a <= id_b else (id_b, id_a)


def _minus_capacitor_mask(overlap: kdb.Region, mask: kdb.Region | None) -> kdb.Region:
    """``overlap`` with a capacitor's top-plate ``mask`` cut out (issue #3021);
    ``overlap`` unchanged when the pair has no mask."""
    return overlap if mask is None else overlap - mask


def _accumulate_level_pair(
    i: int,
    coef: float,
    lower_nets: dict[kdb.Net, kdb.Region],
    upper_nets: dict[kdb.Net, kdb.Region],
    net_ids: Mapping[kdb.Net, int],
    capacitor_masks: dict[frozenset[int], kdb.Region],
    dbu: float,
    deduction_regions: dict[tuple[kdb.Net, int], kdb.Region],
    coupling_ff: dict[tuple[int, int], float],
    coupling_levels: dict[tuple[int, int], set[tuple[int, int]]],
    tick: Callable[[], None],
) -> None:
    """Fold every coupling net pair of the adjacent level pair ``(i, i+1)``,
    whose curated ``metal_overlaps[i]`` is ``coef``, into the three
    accumulators :func:`compute_vertical_coupling` owns, naming the lower net
    and how many of its candidates are checked on the heartbeat (issue #12521)."""
    import klayout.db as kdb

    pair = f"level pair [{i}, {i + 1}]"
    upper_items = [
        (net_b, net_ids[net_b], region_b) for net_b, region_b in upper_nets.items()
    ]
    # Only an upper net with a polygon near one of the lower net's can overlap
    # it, so ask a box tree instead of walking every upper net (issue #12187).
    # Positions come back ascending: the accumulators are filled in the order
    # the full walk filled them, so every float sum is unchanged.
    detail(f"{pair}: indexing {len(upper_items)} upper nets")
    near = neighbour_index([region_b for _net, _id, region_b in upper_items])
    for net_a, region_a in lower_nets.items():
        bbox_a = region_a.bbox()
        id_a = net_ids[net_a]
        item = f"{pair}, net {spice_safe_net_name(net_a.expanded_name())!r}"
        detail(f"{item}: finding candidates")
        # Never the net itself: its own via stack is no coupling (issue #760).
        # A *distinct* net sharing its label still is a candidate (issue #9516).
        found = (upper_items[position] for position in near(region_a, 0))
        candidates = [upper for upper in found if upper[0] is not net_a]
        for net_b, id_b, region_b in checked(item, candidates):
            if not _bbox_overlap(bbox_a, region_b.bbox()):
                continue
            overlap = region_a & region_b
            if overlap.is_empty():
                continue
            # A fully masked overlap is empty, so the area check below
            # skips it.
            overlap = _minus_capacitor_mask(
                overlap,
                capacitor_masks.get(frozenset((net_a.cluster_id, net_b.cluster_id))),
            )
            overlap_area_um2 = overlap.area() * dbu * dbu
            if overlap_area_um2 <= 0.0:
                continue

            for ded_key in ((net_a, i), (net_b, i + 1)):
                # `insert` appends the overlap polygons unmerged; the
                # single `merged()` in `collapse_deductions_um2` collapses
                # each accumulator once, which is both cheaper and exactly
                # the set union wanted.
                deduction_regions.setdefault(ded_key, kdb.Region()).insert(overlap)

            key = _net_pair_key(id_a, id_b)
            coupling_ff[key] = coupling_ff.get(key, 0.0) + overlap_area_um2 * coef
            coupling_levels.setdefault(key, set()).add((i, i + 1))
        tick()  # one lower-level net done, whatever it overlapped


def compute_vertical_coupling(
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    net_ids: Mapping[kdb.Net, int],
    parasitics_deck: ParasiticsDeck,
    dbu: float,
    circuit: kdb.Circuit,
    capacitor_top_regions: dict[str, kdb.Region] | None = None,
) -> tuple[
    dict[tuple[kdb.Net, int], kdb.Region],
    dict[tuple[int, int], float],
    dict[tuple[int, int], set[tuple[int, int]]],
]:
    """The vertical-overlap pass (issue #760): for each adjacent pair of
    metal levels ``(i, i+1)`` with a curated ``parasitics_deck.metal_overlaps``
    coefficient, and each pair of *distinct* nets with geometry on that pair
    of levels, the area of ``net_a``'s shapes on level ``i`` intersected with
    ``net_b``'s shapes on level ``i+1`` (a plain ``Region & Region`` boolean
    on KLayout's own already-registered per-net regions, run only for the
    pairs a box-tree query returns -- no halo) becomes a coupling capacitance
    ``overlap_area_um2 * metal_overlaps[i]`` between ``net_a`` and ``net_b``,
    subtracted from *both* nets' ground area term on their own respective level
    (``net_a``'s on level ``i``, ``net_b``'s on level ``i+1``) -- charge is
    *moved*, never duplicated. Same-net overlap (a via stack tying one net's
    own two levels together) is excluded by construction: coupling is only ever
    computed between two *distinct* nets, so a net's own via stack contributes
    nothing here (it is ordinary connectivity, already merged into one net
    upstream).

    The per-level deduction is the **geometric union** of every partner's
    overlap region with that net on that level, not the sum of their areas:
    a level participates in two adjacent pairs (as upper plate of ``(i-1,
    i)`` and lower plate of ``(i, i+1)``), so a straight via stack would
    otherwise have the same square micron deducted twice and its charge
    destroyed rather than moved. Hence ``deduction_regions`` holds
    *geometry*, one accumulator per ``(net, level)``, which
    :func:`collapse_deductions_um2` measures once every pair is folded in
    (PR #764 review); each *pair* still gets the full mutual-overlap area its
    plate model wants.

    **Recognised capacitors are not double-counted (issue #3021):**
    ``capacitor_top_regions`` maps each recognised ``CapacitorDevice``'s name
    to its top-plate marker region. For a pair of nets that are the two plate
    nets of a device of that class (read off ``circuit``'s devices), the part
    of the plate overlap lying under that marker is cut from ``overlap``
    *before* it becomes coupling or a ground deduction: the device's own
    ``area_cap_f_um2`` already is the capacitance there. The masked area is
    simply never claimed by a partner, so this pass leaves it on both nets'
    ground term (:func:`compute_coupling` then removes a shielded landing);
    only the overlap outside the marker (unit gaps, plate margins) remains as
    parallel parasitic coupling. A pair that is not a capacitor's plate pair
    is never masked, even under the marker. ``None`` (the default) masks
    nothing, byte-identical to the pre-#3021 behaviour.

    Pairs are keyed by net id, never by name: two *distinct* nets can share
    one layout label and are still a real pair -- a capacitor between two
    distinct nodes (issue #9516) -- so only a net's overlap with *itself*
    is skipped, as above.

    Returns ``(deduction_regions, coupling_ff, coupling_levels)``:
    ``coupling_ff[pair_key]`` / ``coupling_levels[pair_key]`` are one
    unordered net pair's accumulated coupling capacitance and contributing
    ``[lower, upper]`` level-index pairs. ``metal_regions[i][net]`` is a
    measured net's raw region on level ``i`` and ``net_ids`` its cluster id
    (``Net.cluster_id``, :func:`klayout_tools.extract_parasitics`'s
    ``net_id``), so the nested pair loops never re-derive it."""
    capacitor_masks = capacitor_plate_masks(circuit, capacitor_top_regions)
    deduction_regions: dict[tuple[kdb.Net, int], kdb.Region] = {}
    coupling_ff: dict[tuple[int, int], float] = {}
    coupling_levels: dict[tuple[int, int], set[tuple[int, int]]] = {}
    num_metals = len(parasitics_deck.metals)
    overlaps = parasitics_deck.metal_overlaps
    levels: list[tuple[int, float]] = []
    for i in range(num_metals - 1):
        coef = overlaps[i] if i < len(overlaps) else None
        if coef is not None and metal_regions[i] and metal_regions[i + 1]:
            levels.append((i, coef))
    # One count across the level pairs, so it never restarts within the phase.
    total = sum(len(metal_regions[i]) for i, _coef in levels)
    tick = phase_counter("vertical_coupling", total, unit="net-levels")
    with detailed():  # no item outlives the pass on the heartbeat
        for i, coef in levels:
            _accumulate_level_pair(
                i,
                coef,
                metal_regions[i],
                metal_regions[i + 1],
                net_ids,
                capacitor_masks,
                dbu,
                deduction_regions,
                coupling_ff,
                coupling_levels,
                tick,
            )
    return deduction_regions, coupling_ff, coupling_levels


def _lateral_facing_length_um(
    net_a: kdb.Net,
    region_a: kdb.Region,
    net_b: kdb.Net,
    region_b: kdb.Region,
    halo_bbox: kdb.Box,
    lookback_dbu: int,
    dbu: float,
    *,
    first_side_only: bool = False,
) -> float | None:
    """The facing-edge length in micrometres between two same-level regions
    within ``lookback_dbu`` of each other (``halo_bbox`` is ``region_a``'s
    bounding box already enlarged by it), or ``None`` when the pair is
    excluded (the same net -- the vertical pass's own edge case; two nets
    sharing a label are a genuine pair, issue #9516) or faces nothing.

    The length is the mean of each region's own facing length: unequal edges
    give the two sides different lengths, and which same-layer net is
    ``net_a`` follows extraction order (issue #12311). ``first_side_only``
    measures ``region_a``'s alone, for the cross-layer rows, whose operand
    order is fixed by their roles."""
    if net_a is net_b:
        # Same edge case the vertical pass excludes (a via
        # stack tying one net's own geometry together is
        # ordinary connectivity, not coupling).
        return None
    if not halo_bbox.overlaps(region_b.bbox()):
        return None
    length = region_a.separation_check(region_b, lookback_dbu).first_edges().length()
    if not first_side_only:
        # A second check, not the first one's `second_edges`: KLayout's
        # shielding is not symmetric under an operand swap.
        reverse = region_b.separation_check(region_a, lookback_dbu)
        length += reverse.first_edges().length()
    facing_length_um = length * dbu / (1 if first_side_only else 2)
    if facing_length_um <= 0.0:
        return None
    return facing_length_um


def _accumulate_lateral_level(
    i: int,
    coef: float,
    lookback_um: float,
    level_nets: dict[kdb.Net, kdb.Region],
    net_ids: Mapping[kdb.Net, int],
    net_names: Mapping[kdb.Net, str],
    critical_nets: frozenset[str],
    dbu: float,
    lateral_coupling_ff: dict[tuple[int, int], float],
    lateral_coupling_levels: dict[tuple[int, int], set[int]],
) -> None:
    """Fold every qualifying same-layer net pair of metal level ``i``
    (``coef`` its ``metal_sidewalls[i]``, ``lookback_um`` its
    ``metal_sidewall_lookback_um[i]``) into the two accumulators
    :func:`compute_lateral_coupling` owns."""
    if len(level_nets) < 2:
        return
    lookback_dbu = max(1, round(lookback_um / dbu))
    items = [
        (net, net_ids[net], net_names[net], region)
        for net, region in level_nets.items()
    ]
    for a_index, (net_a, id_a, name_a, region_a) in enumerate(items):
        # `critical_nets` is caller-supplied (`--critical-net`), so it
        # names nets using the same escaped spelling `extract_parasitics`
        # reports everywhere else (issue #1162) -- `name_a`/`name_b`
        # themselves stay in the unescaped identity namespace (see
        # `_net_identity_name`'s docstring), so the membership check
        # re-escapes just for this comparison.
        a_is_critical = spice_safe_net_name(name_a) in critical_nets
        halo_bbox = region_a.bbox().enlarged(lookback_dbu)
        for net_b, id_b, name_b, region_b in items[a_index + 1 :]:
            if not (a_is_critical or spice_safe_net_name(name_b) in critical_nets):
                continue
            facing_length_um = _lateral_facing_length_um(
                net_a, region_a, net_b, region_b, halo_bbox, lookback_dbu, dbu
            )
            if facing_length_um is None:
                continue
            key = _net_pair_key(id_a, id_b)
            lateral_coupling_ff[key] = (
                lateral_coupling_ff.get(key, 0.0) + facing_length_um * coef
            )
            lateral_coupling_levels.setdefault(key, set()).add(i)


def compute_lateral_coupling(
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    net_ids: Mapping[kdb.Net, int],
    net_names: Mapping[kdb.Net, str],
    parasitics_deck: ParasiticsDeck,
    dbu: float,
    critical_nets: frozenset[str] | None,
) -> tuple[dict[tuple[int, int], float], dict[tuple[int, int], set[int]]]:
    """The lateral (same-layer, sidewall) coupling pass, for critical nets
    only (issue #976, Epic #709 Phase 2a): unlike the vertical-overlap
    pass, which is unconditional across the whole layout, this pass only ever
    considers a same-layer net pair where at least one side's name is in
    ``critical_nets`` -- ``None``/empty (the default) skips it entirely,
    byte-identical to the pre-#976 behaviour. This restriction is
    deliberate, not a shortcut of convenience: a full-layout lateral pass is
    the roadmap's own "medium cost" Stage 2b (a real neighbour-search cost
    across every same-layer pair on a routed block, not the zero-halo
    ``Region & Region`` boolean vertical overlap uses -- see the roadmap's
    Stage 2b cost estimate). Scoping the search to
    a caller-declared "nets that matter" set (Epic #709 Phase 2's own
    framing: high-impedance nodes, a SAR ADC's CDAC top plate, a PLL loop
    filter) keeps this increment's cost bounded to exactly the nets a caller
    cares about while still closing the gap ``PARASITIC_MODEL_SCOPE["coupling"]``
    names.

    For each metal level ``i`` with a curated
    ``parasitics_deck.metal_sidewalls[i]`` coefficient and
    ``parasitics_deck.metal_sidewall_lookback_um[i]`` lookback distance, and
    each qualifying pair of *distinct* nets with geometry on that level,
    ``net_a``'s region and ``net_b``'s region are checked with KLayout's own
    ``Region.separation_check`` at that lookback distance, once each way; the
    mean of the two nets' summed facing-edge lengths
    (``EdgePairs.first_edges().length()``) becomes a coupling capacitance
    between the two nets (``facing_length_um
    * metal_sidewalls[i]``). Unlike the vertical pass, **this charge is not
    deducted from either net's substrate fringe term** -- a known
    simplification (magic's own fringe-shielding model needs its
    ``defaultsidewall`` second parameter's semantics resolved first, an
    explicitly open question -- see ``metal_sidewall_lookback_um``'s
    docstring), flagged here rather than silently assumed away. Same-net
    pairs are skipped for the identical reason the vertical pass skips them;
    two nets sharing one layout label are a genuine pair (issue #9516).

    Returns ``(lateral_coupling_ff, lateral_coupling_levels)``: each
    unordered net pair's capacitance and contributing level indices."""
    lateral_coupling_ff: dict[tuple[int, int], float] = {}
    lateral_coupling_levels: dict[tuple[int, int], set[int]] = {}
    if not critical_nets:
        return lateral_coupling_ff, lateral_coupling_levels
    for i in range(len(parasitics_deck.metals)):
        coef = (
            parasitics_deck.metal_sidewalls[i]
            if i < len(parasitics_deck.metal_sidewalls)
            else None
        )
        lookback_um = (
            parasitics_deck.metal_sidewall_lookback_um[i]
            if i < len(parasitics_deck.metal_sidewall_lookback_um)
            else None
        )
        if coef is None or not lookback_um or lookback_um <= 0.0:
            continue
        _accumulate_lateral_level(
            i,
            coef,
            lookback_um,
            metal_regions[i],
            net_ids,
            net_names,
            critical_nets,
            dbu,
            lateral_coupling_ff,
            lateral_coupling_levels,
        )
    return lateral_coupling_ff, lateral_coupling_levels


def collapse_deductions_um2(
    deduction_regions: dict[tuple[kdb.Net, int], kdb.Region], dbu: float
) -> dict[tuple[kdb.Net, int], float]:
    """Collapse each ``(net, level)`` deduction accumulator to a single
    non-overlapping area in square micrometres, once every contributing
    partner has been folded in."""
    return {
        ded_key: region.merged().area() * dbu * dbu
        for ded_key, region in deduction_regions.items()
    }


def merge_coupled_pairs(
    coupling_ff: dict[tuple[int, int], float],
    coupling_levels: dict[tuple[int, int], set[tuple[int, int]]],
    lateral_coupling_ff: dict[tuple[int, int], float],
    lateral_coupling_levels: dict[tuple[int, int], set[int]],
    names_by_id: Mapping[int, str],
) -> list[dict[str, Any]]:
    """The coupled-pair list ``_compute_parasitics`` returns, sorted by
    ``(net_a, net_b, net_a_id, net_b_id)``: ``{"net_a", "net_b",
    "net_a_id", "net_b_id", "capacitance_ff", "levels", "lateral_levels"}``
    for every distinct net pair with a positive total.

    One entry per pair, vertical and lateral contributions merged (issue
    #976) -- `_inject_parasitics`'s "one two-terminal `C` card per pair"
    invariant (its own docstring) must hold regardless of how many
    geometry passes fed a given pair, so a pair present in both
    `coupling_ff` (vertical) and `lateral_coupling_ff` (lateral) gets one
    combined entry, not two that would mint two devices under the same
    instance name.

    A pair is its two nets' cluster ids, so two distinct nets sharing one
    label are two entries (issue #9516); ``net_a``/``net_b`` stay ordered by
    name, the ids as the tiebreak, so a layout without a repeated label
    lists exactly what the name-keyed model did."""
    coupled_pairs: list[dict[str, Any]] = []
    for key in set(coupling_ff) | set(lateral_coupling_ff):
        id_a, id_b = key
        name_a, name_b = names_by_id[id_a], names_by_id[id_b]
        if name_a > name_b:
            id_a, id_b, name_a, name_b = id_b, id_a, name_b, name_a
        total_ff = coupling_ff.get(key, 0.0) + lateral_coupling_ff.get(key, 0.0)
        if total_ff <= 0.0:
            continue
        levels_sorted = sorted(coupling_levels.get(key, ()))
        lateral_levels_sorted = sorted(lateral_coupling_levels.get(key, ()))
        coupled_pairs.append(
            {
                "net_a": name_a,
                "net_b": name_b,
                "net_a_id": id_a,
                "net_b_id": id_b,
                "capacitance_ff": round(total_ff, 6),
                "levels": [[lo, hi] for lo, hi in levels_sorted],
                "lateral_levels": list(lateral_levels_sorted),
            }
        )
    coupled_pairs.sort(key=itemgetter("net_a", "net_b", "net_a_id", "net_b_id"))
    return coupled_pairs


def compute_coupling(
    circuit: kdb.Circuit,
    parasitics_deck: ParasiticsDeck,
    dbu: float,
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    net_names: Mapping[kdb.Net, str],
    *,
    net_ids: Mapping[kdb.Net, int],
    critical_nets: frozenset[str] | None = None,
    capacitor_top_regions: dict[str, kdb.Region] | None = None,
    deck: ExtractionDeck | None = None,
    extra_deductions: Mapping[tuple[kdb.Net, int], kdb.Region] | None = None,
) -> tuple[dict[tuple[kdb.Net, int], float], list[dict[str, Any]]]:
    """Return the area to deduct per (net, level) and the net-ID keyed pairs.
    Deductions include shielded capacitor landings and poly overlap from
    ``extra_deductions``. Only the lateral pass is scoped by ``critical_nets``."""
    deduction_regions, coupling_ff, coupling_levels = compute_vertical_coupling(
        metal_regions, net_ids, parasitics_deck, dbu, circuit, capacitor_top_regions
    )
    phase("shielded_landings")
    add_shielded_landing_deductions(
        deduction_regions, circuit, deck, capacitor_top_regions, metal_regions, net_ids
    )
    import klayout.db as kdb

    for ded_key, region in (extra_deductions or {}).items():
        deduction_regions.setdefault(ded_key, kdb.Region()).insert(region)
    phase("lateral_coupling")
    lateral_coupling_ff, lateral_coupling_levels = compute_lateral_coupling(
        metal_regions, net_ids, net_names, parasitics_deck, dbu, critical_nets
    )
    phase("coupling_merge")
    names_by_id = {net_ids[net]: name for net, name in net_names.items()}
    return (
        collapse_deductions_um2(deduction_regions, dbu),
        merge_coupled_pairs(
            coupling_ff,
            coupling_levels,
            lateral_coupling_ff,
            lateral_coupling_levels,
            names_by_id,
        ),
    )
