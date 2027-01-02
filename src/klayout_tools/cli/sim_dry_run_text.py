"""Text rendering of the ``klt sim --dry-run`` report.

Split out of :mod:`klayout_tools.cli.sim_cmd` (at its size ceiling) when the
report-level ``diagnostics[]`` (issue #10314's ``model_option_excluded``,
issue #11404's off-host refusal, and the bin-range, save-mode and supply
near-miss warnings) gained a text line.
Every string taken from the request or netlist is shown with its control
characters escaped (issue #10741).
"""

from __future__ import annotations

from typing import Any

from ..sim_batch_plan import print_dry_run_plan_line
from ._stdout_encoding import escaped
from .sim_measurement_text import print_diagnostic
from .sim_service_args import print_estimate_text
from .sim_unit_select_text import print_dry_run_unit_selection


def print_dry_run_text(report: dict[str, Any]) -> None:
    print(
        f"klt sim --dry-run: valid ({report['unit_count']} unit(s), "
        f"engine={report['engine']}, backend={report['backend']})"
    )
    print_dry_run_unit_selection(report)
    for unit in report["units"]:
        seeds = "".join(
            f" {key}={unit[key]}"
            for key in ("rndseed", "process_seed", "mismatch_seed")
            if key in unit
        )
        print(f"  {escaped(unit.get('corner_id') or unit['id'])}{seeds}")
    for staged in report["staged_files"]:
        print(_stage_row(staged, staged["kind"]))
    for item in report.get("staged_includes", ()):
        print(_stage_row(item, "include"))
    print_dry_run_plan_line(report)
    print_estimate_text(report)
    if report.get("request_sha256"):
        # The line `--job-status` prints for a job of this request (#12423).
        print(f"  request_sha256: {report['request_sha256']}")
    for warning in report["warnings"]:
        print(f"  warning: {escaped(warning)}")
    # Report-level findings, e.g. a request a real run would refuse (#11404).
    for diagnostic in report.get("diagnostics", ()):
        print_diagnostic(diagnostic, indent="  ")


def _stage_row(staged: dict[str, Any], kind: str) -> str:
    """One ``stage:`` row: the staged name and what the file is, plus -- where
    the dry run reports them (issue #11335) -- the client path it ships from
    and the sha256 of those bytes."""
    detail = kind
    if "source_path" in staged:
        detail += f" from {staged['source_path']}, sha256 {staged['sha256']}"
    return f"  stage: {escaped(staged['name'])} ({escaped(detail)})"
