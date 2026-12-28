"""Verify complete layer assignments against the plan's reference and curated deck."""

from __future__ import annotations

from typing import Any

from .drc import run_drc
from .gen import pdk_family
from .gen_compose_layer_suggest import ComposeTrial, verified_layer_route
from .lvs import run_lvs
from .verified_compaction import layout_verdict, lvs_reference


def retry_partial_route(
    request: dict[str, Any],
    baseline: dict[str, Any],
    request_dir: str | None,
    netlist: dict[str, Any],
    compose_trial: ComposeTrial,
) -> dict[str, Any]:
    """Keep the partial layout until a completed assignment passes both checks.

    The check is :func:`klayout_tools.verified_compaction.layout_verdict`
    through this module's own engine names, so a test can stand in for either.
    """
    deck = pdk_family(baseline["pdk"]["variant"])
    reference = lvs_reference(netlist, request_dir)

    def accepts(report: dict[str, Any]) -> bool:
        return layout_verdict(
            report["gds_path"], deck, reference, lvs=run_lvs, drc=run_drc
        ).ok

    return verified_layer_route(request, baseline, request_dir, compose_trial, accepts)
