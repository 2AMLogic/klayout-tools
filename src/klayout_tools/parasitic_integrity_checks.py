"""Per-net integrity checks for the emitted parasitic network."""

from __future__ import annotations

import math
from typing import Any, TypeVar

from .parasitic_integrity_record import (
    GROUND_OWNER,
    IntegrityNet,
    IntegrityResistor,
    ParasiticNetworkRecord,
)

_T = TypeVar("_T")


def _finite_or_none(value: float, digits: int | None = None) -> float | None:
    """Pass a finite ``value`` through (optionally rounded), collapsing any
    non-finite input to ``None`` -- the only shape a strict-JSON encoder
    accepts for "this number is garbage".
    """
    if not math.isfinite(value):
        return None
    if digits is not None:
        return round(value, digits)
    return value


def _cap_details(details: list[_T], max_items: int) -> tuple[list[_T], bool]:
    """Deterministically cap ``details`` at ``max_items`` entries, returning
    ``(capped, truncated)``. The caller keeps the full count separately."""
    return details[:max_items], len(details) > max_items


def _node_name(record: ParasiticNetworkRecord, uid: int) -> str:
    """The display name for ``uid``, or a placeholder when the uid is out
    of range (a malformed record) -- diagnostics name what they can and
    never crash on what they can't."""
    if 0 <= uid < len(record.nodes):
        return record.nodes[uid].name
    return f"<unknown uid {uid}>"


def _endpoints_known(record: ParasiticNetworkRecord, uid_a: int, uid_b: int) -> bool:
    """Whether both endpoint uids resolve to registered nodes. An element
    touching an unregistered uid is malformed bookkeeping; the resistor
    checks skip it (its endpoints cannot be named or owned) instead of
    crashing."""
    count = len(record.nodes)
    return 0 <= uid_a < count and 0 <= uid_b < count


def _check_open(
    record: ParasiticNetworkRecord, net: IntegrityNet, reps: dict[int, int]
) -> dict[str, Any]:
    """The per-net ``open`` block: union-find over the net's required
    terminals through its emitted segment resistors (``reps`` -- the net's
    connectivity, computed once per net).

    ``distributed`` nets, and ``reduced`` nets (issue #6899: terminals
    joined *only* by the emitted pair resistors, so connectivity is not
    true by construction), get the real check. ``lumped`` nets report
    ``not_applicable``: the star/Gamma-shunt topology hangs every terminal
    leg off the hub with its own dedicated resistor *by construction*, so
    the emitted model carries no measurable terminal-to-terminal evidence
    for a union-find to evaluate (a missing-leg bug there is out of this
    model's contract -- see ``docs/cli/extract.md``'s model-limits note).
    Zero required terminals cannot support the check either (nothing to
    connect); one required terminal is vacuously connected (``pass``).
    """
    if net.rc_model not in ("distributed", "reduced", "mesh"):
        return {
            "status": "not_applicable",
            "reason": "lumped model: terminal legs attach to the hub by "
            "construction; no distributed segments to check connectivity "
            "over",
            "disconnected_count": 0,
            "disconnected_terminals": [],
            "details_truncated": False,
        }
    if not net.required_terminal_uids:
        return {
            "status": "not_applicable",
            "reason": "no required terminals emitted for this net",
            "disconnected_count": 0,
            "disconnected_terminals": [],
            "details_truncated": False,
        }
    # `reps.get` (not `[...]`): a required terminal uid the connectivity
    # pass never resolved -- out of range, or not owned by this net, i.e. a
    # malformed record -- counts as disconnected rather than crashing.
    reps_by_uid = {uid: reps.get(uid) for uid in net.required_terminal_uids}
    reference = next(iter(reps_by_uid.values()))
    disconnected = [
        _node_name(record, uid) for uid, rep in reps_by_uid.items() if rep != reference
    ]
    if not disconnected:
        return {
            "status": "pass",
            "reason": None,
            "disconnected_count": 0,
            "disconnected_terminals": [],
            "details_truncated": False,
        }
    capped, truncated = _cap_details(disconnected, record.max_detail_items)
    return {
        "status": "open",
        "reason": "not all required terminals are connected through the "
        "emitted segment resistors",
        "disconnected_count": len(disconnected),
        "disconnected_terminals": capped,
        "details_truncated": truncated,
    }


def _check_islands(
    record: ParasiticNetworkRecord,
    net: IntegrityNet,
    uid_set: set[int],
    reps: dict[int, int],
) -> dict[str, Any]:
    """Floating islands: connected components of the net's DC graph that
    contain none of its required terminals.

    ``not_applicable`` when the net has no required terminals at all (the
    Gamma-shunt stub shape): with no main body to detach from, *every*
    component would be an island and the count would carry no finding
    value.
    """
    if not net.required_terminal_uids:
        return {
            "count": 0,
            "details": [],
            "details_truncated": False,
            "reason": "no required terminals: no main body for an island "
            "to be detached from",
        }
    terminal_reps = {reps.get(uid) for uid in net.required_terminal_uids}
    members: dict[int, list[str]] = {}
    for uid in uid_set:
        members.setdefault(reps[uid], []).append(record.nodes[uid].name)
    islands = sorted(
        (
            sorted(names)  # deterministic member order within one island
            for rep, names in members.items()
            if rep not in terminal_reps
        ),
        key=lambda names: names[0],  # deterministic island order
    )
    capped, truncated = _cap_details(
        [{"nodes": names} for names in islands], record.max_detail_items
    )
    return {
        "count": len(islands),
        "details": capped,
        "details_truncated": truncated,
        "reason": None,
    }


def _check_orphans(
    record: ParasiticNetworkRecord,
    uid_set: set[int],
    attached: set[int],
    net: IntegrityNet,
) -> dict[str, Any]:
    """Orphan nodes: nodes of the net's universe with no element attached
    at all. A node attached even only by a capacitor is a legitimate
    capacitor endpoint, not an orphan -- capacitors count as attachment
    here even though they establish no DC connectivity. ``attached`` is
    the record-wide set built when indexing the network.
    """
    orphans = sorted(
        record.nodes[uid].name
        for uid in uid_set
        if uid not in attached and not net.network_dropped
    )
    capped, truncated = _cap_details(
        [{"node": name} for name in orphans], record.max_detail_items
    )
    return {
        "count": len(orphans),
        "details": capped,
        "details_truncated": truncated,
        "reason": None,
    }


def _resistor_issues(resistor: IntegrityResistor) -> list[str]:
    """The malformed-value categories one resistor exhibits, checked before
    any graph arithmetic (a malformed value must diagnose, not crash):
    ``non_finite``, ``negative``, ``zero``, ``self_loop``. Sorted for a
    stable detail shape.
    """
    issues: list[str] = []
    if not math.isfinite(resistor.resistance_ohm):
        issues.append("non_finite")
    else:
        if resistor.resistance_ohm < 0.0:
            issues.append("negative")
        if resistor.resistance_ohm == 0.0:
            issues.append("zero")
    if resistor.node_a == resistor.node_b:
        issues.append("self_loop")
    return sorted(issues)


def _check_suspicious_resistors(
    record: ParasiticNetworkRecord, own_resistors: list[IntegrityResistor]
) -> dict[str, Any]:
    """Malformed resistors this net emitted: negative, zero, non-finite and
    self-loop values, diagnosed before graph arithmetic. Intentional
    substrate DC ties are excluded (a fixed ``1e12`` positive shunt is
    none of these anyway, but the exclusion is explicit). ``own_resistors``
    is the net's emitted resistors, in record order.
    """
    findings: list[dict[str, Any]] = []
    for r in own_resistors:
        if r.intentional_dc_tie:
            continue
        if not _endpoints_known(record, r.node_a, r.node_b):
            continue
        issues = _resistor_issues(r)
        if not issues:
            continue
        findings.append(
            {
                "device": r.name,
                "node_a": _node_name(record, r.node_a),
                "node_b": _node_name(record, r.node_b),
                "resistance_ohm": _finite_or_none(r.resistance_ohm, 6),
                "issues": issues,
            }
        )
    findings.sort(key=lambda f: f["device"])
    capped, truncated = _cap_details(findings, record.max_detail_items)
    return {
        "count": len(findings),
        "details": capped,
        "details_truncated": truncated,
        "reason": None,
    }


def _poly_dominance_reason(
    net: IntegrityNet, dead_end: float | None
) -> tuple[str, str]:
    """``(cause, reason)`` of a poly-dominated net: ``resistor_routing``
    on a net with no MOS gate leg (the poly is the net's own current path),
    ``gate_poly`` on one that also ties gates -- the reason then names what
    the emitted topology did with the poly, which is not always the star's
    correction."""
    if net.gate_terminal_count <= 0:
        return "resistor_routing", (
            "poly series R exceeds metal series R on a net with no MOS gate "
            "leg: the poly is this net's own routing, in every terminal's "
            "path (expected for a poly resistor's node)"
        )
    head = (
        "poly series R exceeds metal series R on a net with both MOS gate "
        "and non-gate legs; "
    )
    if net.rc_model == "distributed":
        return "gate_poly", head + (
            "the distributed ladder spreads the whole series total, poly "
            "included, along its segments -- no gate-poly correction is "
            "applied, so the poly is in series with every terminal"
        )
    if dead_end is None:
        return "gate_poly", head + (
            "no dead-end gate poly was measured. The star retained the full "
            "poly budget because connectivity for the split could not be "
            "established -- cross-check with --resistance-graph"
        )
    if dead_end > 0.0:
        return "gate_poly", head + (
            "the star kept the measured dead-end gate poly "
            "(poly_dead_end_ohm) off the non-gate legs; poly that joins "
            "non-gate ports stays on the backbone -- cross-check with "
            "--resistance-graph"
        )
    return "gate_poly", head + (
        "the analysis found no removable dead-end gate poly, so the star "
        "kept the full poly budget on the shared legs -- cross-check with "
        "--resistance-graph"
    )


def _check_poly_dominance(
    record: ParasiticNetworkRecord, net: IntegrityNet
) -> dict[str, Any]:
    """Poly dominating a net that has non-gate terminals (issue #9918): the
    net's poly series-R term exceeds its summed metal terms. The measured
    condition is reported whatever the emitted topology did with it, and
    ``cause`` says what it most likely is: ``resistor_routing`` when the net
    has no MOS gate leg (a poly resistor's node is poly-dominated by
    construction -- expected) and ``gate_poly`` when it also ties gates (a
    gate lead or stub in the series sum -- the possible error the star's gate
    split exists for). ``reason`` names the topology's treatment: the star's
    dead-end split, the ladder's plain conservation, or neither.

    ``status`` follows the cause: ``flagged`` for ``gate_poly`` -- a finding,
    counted in ``nets_with_findings`` -- and ``expected`` for
    ``resistor_routing``, which is reported and counted in
    ``poly_dominant_nets`` but is not a finding: a poly resistor's node is
    poly-dominated in every healthy extraction. ``pass`` is a net whose poly
    term does not exceed its metal term.
    ``not_applicable`` covers the nets the question does not concern, each
    with its reason: a ``reduced`` net (its legs come from the solved graph,
    not the lumped role sum), a net that emitted no leg resistor (``drop-r``,
    or no device terminal) and a net with no non-gate leg (every leg is a
    gate, so the poly term is each leg's own lead resistance). A non-finite
    role term is also ``not_applicable`` here; ``suspicious_resistors`` owns
    malformed values. ``non_gate_terminals`` is capped at
    ``max_detail_items`` while ``non_gate_terminal_count`` stays complete.
    ``poly_dead_end_ohm`` is the measured dead-end part of the poly term
    (``None``: not measured); only a lumped star applies it.
    """
    terminals = list(net.non_gate_terminals)
    capped, truncated = _cap_details(terminals, record.max_detail_items)
    poly = _finite_or_none(net.poly_resistance_ohm, 4)
    metal = _finite_or_none(net.metal_resistance_ohm, 4)
    dead_end = (
        None
        if net.poly_dead_end_ohm is None
        else _finite_or_none(net.poly_dead_end_ohm, 4)
    )
    block: dict[str, Any] = {
        "status": "not_applicable",
        "cause": None,
        "poly_resistance_ohm": poly,
        "metal_resistance_ohm": metal,
        "poly_dead_end_ohm": dead_end,
        "gate_terminal_count": net.gate_terminal_count,
        "non_gate_terminal_count": len(terminals),
        "non_gate_terminals": capped,
        "details_truncated": truncated,
        "reason": None,
    }
    if net.rc_model == "mesh":
        block["reason"] = "mesh resistors come directly from the conductor graph"
    elif net.rc_model == "reduced":
        block["reason"] = (
            "reduced network: the legs come from the solved resistance "
            "graph, not the lumped role sum"
        )
    elif not net.required_terminal_uids:
        block["reason"] = "no leg resistors emitted for this net"
    elif not terminals:
        block["reason"] = (
            "no non-gate leg: every leg is a MOS gate, so the poly term is "
            "each leg's own lead resistance"
        )
    elif poly is None or metal is None:
        block["reason"] = "poly or metal series term is not finite"
    elif poly > metal:
        block["cause"], block["reason"] = _poly_dominance_reason(net, dead_end)
        block["status"] = "flagged" if block["cause"] == "gate_poly" else "expected"
    else:
        block["status"] = "pass"
    return block


def _check_short_candidates(
    record: ParasiticNetworkRecord, own_resistors: list[IntegrityResistor]
) -> dict[str, Any]:
    """Cross-net short candidates: injected parasitic resistors (substrate
    DC ties excluded) whose endpoints resolve to different owners -- a
    different original net, or the shared ground -- at or below the
    record's threshold (inclusive).

    Owners, not display names, decide: two same-named nets stay distinct,
    and a within-net resistor clamped to the extractor minimum is never a
    candidate. Functional (drawn) devices are not in the record at all.
    Only this net's *own* resistors are attributed here; the same finding
    appears once, under the net that emitted it.
    """
    findings: list[dict[str, Any]] = []

    def owner_label(uid: int) -> int | str:
        owner = record.nodes[uid].owner_net_id
        return "ground" if owner is GROUND_OWNER else owner

    for r in own_resistors:
        if r.intentional_dc_tie:
            continue
        if not _endpoints_known(record, r.node_a, r.node_b):
            continue
        owner_a = record.nodes[r.node_a].owner_net_id
        owner_b = record.nodes[r.node_b].owner_net_id
        if owner_a == owner_b:
            continue
        if not (
            math.isfinite(r.resistance_ohm)
            and r.resistance_ohm <= record.short_threshold_ohm
        ):
            continue
        findings.append(
            {
                "device": r.name,
                "node_a": _node_name(record, r.node_a),
                "node_b": _node_name(record, r.node_b),
                "resistance_ohm": _finite_or_none(r.resistance_ohm, 6),
                "owner_a": owner_label(r.node_a),
                "owner_b": owner_label(r.node_b),
            }
        )
    findings.sort(key=lambda f: f["device"])
    capped, truncated = _cap_details(findings, record.max_detail_items)
    return {
        "count": len(findings),
        "details": capped,
        "details_truncated": truncated,
        "reason": None,
    }


def _check_capacitance(
    record: ParasiticNetworkRecord, net: IntegrityNet, ground_caps_ff: list[float]
) -> dict[str, Any]:
    """Ground-capacitance reconciliation: the net's declared total ground
    capacitance against the sum of its emitted ground-capacitor values,
    each capacitor counted exactly once. Coupling capacitance is kept
    separate and never enters this sum.

    ``pass`` requires ``|computed - declared| <= max(abs, rel * |declared|)``
    with the record's tolerances. ``mismatch`` fires when the emitted
    capacitors disagree with the declared total -- including when either
    side is non-finite (a NaN total can never satisfy the tolerance
    comparison, and its value serializes as ``null``). A replacement model
    that cannot be compared fairly reports ``not_applicable`` with its
    reason instead of a verdict. ``ground_caps_ff`` is the net's emitted
    ground-capacitor values, in record order.
    """
    computed_ff = math.fsum(ground_caps_ff)
    tolerance = {
        "absolute_ff": _finite_or_none(record.cap_tolerance_abs_ff, 12),
        "relative": _finite_or_none(record.cap_tolerance_rel, 12),
    }
    declared = net.declared_capacitance_ff
    if not net.capacitance_checkable:
        return {
            "status": "not_applicable",
            "declared_ff": _finite_or_none(declared, 6),
            "computed_ff": _finite_or_none(computed_ff, 6),
            "delta_ff": None,
            "reason": net.capacitance_reason,
            "tolerance": tolerance,
        }
    delta = computed_ff - declared
    relative_limit = (
        record.cap_tolerance_rel * abs(declared) if math.isfinite(declared) else 0.0
    )
    limit = max(record.cap_tolerance_abs_ff, relative_limit)
    ok = math.isfinite(delta) and math.isfinite(declared) and abs(delta) <= limit
    return {
        "status": "pass" if ok else "mismatch",
        "declared_ff": _finite_or_none(declared, 6),
        "computed_ff": _finite_or_none(computed_ff, 6),
        "delta_ff": _finite_or_none(delta, 9),
        "reason": None
        if ok
        else "emitted ground capacitance differs from the "
        "declared total beyond the documented tolerance",
        "tolerance": tolerance,
    }
