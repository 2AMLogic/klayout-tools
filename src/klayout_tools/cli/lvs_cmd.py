"""``klt lvs`` command: serialise the netlist-compare report as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/lvs.md`` for the full table):
    0 - LVS clean, layout matches reference (``status: "match"``), or under
        --check, the committed report still holds (``status: "match"``) --
        the *check's* verdict, which a reproducing ``mismatch`` report also
        gets; that report's own verdict is echoed beside it as
        ``report_status``/``report_error_count`` (issue #11112)
    1 - failed to run (bad request, unresolvable layout/reference input,
        unknown deck, unsupported engine, engine error) -- returned by
        ``emit_error`` as ``output.ERROR_EXIT_CODE``. A run that SIGTERM or
        SIGINT ends writes that envelope too, then ends by the signal (#12536)
    3 - ran successfully, mismatches found (``status: "mismatch"``), or
        under --check, drifted (``status: "drifted"``)
    4 - ran, but the compare the request asked for could not be performed, so
        no verdict about the design was reached (``status: "inconclusive"``,
        issue #1370 -- ``options.combine_devices`` exhausted its retry budget
        and both sides were rolled back to their uncombined state), or a
        recorded input is unavailable under cheap --check
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand. The 0/1/2/3 split is `klt drc`'s -- LVS is a clean/dirty verdict
like DRC -- and `4` is `klt equiv`'s ``EXIT_INCONCLUSIVE`` reused verbatim for
the one case where LVS genuinely cannot reach a verdict; see docs/cli/lvs.md's
"Exit codes" section.)

``--check <report>`` (issue #1106) switches ``klt lvs`` from running a fresh
compare into *verifying a previously committed* ``--format json`` report
still reproduces -- see ``docs/cli/lvs.md``, "--check" -- and is mutually
exclusive with the positional ``request`` argument (inputs are read from the
committed report itself). ``--layout PATH`` (issue #2699) supplies the layout
explicitly, overriding the recorded one unconditionally. Cheap mode (default):
re-hash the layout/reference netlists (and extraction deck, when one was used)
named in the report and compare against its own recorded hash values, no compare engine
re-run. Full mode (``--check <report> --rerun``): best-effort re-run of the
compare the report describes and diff verdict-bearing fields. Both report match (0)
or drifted (3). Cheap mode also reports unverifiable (4) for an unavailable input,
which ``--pin-order-file INDEX=PATH`` supplies or ``--skip-external-pin-order``
waives for the pin-order digests a portable report records with no path (issue
#9886); both are cheap-mode only.

``--backend batch`` (issue #10076) sends a fresh run to the batch runner
instead of extracting here: :mod:`klayout_tools.cli._lvs_batch_cmd` loads the
request with the same loader, the collected report comes back through
:func:`emit_report` with its provenance bound to this checkout, and the exit
codes below mean what they mean locally. It is refused with ``--check``.
"""

import argparse
import json
import sys

from ..deck_hash_assertion import assert_deck_hash
from ..env_provenance import render_path_field
from ..lvs import LvsError, check_lvs_report, rerun_lvs_report, run_lvs
from ..lvs_interrupt import Interrupted, armed
from ..lvs_net_merge_split import write_net_mismatch_markers
from ..lvs_pin_order_check import parse_pin_order_file_overrides
from ._lvs_batch_cmd import maybe_run as _maybe_run_batch
from ._lvs_interrupt_cmd import emit_interrupted
from ._parsing import parse_deck_options
from ._stdout_encoding import escaped
from .extract_text import render_deck_option_error
from .output import (
    emit_error,
    emit_success,
    render_check_text,
    render_rerun_drift,
    write_json_file,
)

EXIT_MATCH = 0
EXIT_MISMATCH = 3
#: Issue #1370: "ran, but could not reach a verdict" -- deliberately the same
#: numeric value as ``cli/equiv_cmd.py``'s own ``EXIT_INCONCLUSIVE``, so the
#: two `klt` verbs that can report an unreachable verdict agree on the code a
#: caller gates on. Never `0`, and never folded into `3`: an automation gate
#: must be able to tell "the design differs" from "the comparison could not be
#: performed".
EXIT_INCONCLUSIVE = 4
#: Aliases for the --check/--rerun outcome (issue #1106) -- same numeric
#: values as a normal run's 0/3 split (see this module's docstring), just
#: named for the "match"/"drifted" vocabulary those modes report under.
EXIT_DRIFTED = EXIT_MISMATCH

_EXIT_BY_STATUS = {
    "match": EXIT_MATCH,
    "mismatch": EXIT_MISMATCH,
    "inconclusive": EXIT_INCONCLUSIVE,
}


def configure(parser: argparse.ArgumentParser) -> None:
    """Add ``-o/--output`` (issue #4984) and bind ``run`` as the handler."""
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="PATH",
        help=(
            "also write the JSON envelope to PATH (same as --format json "
            "stdout; written atomically, '.gz' gzip-compressed; stdout is "
            "unchanged). An unwritable PATH is a clean error (exit 1). "
            "Rejected with --check"
        ),
    )
    parser.set_defaults(func=run)


def _fresh_run_refusal(args: argparse.Namespace) -> str | None:
    """Why a fresh run cannot start, or ``None``: a flag that needs ``--check``
    was given without it."""
    if args.rerun:
        return "--rerun requires --check <report>"
    if args.layout is not None:
        return "--layout requires --check <report>"
    if args.reference is not None:
        return "--reference requires --check <report>"
    return None


def run(args: argparse.Namespace) -> int:
    # `request` and `--check` are a required, mutually exclusive argparse
    # group (parser.py) -- omitting both, or giving both, is already a usage
    # error (exit 2) by the time `run()` is ever called.
    pin_order_error = _pin_order_flags_error(args)
    if pin_order_error is not None:
        return emit_error("lvs", pin_order_error, args.format)
    if (rc := _maybe_run_batch(args)) is not None:
        return rc
    if args.check is not None:
        if args.deck is not None or args.deck_file is not None or args.deck_var:
            return emit_error(
                "lvs",
                "--deck/--deck-file/--deck-var apply to a fresh run; --check "
                "reads the deck from the committed report",
                args.format,
            )
        if args.expect_deck_hash is not None:
            # Issue #5806: a fresh-run assertion; --check re-verifies the
            # committed report's own recorded deck hash instead.
            return emit_error(
                "lvs",
                "--expect-deck-hash cannot be combined with --check: --check "
                "verifies the committed report's own recorded deck hash",
                args.format,
            )
        if getattr(args, "omit_mismatches", False):
            return emit_error(
                "lvs",
                "--omit-mismatches applies to a fresh run; --check reads "
                "the committed report as-is (a report produced with the "
                "flag already carries mismatches: [] and mismatches_omitted: "
                "true, and --rerun replays the omission from that echo)",
                args.format,
            )
        if getattr(args, "omit_net_correspondence", False):
            return emit_error(
                "lvs",
                "--omit-net-correspondence applies to a fresh run; --check "
                "reads the committed report as-is (a report produced with "
                "the flag already carries net_correspondence: [] and "
                "net_correspondence_omitted: true, and --rerun replays the "
                "omission from that echo)",
                args.format,
            )
        return _run_check(args)

    refusal = _fresh_run_refusal(args)
    if refusal is not None:
        return emit_error("lvs", refusal, args.format)
    return _fresh_run(args)


def _fresh_run(args: argparse.Namespace) -> int:
    """Run the request's compare and emit its report."""
    try:
        # A signal that ends the wait for the worker is reported (#12536).
        with armed():
            report = run_lvs(
                args.request,
                supervise=True,
                deck=args.deck,
                deck_file=args.deck_file,
                # Repeatable `--deck-var NAME=VALUE` (issue #3206), parsed by the
                # helper `klt drc`/`klt extract` share (issue #6738) so the three
                # verbs accept one spelling.
                deck_vars=(
                    parse_deck_options(args.deck_var, LvsError, flag="--deck-var") or {}
                ),
                # `--progress` (issue #4347), same default as `klt extract`:
                # heartbeat only, and only when stderr is not a TTY.
                progress=(
                    args.progress
                    if args.progress is not None
                    else ("heartbeat" if not sys.stderr.isatty() else False)
                ),
                # `--omit-mismatches` (issue #5610), mirroring `klt erc
                # --omit-antenna-tables`.
                omit_mismatches=getattr(args, "omit_mismatches", False),
                # `--omit-net-correspondence` (issue #11147), the passing
                # case's compaction knob.
                omit_net_correspondence=getattr(args, "omit_net_correspondence", False),
            )
        # Issue #5806: the caller's deck-pin assertion, before anything is
        # written or emitted -- a mismatch produces only the error envelope.
        assert_deck_hash(report, args.expect_deck_hash, LvsError)
    except LvsError as exc:
        return emit_error("lvs", _error_message(exc, args.format), args.format)
    except Interrupted as exc:
        return emit_interrupted(exc, args)

    return emit_report(report, args)


def _error_message(exc: LvsError, format: str) -> str:
    """``str(exc)`` as the error line shows it. Under ``--format text`` the
    renderer escapes the fields of a rejected deck option or unknown label
    role (issue #10875). The KLayout worker sends the refusal separately
    because pickle drops the cause chain. Netgen keeps the chain on ``exc``.
    The JSON envelope receives the message as composed."""
    if format == "text":
        return render_deck_option_error(str(exc), exc.refusal or exc)
    return str(exc)


def emit_report(report: dict, args: argparse.Namespace) -> int:
    """Write the ``-o`` / ``--markers`` side files, emit ``report`` and map
    its ``status`` to the exit code -- the tail of a fresh run, shared by the
    local path and the batch path (issue #10076)."""
    write_failure = _write_output(report, args)
    if write_failure is not None:
        return write_failure

    emit_success(report, args.format, _print_text)

    # Unknown/unexpected status can only mean a future additive value this
    # build predates -- never silently report it as a clean `0`.
    return _EXIT_BY_STATUS.get(report["status"], EXIT_MISMATCH)


def _write_output(report: dict, args: argparse.Namespace) -> int | None:
    """Write the ``-o/--output`` file copy and the ``--markers`` database;
    return an exit code only on failure.

    Issue #4984, mirroring ``klt drc -o`` (#4393): an additive copy of the
    envelope, written before emitting so it lands regardless of the verdict's
    exit code and an unwritable path fails with the error envelope. Issue
    #9502: ``--markers PATH`` adds the KLayout report database of the
    located ``net.merged``/``net.split`` entries, written the same way --
    before emitting, failing the run with the error envelope when ``PATH``
    cannot be written.
    """
    if args.output:
        try:
            write_json_file(report, args.output)
        except OSError as exc:
            return emit_error(
                "lvs",
                f"could not write report to '{args.output}': {exc}",
                args.format,
            )
    return _write_markers(report, args)


def _write_markers(report: dict, args: argparse.Namespace) -> int | None:
    """Issue #9502: write the ``--markers`` report database; return an exit
    code only when the path cannot be written (KLayout raises a
    ``RuntimeError`` naming it, which becomes the documented clean error)."""
    path = getattr(args, "markers", None)
    if path is None:
        return None
    try:
        write_net_mismatch_markers(report, path)
    except RuntimeError as exc:
        return emit_error(
            "lvs",
            f"could not write markers to '{path}': "
            f"{str(exc).removesuffix(' in ReportDatabase.save')}",
            args.format,
        )
    return None


def _pin_order_flags_error(args: argparse.Namespace) -> str | None:
    """Why the pin-order ``--check`` flags (issue #9886) cannot apply, or
    ``None`` when they can: both verify recorded digests, so they need cheap
    ``--check`` and have no meaning under ``--rerun``, which re-reads the
    files instead of hashing them."""
    if getattr(args, "pin_order_file", None) is None and not getattr(
        args, "skip_external_pin_order", False
    ):
        return None
    if args.check is None:
        return "--pin-order-file/--skip-external-pin-order require --check <report>"
    if args.rerun:
        return (
            "--pin-order-file/--skip-external-pin-order verify recorded digests "
            "in cheap --check mode; they are not replayed under --rerun"
        )
    return None


def _run_check(args: argparse.Namespace) -> int:
    if args.output is not None:
        return emit_error(
            "lvs",
            "-o/--output cannot be combined with --check: --check emits no "
            "run report to write",
            args.format,
        )
    if getattr(args, "markers", None) is not None:
        return emit_error(
            "lvs",
            "--markers cannot be combined with --check: --markers applies to "
            "a fresh run; --check reads the committed report as-is",
            args.format,
        )
    try:
        if args.rerun:
            result = rerun_lvs_report(
                args.check,
                layout_path=args.layout,
                reference_path=args.reference,
            )
        else:
            result = check_lvs_report(
                args.check,
                layout_path=args.layout,
                reference_path=args.reference,
                pin_order_files=parse_pin_order_file_overrides(
                    getattr(args, "pin_order_file", None)
                ),
                skip_external_pin_order=getattr(args, "skip_external_pin_order", False),
            )
    except LvsError as exc:
        return emit_error(
            "lvs", _error_message(exc, args.format), args.format, carried=exc.carried
        )

    text_renderer = render_rerun_drift if args.rerun else render_check_text
    emit_success(result, args.format, text_renderer)

    return {"match": EXIT_MATCH, "unverifiable": EXIT_INCONCLUSIVE}.get(
        result["status"], EXIT_DRIFTED
    )


def _say(line: str) -> None:
    """Print one line of the text report, each control character in it as a
    visible escape (issue #10580).

    Netlist, layout and request strings reach these lines, so a raw ESC in a
    device class name would drive the terminal and a newline would forge a
    report line. Every caller passes a single line with no break of its own,
    so the whole line is fitted and a later field needs no call of its own."""
    print(escaped(line))


def _print_report_notices(report: dict) -> None:
    """Show optional mismatch-compaction and extraction notices."""
    if report.get("mismatches_omitted"):
        _say("mismatches_omitted: True (--omit-mismatches)")
    if report.get("ignore_devices_in_cells") is not None:
        cells = report.get("ignored_device_cells") or []
        if cells:
            summary = ", ".join(
                f"{c['cell']}={c['devices_dropped']} ({c['instance_count']} inst)"
                for c in cells
            )
            _say(f"ignored_device_cells: {summary}")
        else:
            _say("ignored_device_cells: none matched")
    for warning in report.get("warnings", []):
        _say(f"warning: {warning}")


def _print_excluded_pins(power: dict) -> None:
    """Issue #4363: name each well-layer LEF pin the power check skipped."""
    for excluded in power.get("excluded_pins") or []:
        _say(
            f"  excluded_pin: {excluded['pin']} "
            f"({excluded['instance_count']} instance(s)) -- {excluded['reason']}"
        )
    # Issue #8319: which method answered the n-well body pins it checked.
    method = power.get("well_pin_method")
    if method:
        _say(f"  well_pin_method: {method['method']} ({', '.join(method['pins'])})")
    # Issue #8325: and the substrate-layer body pins.
    method = power.get("substrate_pin_method")
    if method:
        _say(
            f"  substrate_pin_method: {method['method']} ({', '.join(method['pins'])})"
        )


def _print_unmatched_domains(power: dict) -> None:
    """Issue #8996: name each declared power domain the check never exercised."""
    for entry in power.get("unmatched_domains") or []:
        _say(
            f"  unmatched_domains: domains[{entry['index']}] "
            f"{json.dumps(entry['domain'])} (matched no layout-side "
            "instance; nothing was checked for it)"
        )


def _print_text(report: dict) -> None:
    # `layout` is the `{path, scope}` object
    # `env_provenance.repo_relative_path` defines (issue #2659, extended to
    # the klayout-runset engine by issue #5666) -- rendered through the same
    # courtesy helper `klt sim`/`klt pex` use, so the absolute path is never
    # printed even in text mode. `reference` is still the runset request's
    # own verbatim echo (a plain string); `render_path_field` passes such a
    # string through verbatim (issue #5666), so no per-field guard remains.
    _say(f"layout: {render_path_field(report['layout'])}")
    _say(f"reference: {render_path_field(report['reference'])}")
    _say(f"top: {report['top']}")
    # Issue #1205: only printed when the two sides resolved to different top
    # circuits -- the ordinary compare's output is unchanged, but a negative
    # control (a `<cell>_shorted` layout compared against the intact
    # `<cell>`'s reference netlist) says which cell each side actually used.
    if report.get("reference_top") not in (None, report["top"]):
        _say(f"reference top: {report['reference_top']}")
    _say(f"engine: {report['engine']}")
    # Issue #589: only printed when opted in, so the default human output is
    # unchanged -- but a verdict reached under a caller-supplied design
    # tolerance always says so, right next to `status`.
    if report.get("parameter_tolerance") is not None:
        _say(f"parameter_tolerance: {report['parameter_tolerance']}")
    _say(f"status: {report['status']}")
    _say(f"mismatches: {report['mismatch_count']}")
    # Issue #5610: the `--omit-mismatches` note, printed only when the flag
    # was used -- without it, a compacted report's per-entry section is
    # empty and would be indistinguishable from a clean report's tail (the
    # renderer returns early on an empty list, after the counts above).
    _print_report_notices(report)
    # Issue #1132: printed unconditionally (like `mismatches` above), even
    # when 0, so a caller skimming text output can tell "0 mismatches" and
    # "N mismatches, 0 of them errors" apart from "no report at all".
    _say(f"errors: {report['error_count']}")

    counts = report["counts"]
    for kind in ("nets", "devices", "pins"):
        c = counts[kind]
        _say(
            f"  {kind}: layout={c['layout']}  reference={c['reference']}  "
            f"matched={c['matched']}"
        )

    # Issue #1952: the power/ground half of a `gate-level-verilog` compare,
    # printed as its own verdict right under the signal-connectivity one --
    # a text reader who sees only `status: match` would otherwise have no
    # way to tell a signal-only compare from a full one. Printed
    # unconditionally (including `unchecked`, with its reason) for exactly
    # that reason: silence would read as "nothing to report".
    power = report.get("power_connectivity")
    if isinstance(power, dict):
        _say(f"power_connectivity: {power['status']}")
        if power.get("reason"):
            _say(f"  ({power['reason']})")
        # Issue #1978: `expected_nets` naming a pin nothing was observed on
        # matches zero findings and would otherwise print identically to "no
        # such pin exists to worry about" -- name it explicitly so a text
        # reader can tell the two cases apart.
        unchecked_expected = power.get("unchecked_expected_pins") or []
        if unchecked_expected:
            _say(
                "  unchecked_expected_pins: "
                f"{', '.join(unchecked_expected)} (named in "
                "options.power_connectivity.expected_nets but never "
                "observed on any layout-side instance)"
            )
        _print_unmatched_domains(power)
        _print_excluded_pins(power)
        for finding in power["findings"]:
            _say(
                f"  [{finding['severity']}] {finding['rule']}  {finding['description']}"
            )

    category_counts = report["category_counts"]
    if category_counts:
        print()
        _say("category_counts:")
        for category in sorted(category_counts):
            _say(f"  {category}: {category_counts[category]}")

    mismatches = report["mismatches"]
    if not mismatches:
        return

    print()
    for entry in mismatches:
        _say(
            f"[{entry['severity']}] {entry['category']}  ({entry['side']})  "
            f"{entry['description']}"
        )
