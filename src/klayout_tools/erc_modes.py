"""Which halves of the ``klt erc`` report a run computes.

``--findings-only`` (issue #2219) keeps the connectivity findings and skips the
antenna accumulation. ``--antenna-only`` (issue #12120) is its mirror: it grades
the antenna half and runs no connectivity rule, so no tie extraction, substrate
pass or net-connectivity findings. This module holds the rules for combining the
mode options, what the findings half is handed under each mode, and the
``erc_coverage`` block of a run that skipped that half.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from .coverage import REASON_ANTENNA_ONLY, build_check_coverage, work_id
from .erc_disclosure import _disclosed_undeclared_classes, _ties_disclosure_reason
from .erc_spec import ErcError
from .erc_substrate import (
    NO_TIES_MISSING,
    SUBSTRATE_WORK_ID,
    SubstrateOutcome,
    substrate_coverage_work,
)

#: ``erc_coverage.inapplicable[].reason`` (issue #3745) for a ``nets[]`` entry
#: declared ``extractor_global``: named by the extractor, not label text, so
#: ``erc.net_connectivity`` cannot resolve it. Additive; leaves
#: ``erc_status`` untouched like every other ``inapplicable`` entry.
REASON_EXTRACTOR_GLOBAL_NET = "extractor_global_net"


def check_report_modes(
    *, findings_only: bool, antenna_only: bool, compact: bool, pdk: str | None
) -> None:
    """Raise :class:`ErcError` for a contradictory set of report-mode options."""
    if antenna_only and findings_only:
        raise ErcError(
            "--antenna-only and --findings-only each skip the half of the report "
            "the other keeps, so together they would check nothing -- pass one "
            "of them, or neither for a full run"
        )
    if compact and not findings_only:
        raise ErcError(
            "--compact summarises the per-gate antenna scaffolding a "
            "--findings-only run leaves null; without --findings-only that "
            "scaffolding carries real verdicts, so pass --compact together "
            "with --findings-only"
        )
    if findings_only and pdk is not None:
        raise ErcError(
            "--findings-only skips the per-gate antenna accumulation "
            f"entirely, so --pdk {pdk!r} would have nothing to grade -- "
            "pass --findings-only for the erc_findings-only read, or --pdk "
            "for the antenna verdict, but not both"
        )


class FindingsInputs(NamedTuple):
    """What the ``erc_findings`` half of a run is handed to grade."""

    floating: list[tuple[dict[str, Any], Any, bool]]
    floating_allowed: list[dict[str, Any]]
    ties: list[dict[str, Any]]
    keepouts: list[Any] | None
    rail_bindings: dict[str, str]


def findings_inputs(antenna_only: bool, declared: FindingsInputs) -> FindingsInputs:
    """``declared``, or nothing at all under ``antenna_only``. The net rules are
    the one step the caller skips outright: handed no nets, they would still
    open their progress stage."""
    return FindingsInputs([], [], [], None, {}) if antenna_only else declared


def net_connectivity_work(
    nets_decl: list[dict[str, Any]],
) -> tuple[list[str], list[dict[str, str]]]:
    """Split declared nets into ``erc.net_connectivity`` checked ids and
    inapplicable entries (issue #3745).

    An `extractor_global` net is never label-resolved, so
    `erc.net_connectivity` cannot grade it: disclosed as inapplicable
    (never silent). Like every other inapplicable entry it leaves
    `erc_status` alone -- it is work this run was told it cannot do, not
    requested work that failed to run.
    """
    checked: list[str] = []
    inapplicable: list[dict[str, str]] = []
    for decl in nets_decl:
        identity = work_id("erc.net_connectivity", decl["name"])
        if decl["extractor_global"]:
            inapplicable.append({"id": identity, "reason": REASON_EXTRACTOR_GLOBAL_NET})
        else:
            checked.append(identity)
    return checked, inapplicable


def antenna_only_coverage(
    *,
    gate_count: int,
    nets_decl: list[dict[str, Any]],
    ties: list[dict[str, Any]],
    ties_disclosure: dict[str, Any] | None,
    keepouts: list[Any] | None,
    rail_bindings: dict[str, str],
    undeclared_stream_layers: list[str],
) -> dict[str, Any]:
    """``erc_coverage`` for an ``antenna_only`` run: nothing is ``checked`` and
    the requested work is ``skipped`` for :data:`REASON_ANTENNA_ONLY`, so
    ``erc_status`` cannot read ``clean``. What a full run would report as
    ``inapplicable`` without looking at the layout (never declared, or
    disclosed as inexpressible) stays ``inapplicable``.

    Built from the declarations alone -- whether a tie is degenerate, or the
    substrate pass could have run, is only known from the skipped extraction."""
    net_ids, inapplicable = net_connectivity_work(nets_decl)
    tie_ids = [work_id("erc.missing_tie", tie["name"]) for tie in ties]
    if ties:
        tie_ids.append(SUBSTRATE_WORK_ID)
    skipped: list[dict[str, Any]] = [
        {"id": identity, "reason": REASON_ANTENNA_ONLY}
        for identity in net_ids + tie_ids
    ]
    # One unit per identity a full run would record: each keepout's selected
    # roles (one for a role-less entry, or for an empty list) and each bound row.
    keepout_units = (
        0
        if keepouts is None
        else sum(max(len(keepout.roles), 1) for keepout in keepouts) or 1
    )
    counted = (
        ("erc.floating_gate", gate_count),
        ("erc.role_keepout", keepout_units),
        ("erc.supply_domain", len(rail_bindings)),
    )
    skipped.extend(
        {"id": work_id(rule), "reason": REASON_ANTENNA_ONLY, "count": count}
        for rule, count in counted
        if count
    )
    if not nets_decl:
        inapplicable.append(
            {"id": work_id("erc.net_connectivity"), "reason": "no_nets_declared"}
        )
    tie_reason = _ties_disclosure_reason(ties_disclosure)
    inapplicable.extend(
        {"id": work_id("erc.missing_tie", name), "reason": tie_reason}
        for name in _disclosed_undeclared_classes(ties_disclosure)
    )
    if not ties:
        inapplicable.append({"id": work_id("erc.missing_tie"), "reason": tie_reason})
        no_ties = SubstrateOutcome(missing=[NO_TIES_MISSING])
        inapplicable.extend(substrate_coverage_work(no_ties, nets_decl)[2])
    return {
        "scope": "connectivity",
        **build_check_coverage(checked=[], skipped=skipped, inapplicable=inapplicable),
        "missing_tie_checked": False,
        "checked_by_assertion": [],
        "checked_by_well_assertion": [],
        "layers_in_stream_without_declaration": list(undeclared_stream_layers),
        "well_assertion_coverage": [],
        "well_selection_coverage": [],
        "tap_class_coverage": [],
    }
