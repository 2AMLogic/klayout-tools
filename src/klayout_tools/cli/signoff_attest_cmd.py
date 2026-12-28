"""``klt signoff --attest`` CLI mode (issues #2844, #4311, #4188).

Dispatch, flag-combination validation and the text renderers for the
``--attest`` arm of ``klt signoff`` -- run the item-specific checks a
versioned inventory (or, item 2, a committed layout stream) declares and
emit/verify the artifact-anchored envelope ``--manifest`` binds. Moved out
of :mod:`klayout_tools.cli.signoff_cmd` whole, for that module's per-file
size ratchet (the same reason :mod:`klayout_tools.cli.signoff_repin_cmd`
exists); the attestation logic itself lives in :mod:`klayout_tools.signoff_attest`
and friends, unchanged. At the move nothing here was new behaviour -- every
function was a byte-for-byte relocation except where a name turned public at
the module boundary; later changes are dated by their issue numbers.
"""

from __future__ import annotations

import argparse

from ..signoff import SignoffError
from ..signoff_attest import STREAM_ATTESTABLE_ITEM
from ..signoff_attest_build import attach_build_drift, build_drift_line
from ..signoff_attest_carry import compute_attestation as _compute_attestation
from ..signoff_attest_carry import flag_problem as _skip_local_only_problem
from ..signoff_attest_carry import skip_lines, write_result
from ..signoff_attest_input import input_line, with_entry
from ..signoff_attest_live import attach_live_fields
from ..signoff_attest_pin_bump import ToolPinUsageError, update_tool_pin
from ..signoff_attest_pin_remedy import attach_pin_remedy, pin_remedy_lines
from ..signoff_attest_resolve import (
    attach_resolve,
    records_conflicted,
    resolve_lines,
)
from ..signoff_attest_resolve import (
    input_problem as _resolve_input_problem,
)
from ..signoff_attest_resolve import (
    resolve_mode_problem as _resolve_mode_problem,
)
from ..signoff_attest_retry import scope as retry_scope
from ..signoff_attest_text import attestation_check_line as _attestation_check_line
from ..signoff_attest_text import check_label, note_lines
from ..signoff_base import checkout_index
from ..signoff_output import non_attest_problem
from ._stdout_encoding import encodable_on_stdout, escaped
from .output import EXIT_USAGE_ERROR, emit_error, emit_success, render_rerun_drift
from .signoff_bound_by_cmd import run_bound_by
from .signoff_flags import repo_root_problem
from .signoff_record_run_cmd import record_run_option_problem, run_record_run

#: ``--attest`` passed and its envelope still reproduces and passes.
EXIT_PASS = 0
#: ``--attest`` ran, but the envelope fails or no longer reproduces.
EXIT_FAIL = 3


def tool_pin_usage_error(args: argparse.Namespace) -> int | None:
    """Reject an inapplicable inventory mutation before dispatching a report mode."""
    if getattr(args, "update_tool_pin", False) and (
        args.attest != 9
        or args.check
        or args.repin
        or getattr(args, "diff_reports", None)
    ):
        return emit_error(
            "signoff",
            "--update-tool-pin requires --attest 9 and excludes --check and --repin",
            args.format,
            EXIT_USAGE_ERROR,
        )
    return None


def offline_usage_error(args: argparse.Namespace) -> int | None:
    """Refuse ``--offline`` without ``--attest`` (issue #9158). ``--record-run``
    is left to its own table, which names ``--offline`` beside every other
    mode flag it refuses."""
    if (
        getattr(args, "offline", False)
        and getattr(args, "attest", None) is None
        and not getattr(args, "record_run", False)
    ):
        return emit_error(
            "signoff",
            "--offline only applies to --attest (it skips the item-9 klt pin "
            "installability lookup; see docs/cli/signoff.md)",
            args.format,
            EXIT_USAGE_ERROR,
        )
    return None


def usage_error(args: argparse.Namespace) -> int | None:
    """The exit code of the first flag misuse every mode shares, or ``None``:
    ``--cwd``/``--timeout-s`` without ``--record-run`` (issue #9121), then an
    inapplicable ``--update-tool-pin``, then ``--resolve`` beside another
    mode (issue #5946), then ``--offline`` without ``--attest``. Gated ahead
    of every mode's dispatch, because ``--diff-reports``, ``--repin`` and
    ``--attest`` all return before their own flag checks would see those."""
    problem = record_run_option_problem(args)
    if problem is not None:
        return emit_error("signoff", problem, args.format, EXIT_USAGE_ERROR)
    exit_code = tool_pin_usage_error(args)
    if exit_code is not None:
        return exit_code
    problem = _resolve_mode_problem(args)
    if problem is not None:
        return emit_error("signoff", problem, args.format)
    return offline_usage_error(args)


def maybe_run_attest(
    args: argparse.Namespace,
    manifest_source: str | None,
    fleet_source: str | None,
) -> int | None:
    """``--attest`` dispatch (issue #2844) -- run it, or refuse its flags.

    Returns the exit code when the invocation is an ``--attest`` one (run it)
    or a flag misuse (refuse it: the non-``--attest`` pairings that make no
    sense, per :func:`~.signoff_output.non_attest_problem`), and ``None``
    otherwise so the caller can fall through to the other modes.

    ``--record-run`` rides on this dispatch (issue #8481): it is the ledger's
    producer, run through the same command path as an attested check, and
    its own refusals are its module's (:mod:`.signoff_record_run_cmd`). So
    does ``--bound-by`` (issue #10832): the read-only reverse of the binding
    ``--attest`` records over the same inventories, with its refusals in
    :mod:`.signoff_bound_by_cmd`. Both are answered before ``--attest`` and
    before the non-``--attest`` flag check, which knows neither flag.
    """
    if getattr(args, "record_run", False):
        return run_record_run(args)
    if getattr(args, "bound_by", None) is not None:
        return run_bound_by(args)
    if getattr(args, "attest", None) is not None:
        return _run_attest(args, manifest_source, fleet_source)
    problem = non_attest_problem(args, manifest_source, fleet_source)
    if problem:
        return emit_error("signoff", problem, args.format)
    return None


def _attest_flag_problem(
    args: argparse.Namespace, inventory: str | None, stream: list[str] | None
) -> str | None:
    """The refusal message for an invalid ``--attest`` flag combination, else
    ``None``. Item 2 takes ``--input`` plus an optional ``--inventory`` of
    declared checks; items 1, 8, 9 and 10 take ``--inventory``."""
    if args.attest == STREAM_ATTESTABLE_ITEM:
        if not stream:
            return (
                "--attest 2 requires --input <stream> (the committed GDS/OASIS "
                "layout stream; see docs/cli/signoff.md)"
            )
        return None
    attrs = ("generator", "regenerated_hash", "hash_kind")
    if stream or any(getattr(args, attr, None) is not None for attr in attrs):
        return (
            "--input/--generator/--regenerated-hash/--hash-kind only apply "
            f"to --attest {STREAM_ATTESTABLE_ITEM} (items 1, 8, 9 and 10 take "
            "--inventory)"
        )
    if not inventory:
        return (
            "--attest requires --inventory <file> (the versioned attestation "
            "inventory; see docs/cli/signoff.md)"
        )
    if args.attest == 9:
        return repo_root_problem(getattr(args, "repo_root", None))
    return None


def _resolve_input_refusal(
    args: argparse.Namespace, inventory: str | None
) -> int | None:
    """``--resolve``'s precondition (issue #5946), asked before any check
    runs: the inventory and every covered file resolved -- an unmerged one
    would be attested with its conflict markers in it. The exit code of the
    refusal, else ``None`` (and nothing at all without ``--resolve``)."""
    if not getattr(args, "resolve", False):
        return None
    assert inventory is not None  # --records requires --inventory and --output.
    try:
        unresolved = _resolve_input_problem(inventory, args.records, args.output)
    except SignoffError as exc:
        return emit_error("signoff", str(exc), args.format)
    if unresolved is not None:
        problem, paths = unresolved
        return emit_error("signoff", problem, args.format, carried=paths)
    return None


def _publish(
    args: argparse.Namespace,
    result: dict,
    inventory: str | None,
    output: str | None,
) -> int | None:
    """Write a passing generate-mode result to ``--output`` (and, in record
    format, its records file): the exit code when nothing may be written, else
    ``None``. A failing attestation writes nothing; ``--resolve`` reconciles
    the pair with the merge first (issue #5946), so its refusals -- like a
    destination that is an attested input -- leave both artifacts as they
    were."""
    if not (
        result["status"] == "pass"
        and output
        and not getattr(args, "update_tool_pin", False)
    ):
        return None
    conflicted = False
    if getattr(args, "resolve", False):
        assert inventory is not None
        try:
            refusal = attach_resolve(args, result, inventory, output)
            if refusal is None:
                conflicted = records_conflicted(result, inventory, args.records)
        except SignoffError as exc:
            return emit_error("signoff", str(exc), args.format)
        if refusal is not None:
            return emit_error(
                "signoff",
                refusal.message,
                args.format,
                details={"resolve": refusal.resolve},
                carried=refusal.carried,
            )
    problem = write_result(
        result,
        output,
        getattr(args, "records", None),
        records_conflicted=conflicted,
    )
    if problem is not None:
        return emit_error("signoff", problem, args.format)
    return None


def _run_attest(
    args: argparse.Namespace,
    manifest_source: str | None,
    fleet_source: str | None,
) -> int:
    """``--attest ITEM --inventory FILE [-o OUT] [--check COMMITTED]`` (issue
    #2844) -- see :mod:`..signoff_attest`.

    Generate mode prints the envelope (``--format json``) and, when it
    passes, writes it to ``--output`` only if its bytes changed; a failing
    attestation exits ``3`` and writes nothing, so a committed passing
    envelope is never silently replaced by a failing one. ``--check`` writes
    nothing ever and exits ``0`` only when the committed envelope still
    reproduces *and* still passes. ``--resolve`` (issue #5946) holds a
    record-format write until the pair is reconciled with the merge in
    progress (:mod:`..signoff_attest_resolve`); a refusal is exit ``1``
    with both artifacts as they were."""
    if (
        args.files
        or manifest_source
        or fleet_source
        or getattr(args, "describe_grader", False)
        or getattr(args, "tiers_doc", None)
    ):
        return emit_error(
            "signoff",
            "--attest cannot be combined with <file> arguments, --manifest, "
            "--fleet, --describe-grader, or --tiers-doc",
            args.format,
        )
    inventory = getattr(args, "inventory", None)
    stream = getattr(args, "attest_input", None)
    problem = _attest_flag_problem(args, inventory, stream)
    if problem is not None:
        return emit_error("signoff", problem, args.format)
    committed = getattr(args, "check", None)
    output = getattr(args, "output", None)
    problem = _skip_local_only_problem(args)
    if problem is not None:
        return emit_error("signoff", problem, args.format)
    refused = _resolve_input_refusal(args, inventory)
    if refused is not None:
        return refused
    try:
        with (
            checkout_index(getattr(args, "resolve", False)),
            retry_scope(getattr(args, "retry_failed", False)),
        ):
            if getattr(args, "update_tool_pin", False):
                assert inventory is not None  # Required above for item 9.
                result = update_tool_pin(args, inventory)
            else:
                result = _compute_attestation(args, inventory, stream, committed)
    except ToolPinUsageError as exc:
        return emit_error("signoff", str(exc), args.format, EXIT_USAGE_ERROR)
    except SignoffError as exc:
        return emit_error("signoff", str(exc), args.format)

    if committed is not None:
        attach_live_fields(result.get("fresh") or {}, hints=False)
        attach_build_drift(result, committed, args.require_build_match)
        attach_pin_remedy(result, args, inventory)
        emit_success(result, args.format, _print_attestation_check_text)
        ok = result["status"] == "match" and result["fresh_status"] == "pass"
        return EXIT_PASS if ok else EXIT_FAIL

    refused = _publish(args, result, inventory, output)
    if refused is not None:
        return refused
    attach_live_fields(result)
    attach_pin_remedy(result, args, inventory)
    emit_success(with_entry(result, output), args.format, _print_attestation_text)
    return EXIT_PASS if result["status"] == "pass" else EXIT_FAIL


def _say(line: str) -> None:
    """Print one content line of an ``--attest`` text render with only the
    characters a ``surrogateescape`` stdout cannot encode escaped (issue
    #9708).

    That is the stream under a C locale with UTF-8 mode off, and
    :func:`~.output._printable_stdout` leaves it alone by design (#9706), so
    a claimant's text printed raw -- a disclosure, a check name, a failed
    command's output tail, a note, a carried check's ``argv``, a pin -- died
    with ``UnicodeEncodeError`` and exit 1 where a complete report and the
    attestation's own exit status were owed. Both renderers below print their
    content lines through here; the JSON and the ``-o`` envelope keep the
    original string."""
    print(encodable_on_stdout(line))


def _print_attestation_text(result: dict) -> None:
    """The generate-mode text report. With ``--skip-local-only`` a carried
    ``local_only`` check brings the committed envelope's own strings, so each
    check row and ``[SKIP]`` line is fitted by :func:`escaped` (issue
    #10302), and so is the ``description:`` value, which the committed
    inventory supplies (issue #10332); the pin remedy is fitted the same way
    (issue #10365), its inventories being git-tracked paths. ``result`` keeps
    the recorded values for the JSON and the ``-o`` envelope."""
    _say(f"attest: T1 item {result['t1_item']}  status: {result['status']}")
    attestation = result["attestation"]
    _say(f"checks: {attestation['passed_count']}/{attestation['check_count']} passed")
    _say(input_line(result, STREAM_ATTESTABLE_ITEM, escaped))
    print()
    for check in attestation["checks"]:
        _say(_attestation_check_line(check, escaped))
    for line in skip_lines(result, check_label):
        _say(escaped(line))
    for line in resolve_lines(result):
        _say(escaped(line))
    _print_pin_remedy(result)


def _print_pin_remedy(result: dict) -> None:
    """The pin-bump re-mint path for a klt pin that cannot be installed
    (issue #9158), set off from the check lines; nothing without one. The
    inventories are git-tracked names a contributor's PR can choose, so both
    text renders fit them with :func:`escaped` (issues #10263, #10365)."""
    lines = pin_remedy_lines(result.get("pin_remedy"), escaped)
    if lines:
        print()
        _say("\n".join(map(escaped, lines)))


def _print_attestation_check_text(result: dict) -> None:
    """The drift render, then the lines ``--check`` composes itself. A carried
    ``local_only`` check brings the committed envelope's own strings, so each
    composed row is fitted by :func:`escaped` (issue #10263); ``result`` keeps
    the recorded values, which the pin remedy's commands are built from.
    Besides every failing check, a passing one that printed a warning is
    shown too, with its warning rows (issue #10799): the command's own
    output is captured, so this is the only place the warning is reported."""
    render_rerun_drift(result)  # Fits its own values.
    _say(f"fresh_status: {result['fresh_status']}")
    _say(build_drift_line(result))
    for line in note_lines(result):
        _say(escaped(line))
    for check in result["fresh"]["attestation"]["checks"]:
        if not check["passed"] or check.get("warnings"):
            _say(_attestation_check_line(check, escaped))
    for line in skip_lines(result, check_label):
        _say(escaped(line))
    _print_pin_remedy(result)
