"""``klt sim --check-models <netlist.spice>``: the netlist-only option check.

Issue #10314. The same check ``klt sim`` runs while preparing a corner-grid
request -- does the netlist instantiate a model the resolved PDK variant's
LVS option selection does not build? -- without a request document, an engine
or a backend, so a schematic can be checked before any request is written.
Kept out of :mod:`klayout_tools.cli.sim_cmd` (at its size ceiling), like the
``--check`` and ``--regrade`` adapters.

Exit codes: ``0`` ``clean`` or ``findings`` (the diagnostic is a warning
unless promoted), ``4`` ``not_checked`` (the variant's runset cannot be read,
or a referenced model could not be judged -- the sweep's "incomplete" code),
``1`` an error: an unresolvable variant, an unreadable netlist, or
``--fail-on-diagnostic model_option_excluded`` selecting an emitted warning
(the error envelope then carries the records under ``error.diagnostics``),
``2`` a usage error -- including neither ``--pdk`` nor ``$PDK`` naming a
variant.
"""

from __future__ import annotations

import argparse
import os
from typing import Any

from ..pdk import PdkNotFoundError, find_pdk
from ..sim_errors import SimError
from ..sim_pdk_option_check import check_netlist
from ..sim_validate import _validate_fail_on_diagnostic
from ._stdout_encoding import escaped
from .output import EXIT_USAGE_ERROR, emit_error, emit_success
from .sim_error import emit_sim_error

#: ``status: "not_checked"``: the sweep's exit code for a verdict it cannot
#: vouch for (``klt sim`` uses it for ``error``/``inconclusive``/``not_checked``).
EXIT_NOT_CHECKED = 4
EXIT_PASS = 0

#: Modes ``--check-models`` cannot be combined with: ``(label, args attribute)``.
_CONFLICTS = (
    ("a positional request", "request"),
    ("--batch-set", "batch_set"),
    ("--check", "check"),
    ("--regrade", "regrade"),
    ("--op-lint", "op_lint"),
    ("--submit-only", "submit_only"),
    ("--job-status", "job_status"),
    ("--cancel", "cancel"),
    ("--list-jobs", "list_jobs"),
    ("--find-completed", "find_completed"),
    ("--attach", "attach_job_id"),
    ("--attach-deck", "attach_decks"),
)


def print_text(report: dict[str, Any]) -> None:
    pdk = report["provenance"].get("pdk") or {}
    capability = report["capability"]
    print(
        f"klt sim --check-models: {report['status']} "
        f"(pdk {escaped(capability['variant'])}, "
        f"{report['instance_count']} instance(s) scanned)"
    )
    if pdk.get("version"):
        print(
            f"  pdk: {escaped(pdk['name'])} {escaped(pdk['version'])} "
            f"(via {escaped(pdk['source'])})"
        )
    netlist = report["netlist"]
    path = netlist["path"] or "<external>"
    print(f"  netlist: {escaped(path)} ({netlist['scope']})")
    print(f"  capability: {escaped(_capability_line(capability))}")
    for diagnostic in report["diagnostics"]:
        print(
            f"  diagnostic: {diagnostic['severity']} {diagnostic['code']}"
            f" - {escaped(diagnostic['message'])}"
        )
    for entry in report["unjudged"]:
        print(
            f"  unjudged: {escaped(entry['model'])} "
            f"({escaped(', '.join(entry['instances']))}) - {entry['reason']} "
            f"({escaped(entry['option'])})"
        )


def _capability_line(capability: dict[str, Any]) -> str:
    if capability["status"] != "known":
        causes = sorted(
            {
                option["runner_cause"]
                for option in capability["options"]
                if option["runner_cause"]
            }
        )
        detail = f": runner {', '.join(causes)}" if causes else ""
        return f"unknown ({capability['reason']}{detail})"
    selections = ", ".join(
        f"{option['option']}={option['selected'] or '?'}"
        + (" (unknown)" if option["status"] != "known" else "")
        for option in capability["options"]
    )
    return f"known -- {selections}"


def _misuse(args: argparse.Namespace) -> int | None:
    for label, attribute in _CONFLICTS:
        value = getattr(args, attribute, None)
        if value is not None and value is not False and value != "":
            return emit_error(
                "sim",
                f"--check-models cannot be combined with {label}",
                args.format,
                exit_code=EXIT_USAGE_ERROR,
            )
    return None


def reject_stray_pdk(args: argparse.Namespace) -> int | None:
    """``--pdk`` given without ``--check-models``: a usage error (the flag
    names the variant of that mode only -- a sweep reads its variant from
    the request's ``models.pdk``); ``None`` otherwise."""
    if getattr(args, "pdk", None) is None:
        return None
    return emit_error(
        "sim",
        "--pdk only applies with --check-models (a sweep reads its PDK "
        "variant from the request's models.pdk)",
        args.format,
        exit_code=EXIT_USAGE_ERROR,
    )


def run(args: argparse.Namespace) -> int:
    if (misuse := _misuse(args)) is not None:
        return misuse
    # `find_pdk` with no variant picks the lowest installed one: a verdict
    # about a variant the caller never named.
    if not (args.pdk or os.environ.get("PDK")):
        return emit_error(
            "sim",
            "--check-models needs a PDK variant: pass --pdk <variant> or set $PDK",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    pdk_root = args.pdk_root
    try:
        codes = _validate_fail_on_diagnostic(args.fail_on_diagnostic)
        pdk = find_pdk(
            variant=args.pdk,
            root=os.path.abspath(os.path.expanduser(pdk_root)) if pdk_root else None,
        )
        report = check_netlist(args.check_models, pdk=pdk, fail_on_diagnostic=codes)
    except (PdkNotFoundError, SimError) as exc:
        return emit_sim_error(exc, args.format)
    emit_success(report, args.format, print_text)
    return EXIT_NOT_CHECKED if report["status"] == "not_checked" else EXIT_PASS
