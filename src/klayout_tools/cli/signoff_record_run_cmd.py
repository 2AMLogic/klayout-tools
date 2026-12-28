"""``klt signoff --record-run -- ARGV`` CLI mode (issue #8481).

The producer half of the cross-process attestation ledger
(:mod:`..signoff_attest_ledger`): run one command exactly as ``--attest``
runs a declared check -- the same ``_run_command`` launch, so the same
``argv`` handling, ``cwd`` resolution, ``timeout_s`` and environment -- and
record the observed outcome, so a later ``klt signoff --attest ... --check``
in the same CI job accepts that result on a provably unchanged tree instead
of launching the suite a second time. The wrapper never *consults* the
ledger: a step run through it may produce artifacts, so it always launches.

Exit codes: ``0`` the command exited ``0``; ``3`` it failed, timed out or
could not launch (the payload is on stdout either way); ``2`` a usage error
the mode detects itself -- another mode flag, no command, a ``--cwd`` or
``--timeout-s`` an inventory would refuse; ``1`` nothing ran --
``$KLT_SIGNOFF_ATTEST_LEDGER`` unset, or the checkout or its ``HEAD`` could
not be identified. A launch whose result then *cannot be recorded* keeps the
command's own exit code and says so: ``recorded: false`` with a
``record_error`` in the payload, and a warning on stderr.

The inverse refusal is this module's too: another mode given ``--cwd`` or
``--timeout-s`` says so instead of dropping them
(:func:`record_run_option_problem`, gated ahead of every mode by
:mod:`.signoff_attest_cmd`; issue #9121).
"""

from __future__ import annotations

import argparse
import os
from typing import Any

from .._warn import warn
from ..env_provenance import find_repo_root
from ..signoff_attest import _command_spec
from ..signoff_attest_command import (
    _run_command,
    command_duration,
    command_warnings,
    failed_output_tail,
    recorded_run,
)
from ..signoff_attest_env import klt_shim_scope
from ..signoff_attest_ledger import (
    LEDGER_ENV,
    RECORD_ERROR,
    LedgerUnavailable,
    identify,
    ledger_directory,
)
from ..signoff_attest_text import warning_rows
from ..signoff_base import _COMMAND_EVIDENCE_TIMEOUT_S, AttestationError
from .output import EXIT_USAGE_ERROR, emit_error, emit_success

#: The command exited ``0`` and its result is on record.
EXIT_PASS = 0
#: The command failed, timed out or could not launch; recorded as that.
EXIT_FAIL = 3

_NO_COMMAND = (
    "--record-run requires the command after '--' "
    "(e.g. klt signoff --record-run -- npm test)"
)

#: ``--record-run`` refuses every flag that selects another mode or names an
#: input it cannot use, by name -- ``(flag, attribute)``; a truthy attribute
#: is the refusal (the shape ``--diff-reports`` and ``--repin`` use).
_RECORD_RUN_EXCLUSIVE_FLAGS = (
    ("--attest", "attest"),
    ("--inventory", "inventory"),
    ("--input", "attest_input"),
    ("--generator", "generator"),
    ("--regenerated-hash", "regenerated_hash"),
    ("--hash-kind", "hash_kind"),
    ("--manifest", "manifest"),
    ("--fleet", "fleet"),
    ("--check", "check"),
    ("-o/--output", "output"),
    ("--repin", "repin"),
    ("--diff-reports", "diff_reports"),
    ("--describe-grader", "describe_grader"),
    ("--tiers-doc", "tiers_doc"),
    ("--repo-root", "repo_root"),
    ("--artifact-manifest", "artifact_manifest"),
    ("--allow-generator-exec", "allow_generator_exec"),
    ("--generator-approvals", "generator_approvals"),
    ("--reproducible", "reproducible"),
    ("--update-tool-pin", "update_tool_pin"),
    ("--require-build-match", "require_build_match"),
    ("--skip-local-only", "skip_local_only"),
    ("--records", "records"),
    ("--retry-failed", "retry_failed"),
    ("--offline", "offline"),
    ("--require-grading-ruleset", "require_grading_ruleset"),
    ("--bound-by", "bound_by"),
)


def _record_run_usage_problem(args: argparse.Namespace) -> str | None:
    """The one-line reason ``--record-run`` cannot run as invoked, else
    ``None`` -- the shape :mod:`.signoff_flags`' checks return."""
    stray = [
        flag
        for flag, attr in _RECORD_RUN_EXCLUSIVE_FLAGS
        if getattr(args, attr, None) not in (None, False)
    ]
    if stray:
        return (
            f"--record-run cannot be combined with {'/'.join(stray)} (it runs "
            "one command and records the result; it attests, grades and "
            "writes nothing)"
        )
    if not args.files:
        return _NO_COMMAND
    return None


def record_run_option_problem(args: argparse.Namespace) -> str | None:
    """The one-line reason another mode cannot run with ``--record-run``'s
    ``--cwd``/``--timeout-s`` (issue #9121), else ``None``.

    Those two describe the one command ``--record-run`` runs, and no other
    mode runs one, so supplied without it they are refused by name rather
    than dropped. Only ``None`` means omitted -- the parser leaves both
    unset -- so ``--cwd .`` and ``--timeout-s 0`` count as supplied."""
    if getattr(args, "record_run", False):
        return None
    stray = [
        flag
        for flag, attr in (("--cwd", "cwd"), ("--timeout-s", "timeout_s"))
        if getattr(args, attr, None) is not None
    ]
    if not stray:
        return None
    applies = "applies" if len(stray) == 1 else "apply"
    return (
        f"{'/'.join(stray)} only {applies} to --record-run (no other mode "
        "runs a command with a working directory or time budget)"
    )


def _resolve(args: argparse.Namespace) -> tuple[str, dict[str, Any]]:
    """``(root, spec)`` of the declared command: the checkout the process
    runs in, and the spec an attestation inventory yields for the same
    declaration -- so the identity both compute agrees. A ``cwd`` or
    ``timeout_s`` an inventory would refuse is refused here too; an omitted
    one is left out of the declaration, so ``_command_spec`` applies the
    default an inventory's command gets."""
    root = find_repo_root(os.getcwd())
    if root is None:
        raise LedgerUnavailable(
            "--record-run must run inside a git repository (the checkout "
            "whose HEAD and tree bind the record)"
        )
    raw: dict[str, Any] = {"argv": list(args.files)}
    if args.cwd is not None:
        raw["cwd"] = args.cwd
    if args.timeout_s is not None:
        raw["timeout_s"] = args.timeout_s
    return root, _command_spec(raw, "--record-run", root)


def run_record_run(args: argparse.Namespace) -> int:
    """``klt signoff --record-run [--cwd DIR] [--timeout-s S] -- ARGV``: run
    and record, or refuse. Dispatched from
    :func:`klayout_tools.cli.signoff_attest_cmd.maybe_run_attest`, before any
    mode reads an input, so none of their flags is ever silently ignored."""
    problem = _record_run_usage_problem(args)
    if problem is not None:
        return emit_error("signoff", problem, args.format, exit_code=EXIT_USAGE_ERROR)
    if ledger_directory() is None:
        return emit_error(
            "signoff",
            f"--record-run requires ${LEDGER_ENV}: the job-scoped ledger "
            "directory a later --attest --check reads (see docs/cli/signoff.md)",
            args.format,
        )
    try:
        root, spec = _resolve(args)
        identify(root, spec)
    except AttestationError as exc:
        return emit_error("signoff", str(exc), args.format, exit_code=EXIT_USAGE_ERROR)
    except LedgerUnavailable as exc:
        return emit_error("signoff", str(exc), args.format)
    with klt_shim_scope():
        outcome = _run_command(root, spec, reuse=False)
    payload = _payload(
        spec, outcome, recorded_run(spec) or {RECORD_ERROR: "no ledger write"}
    )
    if not payload["recorded"]:
        warn(
            "klt: warning: --record-run could not record this result "
            f"({payload['record_error']}); a later --attest will run the "
            "command again"
        )
    emit_success(payload, args.format, _print_record_run_text)
    return EXIT_PASS if payload["passed"] else EXIT_FAIL


def _payload(
    spec: dict[str, Any],
    outcome: tuple[int | None, str | None],
    recorded: dict[str, Any],
) -> dict[str, Any]:
    """The ``--format json`` payload: what ran, how it ended, and what the
    ledger did with it. ``duration_s``, ``output_tail`` and ``warnings`` are
    the same live-only fields an attestation reports for a launched
    command."""
    exit_status, error = outcome
    passed = exit_status == 0
    payload: dict[str, Any] = {
        "schema_version": 1,
        "mode": "record-run",
        "status": "pass" if passed else "fail",
        "argv": list(spec["argv"]),
        "cwd": spec["cwd"],
        "timeout_s": float(spec.get("timeout_s", _COMMAND_EVIDENCE_TIMEOUT_S)),
        "exit_status": exit_status,
        "passed": passed,
        "recorded": RECORD_ERROR not in recorded,
        "ledger_entry": None if RECORD_ERROR in recorded else dict(recorded),
        "record_error": recorded.get(RECORD_ERROR),
    }
    if error is not None:
        payload["error"] = error
    duration = command_duration(spec)
    if duration is not None:
        payload["duration_s"] = duration
    tail = failed_output_tail(spec)
    if tail:
        payload["output_tail"] = tail
    warnings = command_warnings(spec)
    if warnings:
        payload["warnings"] = [dict(warning) for warning in warnings]
    return payload


def _print_record_run_text(result: dict[str, Any]) -> None:
    """Courtesy rendering; the JSON is the contract."""
    status = result.get("error") or f"exit {result['exit_status']}"
    ran = f" in {result['duration_s']:.1f}s" if "duration_s" in result else ""
    print(f"record-run: {' '.join(result['argv'])} ({status}){ran}")
    for row in warning_rows(result.get("warnings") or ()):
        print(row)
    for row in result.get("output_tail", "").splitlines():
        print(f"    | {row}")
    entry = result["ledger_entry"]
    if entry is not None:
        print(
            f"recorded: {entry['entry']} (head {entry['head']}, "
            f"at {entry['recorded_at']})"
        )
    else:
        print(f"not recorded: {result['record_error']}")
