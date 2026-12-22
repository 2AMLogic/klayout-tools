"""Text rendering of the ``klt sim --dry-run`` report.

Split out of :mod:`klayout_tools.cli.sim_cmd` (at its size ceiling) when the
report-level ``diagnostics[]`` (issue #10314's ``model_option_excluded``;
already there for the bin-range, save-mode and supply near-miss warnings)
gained a text line -- the JSON carried them, the courtesy rendering did not.
"""

from __future__ import annotations

from typing import Any

from ..sim_batch_plan import print_dry_run_plan_line


def print_dry_run_text(report: dict[str, Any]) -> None:
    print(
        f"klt sim --dry-run: valid ({report['unit_count']} unit(s), "
        f"engine={report['engine']}, backend={report['backend']})"
    )
    for unit in report["units"]:
        seeds = "".join(
            f" {key}={unit[key]}"
            for key in ("rndseed", "process_seed", "mismatch_seed")
            if key in unit
        )
        print(f"  {unit.get('corner_id') or unit['id']}{seeds}")
    for staged in report["staged_files"]:
        print(f"  stage: {staged['name']} ({staged['kind']})")
    print_dry_run_plan_line(report)
    for warning in report["warnings"]:
        print(f"  warning: {warning}")
    for diagnostic in report.get("diagnostics", []):
        print(
            f"  diagnostic: {diagnostic['severity']} {diagnostic['code']}"
            f" - {diagnostic['message']}"
        )
