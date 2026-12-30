"""``klt sim-replay`` command: grade seed replay between two ``klt sim`` reports.

Output goes through the shared envelope helpers in :mod:`.output`; see
``docs/cli/sim-replay.md``.

Exit codes:
    0 - every selected sample value agrees within tolerance (``"pass"``)
    1 - could not compare (unreadable or non-Monte-Carlo report, different or
        incomplete seed list, ngspice init settings known to differ, missing
        measurement, missing or bad tolerance)
    2 - usage error (argparse, or a malformed ``--measurement-tolerance``)
    3 - at least one difference is above tolerance (``"fail"``)
    4 - no difference above tolerance, but not every selected value could be
        compared (``"inconclusive"``)
"""

import argparse

from .. import env_provenance
from ..sim_replay import (
    STATUS_FAIL,
    STATUS_INCONCLUSIVE,
    SimReplayError,
    compare_replay,
)
from ._stdout_encoding import escaped
from .output import EXIT_USAGE_ERROR, emit_error, emit_success
from .sim_cmd import EXIT_CORNER_ERRORED, EXIT_MEASUREMENT_FAILED, EXIT_PASS

_EXIT_BY_STATUS = {
    STATUS_FAIL: EXIT_MEASUREMENT_FAILED,
    STATUS_INCONCLUSIVE: EXIT_CORNER_ERRORED,
}


def _parse_overrides(items: list[str]) -> dict[str, float]:
    """``NAME=X`` flags as a mapping; raises ``ValueError`` with the message."""
    overrides: dict[str, float] = {}
    for item in items:
        name, _, text = item.rpartition("=")
        try:
            value = float(text)
        except ValueError:
            name = ""
        if not name:
            raise ValueError(f"--measurement-tolerance must be NAME=X (got {item!r})")
        if name in overrides:
            raise ValueError(f"--measurement-tolerance given twice for {name!r}")
        overrides[name] = value
    return overrides


def run(args: argparse.Namespace) -> int:
    try:
        overrides = _parse_overrides(args.measurement_tolerance or [])
    except ValueError as exc:
        return emit_error(
            "sim-replay", str(exc), args.format, exit_code=EXIT_USAGE_ERROR
        )
    try:
        report = compare_replay(
            args.report_a,
            args.report_b,
            tolerance=args.tolerance,
            measurement_tolerances=overrides,
            measurements=args.measurement,
        )
    except SimReplayError as exc:
        return emit_error("sim-replay", str(exc), args.format, code=exc.code)
    emit_success(report, args.format, _print_text)
    return _EXIT_BY_STATUS.get(report["status"], EXIT_PASS)


def _print_text(report: dict) -> None:
    print(f"klt sim-replay: {report['status']}")
    for label, source in report["reports"].items():
        path = escaped(env_provenance.render_path_field(source["path"]))
        print(f"  {label.upper()}: {path}  {source['content_hash']}")
    print(
        f"  samples {report['sample_count']}  "
        f"compared {report['compared_count']}  "
        f"differing {report['difference_count']}  "
        f"not compared {report['not_compared_count']}"
    )
    init = report["init_settings"]
    print(f"  init settings: {init['status']}  A: {init['a']}  B: {init['b']}")
    for row in report["measurements"]:
        print(
            f"  {escaped(row['name'])}: {row['status']}  "
            f"tolerance {row['tolerance']}  max |a-b| {row['max_abs_difference']}"
        )
    for item in report["differences"]:
        print(
            f"  differs: {escaped(item['measurement'])} at "
            f"{escaped(item['corner_id'])} (sample {item['sample_index']}): "
            f"a={item['value_a']} b={item['value_b']}"
        )
    for item in report["not_compared"]:
        print(
            f"  not compared: {escaped(item['measurement'])} at "
            f"{escaped(item['corner_id'])} (sample {item['sample_index']}): "
            f"{escaped(item['reason'])}"
        )
