"""``klt chip`` command group: ``check`` (issue #11567).

A thin shell over :mod:`klayout_tools.chip_check`; it adds no verification
logic of its own. Output goes through the shared envelope helpers in
:mod:`.output` -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/chip.md``):
    0 - the stage ran; ``status: "pass"``
    1 - application error (unreadable or invalid description, no PDK, a
        missing library view, an unwritable ``--output``) -- ``emit_error``
    2 - usage error -- from argparse
    3 - the stage ran; ``status: "fail"`` with at least one ``error`` finding
"""

from __future__ import annotations

import argparse
import os

from ..chip_check import REPORT_FILE_NAME, check_io_library, exit_code_for
from ..io_library import IoLibraryError
from .output import emit_error, emit_success, write_json_file

_COMMAND = "chip check"


def run_check(args: argparse.Namespace) -> int:
    target = None
    if args.output is not None:
        target = os.path.join(args.output, REPORT_FILE_NAME)
    try:
        report = check_io_library(
            args.document,
            pdk_variant=args.pdk,
            pdk_root=args.pdk_root,
            report_path=target,
        )
    except IoLibraryError as exc:
        return emit_error(_COMMAND, str(exc), args.format)

    if target is not None:
        try:
            os.makedirs(args.output, exist_ok=True)
            write_json_file(report, target)
        except OSError as exc:
            return emit_error(_COMMAND, f"cannot write {target}: {exc}", args.format)

    emit_success(report, args.format, _print_text)
    return exit_code_for(report)


def _print_text(report: dict) -> None:
    library = report["stage_result"]["io_library"]
    print(f"io_library: {library['name']}")
    print(f"stage: {report['stage']}")
    print(f"status: {report['status']}")
    pdk = report["provenance"].get("pdk")
    if pdk:
        print(f"pdk: {pdk.get('name')} ({pdk.get('version')})")
    print("checks:")
    for check in report["stage_result"]["checks"]:
        count = check["finding_count"]
        print(f"  {check['name']}: {check['status']} ({count} finding(s))")
    print("cells:")
    for cell in library["cells"]:
        size = cell.get("size_um")
        size_text = f"{size[0]:g} x {size[1]:g} um" if size else "no LEF size"
        current = cell.get("pad_current")
        current_text = (
            f"{current['value_ma']:g} mA ({current['limit_kind']})" if current else "-"
        )
        print(
            f"  {cell['name']}: {cell['role']}, {size_text}, "
            f"{len(cell.get('pins', []))} pins, pad_current {current_text}"
        )
    findings = report["findings"]
    if findings:
        print("findings:")
        for entry in findings:
            subjects = ", ".join(f"{s['kind']} {s['name']}" for s in entry["subjects"])
            print(
                f"  {entry['severity'].upper()} {entry['code']}: "
                f"{entry['message']} [{subjects}]"
            )
