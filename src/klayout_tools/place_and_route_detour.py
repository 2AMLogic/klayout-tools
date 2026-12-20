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


def global_route_lines(
    report_path: str,
    critical_nets: int | None,
    iterations: int | None,
    allow_congestion: bool,
) -> list[str]:
    flags = ""
    if critical_nets:
        flags += f" -critical_nets_percentage {critical_nets}"
    if iterations is not None:
        flags += f" -congestion_iterations {iterations}"
    if allow_congestion:
        flags += " -allow_congestion"
    # Inline the helpers: the OpenROAD container sees the generated script,
    # and the stage hash covers the exact validation code used on resume.
    report = tcl_literal(report_path)
    helpers = Path(__file__).with_suffix(".tcl").read_text(encoding="utf-8")
    return [
        helpers,
        "if {[info exists klt_detour_dir]} {",
        f"  klt_detour $klt_detour_dir{flags}",
        "} else {",
        "klt_primary_route {",
        f"global_route -verbose -congestion_report_file {report}{flags}",
        "}",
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
    report_path: str | None,
    threads: int,
    engine_logs: list[dict[str, Any]],
    repo_root: RepoRoot,
) -> OpenRoadResult:
    invoke = partial(
        run_openroad,
        error_cls=PlaceAndRouteError,
        threads=threads,
        engine_logs=engine_logs,
        repo_root=repo_root,
    )
    primary = invoke(script_path, metrics_path)
    if (
        primary.returncode == 0
        or report_path is None
        or "KLT_RETRY_BLOCKED_GCELL" not in primary.stdout.splitlines()
    ):
        return primary
    script = Path(script_path)
    with TemporaryDirectory(dir=script.parent, prefix="gcell-detour-") as directory:
        retry = script.with_name(script.stem + "_detour.tcl")
        write_script(
            str(retry),
            [
                f"set klt_detour_dir {tcl_literal(directory)}",
                "file mkdir $klt_detour_dir",
                "file delete [file join $klt_detour_dir congestion.rpt]",
                script.read_text(encoding="utf-8"),
            ],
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
            return primary
        os.replace(Path(directory) / "congestion.rpt", report_path)
        if os.path.exists(metrics):
            copyfile(metrics, metrics_path)
        else:
            Path(metrics_path).unlink(missing_ok=True)
        return candidate


def detour_congestion(stdout: str, routed_net_count: int | None) -> dict[str, Any]:
    # Both the CUGR marker check and the FastRoute capacity check passed.
    # CUGR reports fractional resources and via demand. Only its usage
    # percentages are directly comparable to the FastRoute layer table.
    after_header = stdout.partition("GRT-0130] CUGR congestion report:")[2]
    table = after_header.partition("[INFO")[0]
    number = r"\d+(?:\.\d+)?"
    rows = re.findall(
        rf"^(\S+)[ \t]+(?:[HV][ \t]+)?(?:{number}[ \t]+){{4}}({number})[ \t]*$",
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
