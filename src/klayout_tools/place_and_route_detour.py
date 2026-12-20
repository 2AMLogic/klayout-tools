"""One checked CUGR retry after FastRoute reports a fully blocked edge."""

from __future__ import annotations

import os
import re
from functools import partial
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Any

from ._artifact_envelope import RepoRoot
from ._openroad_engine import OpenRoadResult, run_openroad
from ._openroad_io import write_script
from ._tcl import tcl_literal
from .place_and_route_base import PlaceAndRouteError


def detour_lines(primary_call: str, flags: str) -> list[str]:
    # Inline the helpers: the OpenROAD container sees the generated script,
    # and the stage hash covers the exact validation code used on resume.
    helpers = Path(__file__).with_suffix(".tcl").read_text(encoding="utf-8")
    return [
        *helpers.splitlines(),
        "if {[info exists klt_detour_dir]} {",
        f"  set klt_detour_flags [list{flags}]",
        "  klt_detour $klt_detour_dir {*}$klt_detour_flags",
        "} else {",
        "klt_primary_route {",
        primary_call + flags,
        "}",
        "}",
    ]


def reroute_detour_lines() -> list[str]:
    # Incremental antenna rerouting reports only integer overflow on the
    # pinned engine. Run CUGR on the repaired placement to check fractional
    # overflow on the guides the next detailed-route pass will use.
    return [
        "if {[info exists klt_detour_dir]} {",
        "  klt_route_detour $klt_detour_dir {*}$klt_detour_flags",
        "}",
    ]


def finish_detour_lines(antenna_passes: int) -> list[str]:
    return [
        "if {[info exists klt_detour_dir]} {",
        f"  klt_finish_detour $klt_detour_dir {int(antenna_passes > 0)}",
        "}",
    ]


def run_stage(
    script_path: str,
    metrics_path: str,
    *,
    script_lines: list[str],
    report_path: str | None,
    threads: int,
    timeout_s: float | None,
    engine_logs: list[dict[str, Any]],
    repo_root: RepoRoot,
) -> tuple[OpenRoadResult, str, list[str]]:
    """Return the engine result and its script for line-number diagnostics."""
    invoke = partial(
        run_openroad,
        error_cls=PlaceAndRouteError,
        threads=threads,
        timeout_s=timeout_s,
        engine_logs=engine_logs,
        repo_root=repo_root,
    )
    primary = invoke(script_path, metrics_path)
    if (
        primary.returncode == 0
        or report_path is None
        or "KLT_RETRY_BLOCKED_GCELL" not in primary.stdout.splitlines()
    ):
        return primary, script_path, script_lines
    script = Path(script_path)
    with TemporaryDirectory(dir=script.parent, prefix="gcell-detour-") as directory:
        retry = script.with_name(script.stem + "_detour.tcl")
        retry_lines = [
            f"set klt_detour_dir {tcl_literal(directory)}",
            "file mkdir $klt_detour_dir",
            "file delete [file join $klt_detour_dir congestion.rpt]",
            *script_lines,
        ]
        write_script(
            str(retry),
            retry_lines,
            label="global-route detour",
            error_cls=PlaceAndRouteError,
        )
        # Keep the original report and metrics until the candidate proves it
        # avoided every blocked edge. A failed probe retains both engine logs.
        metrics = str(retry.with_suffix(".metrics.json"))
        Path(metrics).unlink(missing_ok=True)
        candidate = invoke(str(retry), metrics)
        status = candidate.stdout.splitlines()
        if (
            (candidate.returncode == 0 and "KLT_VERIFIED_GCELL_DETOUR" not in status)
            or "KLT_CHECKED_GCELL_DETOUR" not in status
            or "KLT_REJECTED_GCELL_DETOUR" in status
        ):
            return primary, script_path, script_lines
        os.replace(Path(directory) / "congestion.rpt", report_path)
        if os.path.exists(metrics):
            copyfile(metrics, metrics_path)
        else:
            Path(metrics_path).unlink(missing_ok=True)
        return candidate, str(retry), retry_lines


def detour_congestion(stdout: str, routed_net_count: int | None) -> dict[str, Any]:
    # Both the CUGR marker check and the FastRoute capacity check passed.
    # CUGR reports fractional resources and via demand. Only its usage
    # percentages are directly comparable to the FastRoute layer table.
    after_header = stdout.rpartition("GRT-0130] CUGR congestion report:")[2]
    table = after_header.partition("[INFO")[0]
    number = r"\d+(?:\.\d+)?"
    rows = re.findall(
        rf"^(\S+)[ \t]+(?:[HV][ \t]+)?(?:{number}[ \t]+){{4}}({number})"
        rf"(?:(?:[ \t]+{number}){{3}})?[ \t]*$",
        table,
        re.MULTILINE,
    )
    usages = {layer: float(usage) for layer, usage in rows}
    total = usages.pop("Total", None)
    return {
        "total_overflow": 0,
        "max_horizontal_overflow": 0,
        "max_vertical_overflow": 0,
        "usage_pct": total,
        "max_layer_usage_pct": max(usages.values(), default=None),
        "overflow_per_layer": None,
        "routed_net_count": routed_net_count,
    }
