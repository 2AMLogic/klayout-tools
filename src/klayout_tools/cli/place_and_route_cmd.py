"""``klt place-and-route`` command: serialise the OpenROAD place-and-route
report as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/place-and-route.md`` for the full table):
    0 - place-and-route reached (at least) the requested target_stage
        (for a `pdk.rebuild_corners` request: in every corner); `status` is
        `"ok"`, or `"ok_partial"` when OpenROAD skipped a technology-LEF
        rule (issue #10982)
    1 - confirmed open routing (emits full report), or failed to run
        (bad request, unresolvable netlist/PDK/LEF, a
        floorplan spec with more than one method set, or an OpenROAD engine
        error that stops the run before reaching the requested
        target_stage) -- returned by ``emit_error`` as
        ``output.ERROR_EXIT_CODE``; also a `pdk.rebuild_corners` request in
        which any corner's unit failed (the aggregated report is still
        emitted, with the failure in that corner's `corner_runs` entry)
    3 - ``--check`` only: the committed report no longer reproduces
        (``status: "drifted"``)
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand. Timing slack and violation counts are reported measurements.)

``--eco <eco.json>`` (issue #11364) repairs an already-routed ODB or DEF from
a caller-listed edit set inside one incremental global-route session and
reports the repaired design -- ``place_and_route_eco_cmd`` owns the flag;
exit ``0`` only for a repair that legalized, rerouted clean and was
measured, ``1`` for a refusal, a failed repair or an engine error. See
``docs/cli/place-and-route.md``, "Incremental post-route repair (--eco)".

``--from-def <DEF> [--gds <GDS>]`` (issue #7721, extended by #11569) runs
only the DEF→GDS merge on a committed routed DEF -- ``place_and_route_
merge_only`` owns the run; with ``--gds``, the response also records that
the DEF describes that committed GDS and carries the PDN facts measured from
the DEF, the evidence ``klt signoff`` grades as T1 item 11's PDN branch.
See ``docs/cli/place-and-route.md``, "T1 item-11 evidence from a committed
routed DEF".

``--check <report>`` (issue #2224) switches this verb from running a fresh
flow to *verifying a previously committed one* still reproduces from the
request given positionally -- see ``docs/cli/place-and-route.md``,
"--check". Cheap mode (default): re-resolve and re-hash the request's
gate-level netlist and liberty and compare against the recorded
``provenance`` digests, no OpenROAD run. Full mode (``--check <report>
--rerun``): actually re-run the flow and diff verdict-bearing fields.
"""

import argparse
from collections.abc import Collection

from .. import _warn
from .._broken_pipe import print_diagnostic
from ..output_lock import OutputLockError
from ..place_and_route import (
    PlaceAndRouteError,
    check_place_and_route_report,
    rerun_place_and_route_report,
    run_place_and_route,
)
from ..place_and_route_base import format_warning_line
from ..place_and_route_lef_warnings import SUCCESS_STATUSES
from ..place_and_route_merge_only import run_merge_from_def
from ._batch_parser_args import add_wait_for_capacity_arg
from .output import emit_error, emit_success, render_check_text, render_rerun_drift
from .place_and_route_async_cmd import add_async_arguments, handle_async_flags
from .place_and_route_eco_cmd import add_eco_argument, eco_conflict, run_eco_command
from .place_and_route_from_def_text import print_from_def_text
from .place_and_route_search_cmd import print_search_text
from .sta_cmd import FMAX_CAVEAT

#: Aliases for the --check/--rerun outcome (issue #2224) -- the same 0/3
#: split `klt drc --check` uses. Fresh runs use 0 and 1, so 3
#: is unambiguous here: it means, and only means, "the committed report no
#: longer reproduces".
EXIT_MATCH = 0
EXIT_DRIFTED = 3

#: Appended to the shared flow-verb `--rerun` help (parser.py passes it as
#: `_add_flow_verify_args`'s `rerun_extra`): the two exclusions only this
#: verb applies to the diff (issue #5863). A lint-clean committed report has
#: its output paths scrubbed (repo-relative / `~/` / `$PDK_ROOT/...`, what
#: `env-provenance lint-envelope` requires), so the raw fresh envelope's
#: absolute paths must not read as drift.
RERUN_HELP_EXTRA = (
    "Output-path fields (odb_path/def_path/gds_path/verilog_path/unrouted_def_path, "
    "layer_map.path, netlist and provenance.deck.path envelopes, "
    "corner_runs[].output_dir, macros[].lef/.lib, spef_sta.spef_path/"
    ".sdf_path/.rules_path) compare by file name only, so a path-scrubbed committed "
    "report still matches; provenance.pdk.source is excluded as resolution "
    "provenance (issue #5863), and odb_content_hash as one run's byte "
    "identity (issue #11872)"
)


def add_shared_arguments(parser: argparse.ArgumentParser) -> None:
    """Register ``klt place-and-route``'s non-positional run flags.

    ``--threads`` (engine threads), ``--from-def`` (issue #7721: run only
    the DEF->GDS merge on a committed routed DEF), ``--gds`` (issue #11569:
    with ``--from-def``, the committed GDS the DEF is shown to describe, for
    T1 item 11's PDN evidence), ``--eco`` (issue #11364:
    repair a routed database from a caller-listed edit set, incrementally)
    and ``--wait-for-capacity`` (issue #9692: the shared batch capacity
    wait) -- the flags this verb's own module owns, registered in one place
    so ``parser.py``'s verb wiring stays a single call.
    """

    def argument(value: str) -> int | str:
        # Preserve invalid tokens so all modes emit the same JSON request error.
        try:
            return int(value) if value.isascii() and value.isdecimal() else value
        except ValueError:
            return value

    parser.add_argument(
        "--threads",
        type=argument,
        metavar="N|max",
        help="OpenROAD threads per process (overrides request.threads, default 1)",
    )
    parser.add_argument(
        "--from-def",
        dest="from_def",
        metavar="DEF",
        default=None,
        help=(
            "run only the DEF->GDS merge on an existing routed DEF "
            "(issue #7721): resolve the LEF/GDS views from the request, "
            "run the merge-time repair passes (min-area, via-pad trim with "
            "tip_check/router_fill_scan, power-stack) on that routing, and "
            "write <top>_from_def.gds under the stage root -- no OpenROAD "
            "stage, stage ODB or commit record needed, so a committed "
            "routed stream can be re-graded on a later pin. Not combinable "
            "with --check/--rerun/--resume/--backend. See "
            "docs/cli/place-and-route.md, 'Merging a committed routed DEF "
            "(--from-def)'"
        ),
    )
    parser.add_argument(
        "--gds",
        dest="gds",
        metavar="GDS",
        default=None,
        help=(
            "with --from-def (issue #11569): the committed GDS the routed "
            "DEF is asserted to describe. Hashed and read only; the response "
            "records whether the DEF's placed components are that GDS's "
            "instances (from_def.gds.matches_def) beside the PDN facts "
            "measured from the DEF (power), so 'klt signoff' can grade T1 "
            "item 11 for the existing GDS without a reroute. See docs/cli/"
            "place-and-route.md, 'T1 item-11 evidence from a committed "
            "routed DEF'"
        ),
    )
    parser.add_argument(
        "--erc-spec",
        dest="erc_spec",
        metavar="SPEC",
        default=None,
        help=(
            "with --from-def --gds (issue #11569): the 'klt erc' spec of that "
            "GDS. Its labelled connectivity records which supply each power "
            "strap is on (from_def.gds.supply_bound_nets), which 'klt signoff' "
            "item 11 requires; cite the 'klt erc' report run with this spec"
        ),
    )
    add_eco_argument(parser)
    add_wait_for_capacity_arg(
        parser,
        "The budget applies to each unit's launch (one per "
        "`pdk.rebuild_corners` corner), and to --submit-only's one launch. "
        "Refused for a local run, with --check unless --rerun, and with "
        "--attach or --job-status, which launch nothing (issues #9692, "
        "#9761).",
    )
    add_async_arguments(parser)


def _capacity_wait_conflict(args: argparse.Namespace) -> str | None:
    """Why ``--wait-for-capacity`` would be accepted and ignored here (issue
    #9692): the invocations that launch no fleet job. A local backend is
    refused later, once the run has resolved which backend it uses."""
    if getattr(args, "wait_for_capacity", None) is None:
        return None
    if args.from_def is not None:
        return "--wait-for-capacity cannot be combined with --from-def"
    if args.check is not None and not args.rerun:
        return (
            "--wait-for-capacity needs --rerun with --check: a cheap --check "
            "launches nothing, so there is no capacity to wait for"
        )
    return None


def _route_checkpoint_conflict(args: argparse.Namespace) -> str | None:
    """Why ``--route-checkpoint`` is refused here (issue #11979): it names
    work only a stage-running ``--resume`` invocation does."""
    if getattr(args, "route_checkpoint", None) is None:
        return None
    for flag, active in (
        ("--from-def", args.from_def is not None),
        ("--check", args.check is not None),
        ("--rerun", bool(args.rerun)),
    ):
        if active:
            return f"--route-checkpoint cannot be combined with {flag}"
    if not args.resume:
        return (
            "--route-checkpoint requires --resume: the earlier stages are "
            "reused and the route stage finishes from the checkpoint"
        )
    return None


def _gds_conflict(args: argparse.Namespace) -> str | None:
    """Why ``--gds``/``--erc-spec`` are refused here (issue #11569): they name
    work only the ``--from-def`` merge does."""
    for flag in ("gds", "erc_spec"):
        if getattr(args, flag, None) is not None and args.from_def is None:
            return f"--{flag.replace('_', '-')} requires --from-def"
    return None


def run(args: argparse.Namespace) -> int:
    conflict = (
        eco_conflict(args)
        or _gds_conflict(args)
        or _route_checkpoint_conflict(args)
        or _capacity_wait_conflict(args)
    )
    if conflict is not None:
        return emit_error("place-and-route", conflict, args.format)

    if args.eco is not None:
        return run_eco_command(args)

    handled = handle_async_flags(args, _emit_fresh_run_report)
    if handled is not None:
        return handled

    if args.from_def is not None:
        return _run_from_def(args)

    if args.check is not None:
        if args.resume:
            return emit_error(
                "place-and-route",
                "--resume cannot be combined with --check",
                args.format,
            )
        return _run_check(args)

    if args.rerun:
        return emit_error(
            "place-and-route", "--rerun requires --check <report>", args.format
        )

    try:
        with _warn.record() as announced:
            report = run_place_and_route(
                args.request,
                threads=getattr(args, "threads", None),
                pdk_variant=args.pdk,
                pdk_root=args.pdk_root,
                backend=args.backend,
                resume=args.resume,
                route_checkpoint=args.route_checkpoint,
                capacity_wait_s=getattr(args, "wait_for_capacity", None),
            )
    except PlaceAndRouteError as exc:
        return _emit_flow_error(exc, args.format)
    except OutputLockError as exc:
        return emit_error("place-and-route", str(exc), args.format, code=exc.code)

    return _emit_fresh_run_report(report, args.format, announced)


def _emit_fresh_run_report(
    report: dict, fmt: str, announced: Collection[str] = ()
) -> int:
    """Emit a fresh run's report and derive its exit code: the response's own
    `warnings` list goes to stderr in *both* formats (issue #2086 -- a run
    that placed no tapcells, no PDN and no fillers completes, exits 0, and
    its output looks exactly like data, so the complaint has to be visible
    to an operator who never opens the JSON; stderr, not stdout, keeps
    `--format json`'s stdout a single parseable document), and a
    `pdk.rebuild_corners` report fails the command when any corner unit
    failed while still emitting the aggregated report (issue #3507, each
    unit's warnings corner-prefixed, the aggregate's own -- issue #10155's
    unresolved engine version -- unprefixed).

    A report with no ``status`` is not a report (issue #9493): it is refused
    *before* anything reaches stdout, so an empty or truncated payload can
    never be read as success by a caller that checks only the exit code or
    only stdout.
    """
    if not isinstance(report.get("status"), str):
        return emit_error(
            "place-and-route",
            "the run produced a report with no `status` field; treating it as "
            "failed instead of emitting it",
            fmt,
            code="report_missing_status",
        )
    emit_success(report, fmt, _print_text)
    corner_runs = report.get("corner_runs")
    for run in [report, *(corner_runs or [])]:
        corner = run.get("corner") if corner_runs else None
        for warning in run.get("warnings", ()):
            line = format_warning_line(warning, corner)
            if line not in announced:
                print_diagnostic(line)

    return 0 if report["status"] in SUCCESS_STATUSES else 1


def _emit_flow_error(exc: PlaceAndRouteError, fmt: str) -> int:
    """``emit_error`` carrying the batch backend's ``code``/``details``
    (issue #3518); both are ``None`` for every local failure."""
    return emit_error(
        "place-and-route", str(exc), fmt, code=exc.code, details=exc.details
    )


def _run_from_def(args: argparse.Namespace) -> int:
    """``--from-def <routed.def>`` (issue #7721): run only the DEF→GDS merge
    on a committed routed DEF -- no OpenROAD stage, no ODB/commit record.

    Mutually exclusive with the flow-verification (``--check``/``--rerun``),
    resume (``--resume``) and dispatch (``--backend``) flags: each names work
    only a stage-running invocation can do.
    """
    conflicts = [
        flag
        for flag, active in (
            ("check", args.check is not None),
            ("rerun", bool(args.rerun)),
            ("resume", bool(args.resume)),
            ("backend", args.backend is not None),
        )
        if active
    ]
    if conflicts:
        return emit_error(
            "place-and-route",
            f"--from-def cannot be combined with --{conflicts[0]}",
            args.format,
        )
    try:
        report = run_merge_from_def(
            args.request,
            args.from_def,
            gds=args.gds,
            erc_spec=args.erc_spec,
            pdk_variant=args.pdk,
            pdk_root=args.pdk_root,
        )
    except PlaceAndRouteError as exc:
        return _emit_flow_error(exc, args.format)
    except OutputLockError as exc:
        return emit_error("place-and-route", str(exc), args.format, code=exc.code)

    emit_success(report, args.format, print_from_def_text)
    for warning in report["warnings"]:
        print_diagnostic(format_warning_line(warning, None))
    return 0


def _run_check(args: argparse.Namespace) -> int:
    """`--check <report>` (and `--rerun`): verify committed flow evidence
    against the request still on disk (issue #2224).

    The positional `request` stays *required*: a `klt place-and-route` report
    echoes its output artifacts and provenance hashes but never the request
    that produced it. See `_report_verify.py`'s module docstring.
    """
    try:
        if args.rerun:
            result = rerun_place_and_route_report(
                args.check,
                args.request,
                threads=getattr(args, "threads", None),
                pdk_variant=args.pdk,
                pdk_root=args.pdk_root,
                backend=args.backend,
                capacity_wait_s=getattr(args, "wait_for_capacity", None),
            )
        else:
            result = check_place_and_route_report(
                args.check,
                args.request,
                threads=getattr(args, "threads", None),
                pdk_variant=args.pdk,
                pdk_root=args.pdk_root,
            )
    except PlaceAndRouteError as exc:
        return _emit_flow_error(exc, args.format)
    except OutputLockError as exc:
        return emit_error("place-and-route", str(exc), args.format, code=exc.code)

    text_renderer = render_rerun_drift if args.rerun else render_check_text
    emit_success(result, args.format, text_renderer)

    return EXIT_MATCH if result["status"] == "match" else EXIT_DRIFTED


def _print_corner_runs_text(report: dict) -> None:
    """`--format text` rendering of a `pdk.rebuild_corners` report (#3507)."""
    print(f"engine: {report['engine']} {report['engine_version'] or ''}".rstrip())
    print(f"hdl_toplevel: {report['hdl_toplevel']}")
    print(f"status: {report['status']}")
    print()
    print("corner_runs:")
    for run in report["corner_runs"]:
        line = f"  {run['corner']}: {run['status']}"
        if run["status"] in SUCCESS_STATUSES:
            line += f", worst_slack_ns={run['worst_slack_ns']}"
        else:
            line += f", error={run['error']}"
        print(f"{line} ({run['output_dir']})")


def _print_text(report: dict) -> None:
    if "corner_runs" in report:
        _print_corner_runs_text(report)
        return
    if "utilization_search" in report:
        # Issue #11291: a `request.utilization_search` report.
        print_search_text(report)
        return
    print(f"engine: {report['engine']} {report['engine_version'] or ''}".rstrip())
    print(f"hdl_toplevel: {report['hdl_toplevel']}")
    print(f"status: {report['status']}")
    print(f"stage_reached: {report['stage_reached']}")
    print(f"seed: {report['seed']}")
    if "resume" in report:
        resumed = report["resume"]["resumed_stages"]
        print(f"resumed_stages: {', '.join(resumed) if resumed else '(none)'}")
    print()
    print(f"die_area_um2: {report['die_area_um2']}")
    print(f"core_area_um2: {report['core_area_um2']}")
    print(f"utilization_pct: {report['utilization_pct']}")
    print(f"wirelength_um: {report['wirelength_um']}")
    print(f"worst_slack_ns: {report['worst_slack_ns']}")
    print(f"total_negative_slack_ns: {report['total_negative_slack_ns']}")
    # Issue #7522: qualify a numeric `fmax_mhz` the same way `klt sta`'s
    # `_print_slack_fields` does (#7005) -- both commands derive the figure
    # from OpenROAD's `timing__fmax`, which excludes opposite-edge paths.
    # `None` (no measurement) and the JSON field stay unqualified.
    fmax = report["fmax_mhz"]
    caveat = "" if fmax is None else FMAX_CAVEAT
    print(f"fmax_mhz: {fmax}{caveat}")
    print(f"setup_violation_count: {report['setup_violation_count']}")
    print(f"hold_violation_count: {report['hold_violation_count']}")
    print(f"estimated_power_mw: {report['estimated_power_mw']}")
    print(f"clock_skew_ns: {report['clock_skew_ns']}")

    stages = report["stages"]
    if stages:
        print()
        print("stages:")
        for stage in stages:
            fields = ", ".join(
                f"{key}={value}" for key, value in stage.items() if key != "name"
            )
            print(f"  {stage['name']}: {fields}")

    # Issue #2086, suggestion 3: the placed power-delivery counts appear in
    # the run summary *regardless* of whether they are a problem, so a
    # power-less run is visible in the artifact rather than only in the
    # absence of a complaint. `null` counts (unavailable evidence) render as
    # `unknown`, never as `0`.
    placed = report["power"]["placed"]
    print()
    print(f"power delivery ({placed['status']}, evidence: {placed['evidence']}):")
    for label, key in (
        ("tapcells", "tapcells"),
        ("endcaps", "endcaps"),
        ("fillers", "fillers"),
    ):
        value = placed[key]
        print(f"  {label}: {'unknown' if value is None else value}")
    nets = placed["special_nets"]
    if nets is None:
        print("  pdn_special_nets: unknown")
    else:
        print(f"  pdn_special_nets: {len(nets)}")
        for net in nets:
            print(
                f"    {net['name']}: {net['followpin_segments']} followpin, "
                f"{net['stripe_segments']} stripe, {net['vias']} via"
            )

    print()
    print(f"def_path: {report['def_path']}")
    print(f"gds_path: {report['gds_path']}")
    print(f"verilog_path: {report['verilog_path']}")
