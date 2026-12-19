"""Checked edge coverage and per-net electromigration verdicts."""

from __future__ import annotations

from typing import Any

from ._power_em_sections import EdgeKey, em_edge_verdicts
from .coverage import build_check_coverage, coverage_rollup, rollup_status, work_id


def _em_coverage(
    networks: list[dict[str, Any]], ir_drop_map: dict[str, Any] | None
) -> dict[str, Any]:
    """Track every extracted edge against its own solved current and limit."""
    currents = {
        (net["net"], island["island_id"], edge["id"]): edge["current_a"]
        for net in (ir_drop_map or {}).get("nets", [])
        for island in net["islands"]
        for edge in island["edges"]
    }
    checked = []
    skipped = []
    inapplicable = []
    for net in networks:
        for island in net["islands"]:
            for edge in island["edges"]:
                key = (net["net"], island["island_id"], edge["id"])
                identity = work_id("em", *key)
                if ir_drop_map is None:
                    inapplicable.append(
                        {"id": identity, "reason": "no_current_solve_requested"}
                    )
                elif edge["current_limit_a"] is None:
                    skipped.append({"id": identity, "reason": "missing_current_limit"})
                elif currents.get(key) is None:
                    skipped.append(
                        {"id": identity, "reason": "unavailable_branch_current"}
                    )
                else:
                    checked.append(identity)
    return {
        "scope": "electromigration",
        **build_check_coverage(
            checked=checked, skipped=skipped, inapplicable=inapplicable
        ),
    }


def _net_em_report(
    net_entry: dict[str, Any], verdicts: dict[EdgeKey, dict[str, Any] | None]
) -> dict[str, Any]:
    net_name = net_entry["net"]
    checked = 0
    unchecked = 0
    fail_count = 0
    failing_edges: list[dict[str, Any]] = []
    net_worst: dict[str, Any] | None = None

    for island in net_entry["islands"]:
        for edge in island["edges"]:
            verdict = verdicts[(net_name, island["island_id"], edge["id"])]
            if verdict is None:
                unchecked += 1
                continue
            checked += 1
            if verdict["status"] == "fail":
                fail_count += 1
                failing_edges.append(verdict)
            # The "worst case" is whichever checked edge sits closest
            # to (or furthest past) its own limit -- the smallest
            # margin, which is negative for a failing edge -- the same
            # "largest deviation wins" idea `_solve_ir_drop` already
            # uses for `worst_case_droop_mv`, just signed the other way
            # (margin shrinking is worse, not growing).
            if net_worst is None or verdict["margin_a"] < net_worst["margin_a"]:
                net_worst = verdict

    if checked == 0:
        status = "not_checked"
    elif fail_count:
        status = "fail"
    else:
        status = "pass"

    return {
        "net": net_name,
        "status": status,
        "checked_edge_count": checked,
        "unchecked_edge_count": unchecked,
        "fail_count": fail_count,
        "worst_case": net_worst,
        "failing_edges": failing_edges,
    }


def _compute_em_verdict(
    networks: list[dict[str, Any]],
    ir_drop_map: dict[str, Any] | None,
    coverage: dict[str, Any],
) -> dict[str, Any] | None:
    """The per-net EM (electromigration) current-density verdict (issue
    #846, Phase 1c): compare every solved edge's branch current
    (``ir_drop_map``'s per-segment currents, Phase 1b) against that edge's
    own ``current_limit_a`` (this module's Phase 1a extraction, scaled from
    the spec's per-layer ``current_limit_a_per_um``/``current_limit_a`` --
    see ``_build_island_network`` in :mod:`klayout_tools._power_network`),
    citing the exact limit and its
    ``current_limit_source`` for every edge it checks.

    ``None`` when there is nothing to check: either no IR-drop solve ran at
    all (no ``pads``/``current_model`` in the spec -- there are no branch
    currents to compare), matching how ``ir_drop_map`` itself is ``None``
    in that case. An edge with no declared ``current_limit_a`` (the spec's
    stackup/vias role set none) or no solved ``current_a`` (an unsolved
    island, or a zero-resistance short whose own current is not
    recoverable -- see ``ir_solver.py``) is counted in
    ``unchecked_edge_count``, never guessed at, the same "report, never
    guess" discipline ``_solve_ir_drop`` already applies to droop.

    A net's own ``status`` is ``"fail"`` if any of its checked edges
    exceeds its limit, ``"pass"`` if at least one edge was checked and none
    failed, or ``"not_checked"`` if the net had no edge with both a
    declared limit and a solved current (e.g. every edge on that net's
    stackup/via roles declared no ``current_limit_a_per_um``/
    ``current_limit_a`` at all). Per-net status is deliberately unaffected
    by this function's *overall* rollup below -- a net's own coverage is
    already fully expressed by its own ``checked_edge_count``/
    ``unchecked_edge_count`` pair, and #2109's common table is a
    whole-design decision, not a per-net one.

    The *overall* ``status`` (issue #1997, migrated onto the common
    ``coverage_rollup()``/``rollup_status()`` decision table by issue #2116)
    is derived from ``coverage`` -- the same versioned ``checked``/
    ``skipped``/``inapplicable`` edge identities :func:`_em_coverage` already
    tracks -- plus this function's own ``fail_count``, exactly the same rule
    every other coverage-adopting `klt` verb applies (``docs/coverage-
    contract.md``'s migration contract): a checked edge over its limit is
    ``"fail"`` regardless of coverage; with no failure, a nonempty edge skip
    list is ``"pass_partial"`` (never an unconditional ``"pass"``); known
    zero checked edges is ``"not_checked"``; and only a design where every
    edge that exists was actually compared against a limit is plain
    ``"pass"``.
    """
    if ir_drop_map is None:
        return None

    # `(net, island_id, edge_id)` -> that edge's checked verdict, or `None`
    # when it cannot be checked; the cross-section basis (issue #6449) lives
    # in `_power_em_sections`.
    verdicts = em_edge_verdicts(networks, ir_drop_map)

    net_reports: list[dict[str, Any]] = []
    overall_worst: dict[str, Any] | None = None
    overall_checked = 0
    overall_unchecked = 0
    overall_fail = 0

    for net_entry in ir_drop_map["nets"]:
        net_report = _net_em_report(net_entry, verdicts)
        net_reports.append(net_report)
        overall_checked += net_report["checked_edge_count"]
        overall_unchecked += net_report["unchecked_edge_count"]
        overall_fail += net_report["fail_count"]
        net_worst = net_report["worst_case"]
        if net_worst is not None and (
            overall_worst is None or net_worst["margin_a"] < overall_worst["margin_a"]
        ):
            overall_worst = net_worst

    # Overall rollup `status` (issue #1997, migrated onto the common
    # decision table by issue #2116): `coverage` already tracks every
    # extracted edge's `checked`/`skipped`/`inapplicable` identity
    # (`_em_coverage`, one-for-one with `overall_checked`/`overall_unchecked`
    # above), so `coverage_rollup()` reads the same eight-row table every
    # other coverage-adopting `klt` verb applies rather than re-deriving an
    # equivalent rule locally -- see `docs/coverage-contract.md`'s migration
    # contract. `failed=` is this function's own executed-check outcome
    # (`overall_fail > 0`, decided *before* coverage is consulted, so a real
    # EM violation is never masked by a coverage gap): `"fail"`/exit 3.
    # With no failure: known zero checked edges is `"not_checked"`/exit 4;
    # a nonempty edge skip list alongside successful checks is
    # `"pass_partial"`/exit 0 -- never an unconditional `"pass"` (the
    # operator's #1988 rule); and only a design where every edge that
    # exists was actually compared against a limit reaches plain `"pass"`.
    status = rollup_status(
        coverage_rollup({"coverage": coverage}, failed=bool(overall_fail)),
        success="pass",
    )

    return {
        "status": status,
        "checked_edge_count": overall_checked,
        "unchecked_edge_count": overall_unchecked,
        "fail_count": overall_fail,
        "worst_case": overall_worst,
        "nets": net_reports,
    }


def _em_overall_status(
    em_verdict: dict[str, Any] | None, coverage: dict[str, Any]
) -> str:
    """The report's top-level ``status`` (issue #2116): ``em_verdict``'s own
    common-rollup-derived status when a solve ran at all, or the same
    rollup applied directly to ``coverage`` when it did not.

    No solve at all (no ``pads``/``current_model``) leaves ``em_verdict``
    ``None`` -- every extracted edge's EM check is `inapplicable` (see
    ``_em_coverage``), which the common table classifies as known zero
    checked work (``coverage_rollup()``'s ``RESULT_ZERO`` row), reporting
    the fixed ``"not_checked"`` token -- matching the standalone
    ``"not_checked"`` this branch always reported before the shared rollup
    existed.
    """
    if em_verdict is not None:
        return em_verdict["status"]
    return rollup_status(coverage_rollup({"coverage": coverage}), success="pass")
