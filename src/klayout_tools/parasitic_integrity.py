"""Per-net parasitic RC network integrity checker (issue #2764).

A small **pure** module: it consumes a fully resolved description of the
parasitic network ``klt extract --parasitics``/``klt pex`` emitted (nodes,
resistors, inductors, capacitors, per-net required terminals and declared
capacitance -- :class:`ParasiticNetworkRecord`) and returns the per-net
integrity diagnostics attached to the JSON report. It never touches klayout,
never repairs the network, and never changes any verdict -- the diagnostics
are additive status values an agent branches on
(``docs/cli/extract.md``'s "Parasitic network integrity" section).

**What this checks -- and what it cannot.** The checker validates the
*emitted RC model* (the ``R``/``C``/``L`` cards injection actually wrote and
the bookkeeping that produced them): opens in the distributed-ladder
connectivity, floating islands, orphan nodes, malformed resistor values,
cross-net short candidates, declared-vs-emitted ground capacitance, and --
the one check that reads the net's measured role terms rather than its
emitted cards -- gate poly dominating the series sum of a net that also has
non-gate terminals (issue #9918). It
cannot certify geometric opens or shorts -- a layout-level discontinuity the
extractor measured faithfully is a *good* model of a bad layout, and this
checker's ``pass`` says nothing about it.

**Node identity.** Nodes are opaque ``uid`` integers; each carries a display
``name`` (the netlist spelling) and an ``owner_net_id`` -- the
circuit-scoped identity (``Net.cluster_id``) of the original net the node
belongs to, or :data:`GROUND_OWNER` (``None``) for the shared
substrate/global ground. Two nets may share a display name (issue #765);
owners, not names, decide whether an edge is within-net or cross-net, so
same-named nets keep distinct identities.

**Connectivity model.** Resistors and inductors establish DC connectivity;
capacitors never do (an open at DC is not bridged by a coupling cap). A
legitimate capacitor endpoint therefore counts as *attached* for the
orphan-node check but bridges nothing for the open/island checks.

All numeric detail values pass through :func:`_finite_or_none`, so a
malformed input value (``NaN``/``±Inf``) is diagnosed, never propagated --
the emitted block serializes as strict finite JSON (no ``NaN``/``Infinity``
literals) even for non-finite input. Detail lists are deterministically
ordered and capped at :data:`MAX_DETAIL_ITEMS` entries with
``details_truncated`` set; the companion ``count`` fields always carry the
complete count.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._unionfind import UnionFind
from .parasitic_integrity_checks import (
    _check_capacitance,
    _check_islands,
    _check_open,
    _check_orphans,
    _check_poly_dominance,
    _check_short_candidates,
    _check_suspicious_resistors,
    _endpoints_known,
    _finite_or_none,
)
from .parasitic_integrity_record import CAP_TOLERANCE_ABS_FF as CAP_TOLERANCE_ABS_FF
from .parasitic_integrity_record import CAP_TOLERANCE_REL as CAP_TOLERANCE_REL
from .parasitic_integrity_record import (
    DEFAULT_SHORT_THRESHOLD_OHM as DEFAULT_SHORT_THRESHOLD_OHM,
)
from .parasitic_integrity_record import GROUND_OWNER as GROUND_OWNER
from .parasitic_integrity_record import MAX_DETAIL_ITEMS as MAX_DETAIL_ITEMS
from .parasitic_integrity_record import IntegrityCapacitor as IntegrityCapacitor
from .parasitic_integrity_record import IntegrityInductor as IntegrityInductor
from .parasitic_integrity_record import IntegrityNet as IntegrityNet
from .parasitic_integrity_record import IntegrityNode as IntegrityNode
from .parasitic_integrity_record import IntegrityRecordBuilder as IntegrityRecordBuilder
from .parasitic_integrity_record import IntegrityResistor as IntegrityResistor
from .parasitic_integrity_record import ParasiticNetworkRecord as ParasiticNetworkRecord


def _union_find_connectivity(
    uids: list[int], edges: list[tuple[int, int]]
) -> dict[int, int]:
    """Union-find over ``uids`` joined by undirected ``edges``; returns a
    ``uid -> representative`` map. Only endpoints listed in ``uids`` are
    tracked (an edge touching an unlisted uid is ignored -- callers pass
    the node set of one net, and edges are pre-filtered to it).
    """
    known = set(uids)
    groups = UnionFind(uids)
    for a, b in edges:
        if a in known and b in known:
            groups.union(a, b)
    return {uid: groups.find(uid) for uid in uids}


@dataclass
class _RecordIndex:
    """One-pass index over a :class:`ParasiticNetworkRecord`, so every
    per-net check reads only its own net's slice of the record.

    Built once per :func:`check_parasitic_network` call: without it every
    net rescanned every node and element (``O(nets x elements)`` -- seconds
    at a few thousand nets, on every ``--parasitics`` run). Each bucket
    preserves record order, so the per-net results are identical to the
    full-scan formulation they replace.
    """

    #: ``owner_net_id -> [uid, ...]`` in node-registration order.
    nodes_by_owner: dict[int | None, list[int]]
    #: ``owner_net_id -> [(node_a, node_b), ...]``: the DC-conducting
    #: elements (resistors minus substrate DC ties, then inductors) whose
    #: *both* endpoints that owner's node universe contains -- regardless
    #: of which net emitted the element.
    dc_edges_by_owner: dict[int | None, list[tuple[int, int]]]
    #: ``owner_net_id -> [resistor, ...]``: resistors by *emitting* net.
    resistors_by_owner: dict[int | None, list[IntegrityResistor]]
    #: ``owner_net_id -> [capacitance_ff, ...]``: ground caps by emitting net.
    ground_caps_by_owner: dict[int | None, list[float]]
    #: Every uid any R/L/C with two registered endpoints touches.
    attached: set[int]


def _bucket_dc_edge(
    edges_by_owner: dict[int | None, list[tuple[int, int]]],
    owners_by_uid: dict[int, list[int | None]],
    node_a: int,
    node_b: int,
) -> None:
    """File the DC edge ``(node_a, node_b)`` under every owner whose node
    universe contains *both* endpoints (exactly the nets whose
    connectivity it joins); an edge touching an unregistered uid, or
    spanning two owners, joins no net's graph."""
    owners_b = owners_by_uid.get(node_b, ())
    for owner in owners_by_uid.get(node_a, ()):
        if owner in owners_b:
            edges_by_owner.setdefault(owner, []).append((node_a, node_b))


def _mark_attached(
    attached: set[int], record: ParasiticNetworkRecord, node_a: int, node_b: int
) -> None:
    """Add both endpoints of one R/L/C to ``attached`` when both resolve to
    registered nodes (a malformed endpoint attaches nothing)."""
    if _endpoints_known(record, node_a, node_b):
        attached.add(node_a)
        attached.add(node_b)


def _index_record(record: ParasiticNetworkRecord) -> _RecordIndex:
    """Bucket ``record`` by owner in a single pass over each element list
    (see :class:`_RecordIndex`)."""
    nodes_by_owner: dict[int | None, list[int]] = {}
    # A malformed record may register one uid under several owners; keeping
    # every owner per uid keeps the per-owner set semantics exact.
    owners_by_uid: dict[int, list[int | None]] = {}
    for n in record.nodes:
        nodes_by_owner.setdefault(n.owner_net_id, []).append(n.uid)
        owners_by_uid.setdefault(n.uid, []).append(n.owner_net_id)

    dc_edges_by_owner: dict[int | None, list[tuple[int, int]]] = {}
    attached: set[int] = set()
    resistors_by_owner: dict[int | None, list[IntegrityResistor]] = {}
    for r in record.resistors:
        resistors_by_owner.setdefault(r.owner_net_id, []).append(r)
        if not r.intentional_dc_tie:
            _bucket_dc_edge(dc_edges_by_owner, owners_by_uid, r.node_a, r.node_b)
        _mark_attached(attached, record, r.node_a, r.node_b)
    for i in record.inductors:
        _bucket_dc_edge(dc_edges_by_owner, owners_by_uid, i.node_a, i.node_b)
        _mark_attached(attached, record, i.node_a, i.node_b)
    ground_caps_by_owner: dict[int | None, list[float]] = {}
    for c in record.capacitors:
        if c.kind == "ground":
            ground_caps_by_owner.setdefault(c.owner_net_id, []).append(c.capacitance_ff)
        _mark_attached(attached, record, c.node_a, c.node_b)
    return _RecordIndex(
        nodes_by_owner=nodes_by_owner,
        dc_edges_by_owner=dc_edges_by_owner,
        resistors_by_owner=resistors_by_owner,
        ground_caps_by_owner=ground_caps_by_owner,
        attached=attached,
    )


def _net_connectivity(
    index: _RecordIndex, net_id: int
) -> tuple[set[int], dict[int, int]]:
    """The node universe of original net ``net_id`` and its DC connectivity
    (union-find representatives) over the DC-conducting elements -- the
    record's resistors (substrate DC ties excluded) and inductors -- whose
    *both* endpoints the net owns. Capacitors establish no DC connectivity
    and join no edge here. Cross-net and net-to-ground elements correctly
    join no within-net edge: their other endpoint is not in the universe.
    Reads only ``net_id``'s buckets of the pre-built ``index``.
    """
    uids = index.nodes_by_owner.get(net_id, [])
    return set(uids), _union_find_connectivity(
        uids, index.dc_edges_by_owner.get(net_id, [])
    )


def check_parasitic_network(record: ParasiticNetworkRecord) -> dict[str, Any]:
    """Run every per-net integrity check over ``record`` and return the
    additive ``integrity`` block: the summary fields (threshold, tolerance,
    bounded-detail cap, aggregate counts) plus one entry per net in
    ``record.nets`` order (the wiring keeps that identical to
    ``parasitics.nets[]`` order).

    Never raises on malformed input values: every check diagnoses and
    moves on, and every emitted number passes through
    :func:`_finite_or_none`, so the block serializes as strict finite
    JSON even for non-finite input.

    Runs in ``O(nodes + elements)`` overall: the record is indexed by owner
    once (:func:`_index_record`) and each net's checks read only their own
    buckets.
    """
    index = _index_record(record)
    nets_report: list[dict[str, Any]] = []
    open_nets = 0
    island_components = 0
    orphan_nodes = 0
    suspicious_resistors = 0
    short_candidates = 0
    capacitance_mismatches = 0
    poly_dominant_nets = 0
    nets_with_findings = 0
    for net in record.nets:
        uid_set, reps = _net_connectivity(index, net.net_id)
        own_resistors = index.resistors_by_owner.get(net.net_id, [])
        open_block = _check_open(record, net, reps)
        islands_block = _check_islands(record, net, uid_set, reps)
        orphans_block = _check_orphans(record, uid_set, index.attached, net)
        suspicious_block = _check_suspicious_resistors(record, own_resistors)
        shorts_block = _check_short_candidates(record, own_resistors)
        capacitance_block = _check_capacitance(
            record, net, index.ground_caps_by_owner.get(net.net_id, [])
        )
        poly_block = _check_poly_dominance(record, net)
        findings = (
            open_block["status"] == "open"
            or islands_block["count"] > 0
            or orphans_block["count"] > 0
            or suspicious_block["count"] > 0
            or shorts_block["count"] > 0
            or capacitance_block["status"] == "mismatch"
            or poly_block["status"] == "flagged"
        )
        if findings:
            nets_with_findings += 1
        if open_block["status"] == "open":
            open_nets += 1
        island_components += islands_block["count"]
        orphan_nodes += orphans_block["count"]
        suspicious_resistors += suspicious_block["count"]
        short_candidates += shorts_block["count"]
        if capacitance_block["status"] == "mismatch":
            capacitance_mismatches += 1
        if poly_block["status"] in ("flagged", "expected"):
            poly_dominant_nets += 1
        nets_report.append(
            {
                "net": net.net,
                "net_id": net.net_id,
                "rc_model": net.rc_model,
                "open": open_block,
                "islands": islands_block,
                "orphan_nodes": orphans_block,
                "suspicious_resistors": suspicious_block,
                "short_candidates": shorts_block,
                "capacitance": capacitance_block,
                "poly_dominance": poly_block,
            }
        )
    return {
        "short_threshold_ohm": _finite_or_none(record.short_threshold_ohm, 6),
        "cap_tolerance": {
            "absolute_ff": _finite_or_none(record.cap_tolerance_abs_ff, 12),
            "relative": _finite_or_none(record.cap_tolerance_rel, 12),
        },
        "max_detail_items": record.max_detail_items,
        "nets_checked": len(record.nets),
        "nets_with_findings": nets_with_findings,
        "open_nets": open_nets,
        "island_components": island_components,
        "orphan_nodes": orphan_nodes,
        "suspicious_resistors": suspicious_resistors,
        "short_candidates": short_candidates,
        "capacitance_mismatches": capacitance_mismatches,
        "poly_dominant_nets": poly_dominant_nets,
        "nets": nets_report,
    }


def empty_integrity_summary(
    short_threshold_ohm: float = DEFAULT_SHORT_THRESHOLD_OHM,
    cap_tolerance_abs_ff: float = CAP_TOLERANCE_ABS_FF,
    cap_tolerance_rel: float = CAP_TOLERANCE_REL,
    max_detail_items: int = MAX_DETAIL_ITEMS,
) -> dict[str, Any]:
    """The summary half of :func:`check_parasitic_network`'s result for a
    run that injected no nets -- the zero-net branch of ``run_extract``
    still reports the block (schema stability), with every count at zero.

    Like the checked branch's summary (whose per-net entries
    ``_attach_network_integrity`` inlines onto ``parasitics.nets[]``), this
    carries no per-net list -- the summary is net-name-free, so rerun
    canonicalization has nothing to reorder."""
    return {
        "short_threshold_ohm": _finite_or_none(short_threshold_ohm, 6),
        "cap_tolerance": {
            "absolute_ff": _finite_or_none(cap_tolerance_abs_ff, 12),
            "relative": _finite_or_none(cap_tolerance_rel, 12),
        },
        "max_detail_items": max_detail_items,
        "nets_checked": 0,
        "nets_with_findings": 0,
        "open_nets": 0,
        "island_components": 0,
        "orphan_nodes": 0,
        "suspicious_resistors": 0,
        "short_candidates": 0,
        "capacitance_mismatches": 0,
        "poly_dominant_nets": 0,
    }
