"""``klt device-limits`` command: check a netlist's device sizes against the
PDK's per-device limits and serialise the result as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/device-limits.md``):
    0 - ``clean``: every covered instance evaluated and within its limits
    1 - failed to run (netlist missing or unreadable) -- ``emit_error``
    2 - usage error: argparse's own, or neither ``--pdk`` nor ``$PDK``
    3 - ``violations``: at least one instance outside a limit
    4 - ``incomplete`` (something could not be evaluated or read) or
        ``not_checked`` (no limit data for this PDK)
"""

from __future__ import annotations

import argparse
import os

from ..device_limits import (
    STATUS_CLEAN,
    STATUS_VIOLATIONS,
    DeviceLimitsError,
    run_device_limits,
)
from .output import EXIT_USAGE_ERROR, emit_error, emit_success, render_table

EXIT_OK = 0
EXIT_VIOLATIONS = 3
EXIT_UNVERIFIED = 4


def run(args: argparse.Namespace) -> int:
    pdk = args.pdk or os.environ.get("PDK")
    if not pdk:
        return emit_error(
            "device-limits",
            "no PDK selected: pass --pdk or set $PDK",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    try:
        report = run_device_limits(args.netlist, pdk)
    except DeviceLimitsError as exc:
        return emit_error("device-limits", str(exc), args.format)

    emit_success(report, args.format, _print_text)
    if report["status"] == STATUS_CLEAN:
        return EXIT_OK
    if report["status"] == STATUS_VIOLATIONS:
        return EXIT_VIOLATIONS
    return EXIT_UNVERIFIED


def _where(entry: dict) -> str:
    scope = entry["subckt"] or "(top level)"
    return scope if entry["file"] is None else f"{scope} in {entry['file']}"


def _print_text(report: dict) -> None:
    print(
        f"device-limits ({report['pdk']}): {report['status']} -- "
        f"{report['finding_count']} findings, "
        f"{report['evaluated_count']} of {report['instance_count']} "
        "covered instances evaluated"
    )
    if not report["checked_devices"]:
        print(f"no limit data for PDK family {report['pdk_family']!r}")
    else:
        rules = ", ".join(limit["rule"] for limit in report["limits"])
        print(f"checked: {', '.join(report['checked_devices'])} ({rules})")
    if report["findings"]:
        render_table(
            ("instance", "subckt", "rule", "measured", "limit", "unit"),
            [
                (
                    f["instance"],
                    _where(f),
                    f["rule"],
                    f"{f['measured']:g}",
                    f"{f['limit']:g}",
                    f["unit"],
                )
                for f in report["findings"]
            ],
            {0, 1, 2, 5},
        )
    for entry in report["not_evaluated"]:
        print(
            f"not evaluated: {entry['instance']} {_where(entry)}: "
            f"{entry['reason']} ({entry['detail']})"
        )
    for entry in report["unread_includes"]:
        print(f"include not read: {entry['target']} ({entry['reason']})")
    if report["unchecked_devices"]:
        print(f"no limits for: {', '.join(report['unchecked_devices'])}")
