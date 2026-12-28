"""Verify complete layer assignments against the plan's reference and curated deck."""

from __future__ import annotations

import json
import os
from typing import Any

from ._paths import resolve_relative
from .drc import DrcError, run_drc
from .drc_unmodeled_families import only_unmodeled_families_skipped
from .gen import pdk_family
from .gen_compose_layer_suggest import ComposeTrial, verified_layer_route
from .lvs import LvsError, run_lvs


def retry_partial_route(
    request: dict[str, Any],
    baseline: dict[str, Any],
    request_dir: str | None,
    netlist: dict[str, Any],
    compose_trial: ComposeTrial,
) -> dict[str, Any]:
    """Keep the partial layout until a completed assignment passes both checks."""
    deck = pdk_family(baseline["pdk"]["variant"])
    reference = {
        key: value
        for key, value in netlist.items()
        if key != "path" and value is not None
    }
    reference["netlist"] = resolve_relative(netlist["path"], request_dir or os.getcwd())

    def accepts(report: dict[str, Any]) -> bool:
        layout = {"file": report["gds_path"], "deck": deck}
        try:
            comparison = run_lvs(json.dumps({"layout": layout, "reference": reference}))
            if comparison["status"] != "match":
                return False
            if comparison["body_verification"]["status"] == "unverified":
                return False
            drc = run_drc(report["gds_path"], deck)
        except (DrcError, LvsError):
            return False
        # Issue #10032: a thick-oxide or MiM device makes every curated run
        # of its layout `clean_partial` (the deck's unmodeled families), so
        # accept that verdict when nothing else was skipped -- the gap is the
        # deck's, not the candidate route's.
        return only_unmodeled_families_skipped(drc)

    return verified_layer_route(request, baseline, request_dir, compose_trial, accepts)
