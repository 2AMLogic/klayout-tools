"""``klt sim`` command: serialise the PVT corner-sweep report as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/sim.md`` for the full table):
    0 - every corner passed -- ``status`` is ``"pass"``, or ``"pass_partial"``
        (issue #2109's common rollup rule) when every executed check passed
        but requested work was skipped (an unrecognized ``limits`` key, an
        unavailable measurement, an empty corner matrix, ...)
    1 - failed to run at all (bad request, unresolvable netlist/model
        library, unsupported engine, unknown backend) -- returned by ``emit_error`` as
        ``output.ERROR_EXIT_CODE``
    3 - ran successfully, at least one measurement failed a limit
    4 - at least one corner errored (``status: "error"``), at least one
        corner was graded ``inconclusive`` (``status: "inconclusive"`` --
        ``options.fail_on_diagnostic`` named a code the solve emitted, issue
        #2492, or a value fell outside a declared
        ``options.node_voltage_bounds``/``measurements[].plausible_range``,
        issue #2493; either way a number exists but is not a real pass or
        fail), or zero measurements/bounds were actually checked
        (``status: "not_checked"``) -- the sweep is
        incomplete/untrustworthy
(2 is reserved for argparse usage errors, as with every other ``klt`` subcommand.)

Exit codes 3/4 extend drc's precedent (0/1/2/3) rather than reusing 2 -- see
docs/cli/sim.md's "Exit codes" section for the spike's flagged open question.

``--op-lint`` (issue #1718) runs the per-device operating-point sanity lint
(:func:`klayout_tools.op_sanity.run_op_sanity`) on the *same request
document* instead of the corner sweep, and emits that verb's own envelope.
It is a deliberately separate mode rather than an extra key on the sweep
payload: the whole point is to be the cheap *first* thing an agent runs when
a measurement misses, so it must be able to say "fail" on its own exit code
rather than hiding a dead device inside an otherwise-passing sweep report.
Its exit codes keep the sweep's meanings (see ``docs/cli/sim.md``'s
"Operating-point lint" section).
"""

import argparse
import os
import sys
from functools import partial
from typing import Any

from .. import sim_commands, sim_decks
from ..env_provenance import render_path_field
from ..op_sanity import OpSanityError, run_op_sanity
from ..output_lock import OutputLockError
from ..sim import SimError, run_sim
from ..sim_batch_plan import print_dry_run_plan_line
from ..sim_batch_worker_engine_build import portable_batch_report
from ..sim_set import DEFAULT_MAX_IN_FLIGHT, print_set_text, run_sim_set
from .output import EXIT_USAGE_ERROR, emit_error, emit_success
from .sim_job_cancel import _run_job_cancel as _run_job_cancel
from .sim_job_list import run_job_list
from .sim_job_status import _run_job_status as _run_job_status
from .sim_job_text import print_sharded_submit_text
from .sim_measurement_text import print_measurement_head, print_monte_carlo
from .sim_op_lint_text import _print_op_lint_text as _print_op_lint_text
from .sim_pdk_text import _print_pdk as _print_pdk
from .sim_pdk_text import _print_worker_pdk as _print_worker_pdk
from .sim_report_out import _refuse_map_report_out as _refuse_map_report_out
from .sim_report_out import _write_report_out as _write_report_out

EXIT_PASS = 0
EXIT_MEASUREMENT_FAILED = 3
EXIT_CORNER_ERRORED = 4


def _print_dry_run_text(report: dict[str, Any]) -> None:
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


def _reject_single_request_misuse(args: argparse.Namespace) -> int | None:
    """Usage failures of the single-request form of ``klt sim`` (``None`` =
    the arguments are fine)."""
    # A bare ``klt sim`` stays an argparse-style usage failure (stderr,
    # SystemExit(2)). The job-by-id modes (``--job-status`` #5810,
    # ``--cancel`` #4351) need no request; ``--op-lint`` does (it reads it).
    # Presence, not truthiness: an empty id (``--job-status ""``) must still
    # reach the job-id validator and fail as ``batch_job_id_invalid`` (#7651).
    in_job_id_mode = (
        vars(args).get("job_status") is not None or vars(args).get("cancel") is not None
    )
    if getattr(args, "require_pdk_match", None) and (
        in_job_id_mode
        or getattr(args, "list_jobs", False)
        or getattr(args, "op_lint", False)
    ):
        return emit_error(
            "sim",
            "--require-pdk-match applies only to batch corner and deck-list requests",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    needs_request = getattr(args, "op_lint", False) or not in_job_id_mode
    if args.request is None and needs_request and not getattr(args, "list_jobs", False):
        sys.stderr.write(
            "klt sim: error: the following arguments are required: "
            "request (or --batch-set REQUEST...)\n"
        )
        raise SystemExit(2)
    if getattr(args, "max_in_flight", None) is not None:
        return emit_error(
            "sim",
            "--max-in-flight only applies with --batch-set",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    if getattr(args, "retry_interrupted", None) is not None:
        return emit_error(
            "sim",
            "--retry-interrupted only applies with --batch-set",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    if all(getattr(args, a, None) is not None for a in ("pdk_root", "job_status")):
        return emit_error(
            "sim",
            "--pdk-root has no effect with --job-status",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    return _refuse_map_report_out(args)


def run(args: argparse.Namespace) -> int:
    if getattr(args, "batch_set", None) is not None:
        return _run_batch_set(args)
    if (misuse := _reject_single_request_misuse(args)) is not None:
        return misuse
    if getattr(args, "list_jobs", False):
        return run_job_list(args)
    if getattr(args, "op_lint", False):
        return _run_op_lint(args)
    if getattr(args, "cancel", None) is not None:
        return _run_job_cancel(args)
    if getattr(args, "job_status", None) is not None:
        return _run_job_status(args)
    return _run_sweep(args)


def _run_sweep(args: argparse.Namespace) -> int:
    try:
        report = run_sim(
            args.request,
            artifacts_dir=args.outdir,
            backend=args.backend,
            max_workers=args.max_workers,
            hosts=args.hosts,
            budget_s=args.budget_s,
            resume=args.resume,
            plot_dir=args.plot,
            fail_fast_probe=args.fail_fast_probe,
            fail_on_diagnostic=args.fail_on_diagnostic,
            require_pdk_match=getattr(args, "require_pdk_match", None),
            max_units_per_job=args.max_units_per_job,
            max_concurrent_jobs=args.max_concurrent_jobs,
            dry_run=getattr(args, "dry_run", False),
            submit_only=getattr(args, "submit_only", False),
            attach_job_id=getattr(args, "attach_job_id", None),
            capacity_wait_s=getattr(args, "wait_for_capacity", None),
            capacity_retries=getattr(args, "capacity_retries", None),
            command_approvals=getattr(args, "command_approvals", None),
            pdk_root=getattr(args, "pdk_root", None),
            collect_partial=getattr(args, "collect_partial", False),
            timeout_s=getattr(args, "timeout_s", None),
        )
    except (SimError, OutputLockError) as exc:
        return emit_error("sim", str(exc), args.format, code=exc.code)

    report = portable_batch_report(
        report, enabled=getattr(args, "portable_paths", False), backend=args.backend
    )
    if (
        write_failure := _write_report_out(report, args, implicit_outdir=True)
    ) is not None:
        return write_failure
    if report.get("status") == "submitted" and getattr(args, "submit_only", False):
        # Issue #3073: submitted, not run -- there is no verdict to grade.
        submit_renderer = _print_submitted_text
        if report.get("sharded"):  # no single job to name (#9977)
            submit_renderer = partial(print_sharded_submit_text, args=args)
        emit_success(report, args.format, submit_renderer)
        return EXIT_PASS

    if report.get("dry_run"):
        # Issue #3064: a dry run reaching here passed every pre-dispatch
        # check (a failure raised SimError above -> exit 1).
        emit_success(report, args.format, _print_dry_run_text)
        return EXIT_PASS

    deck_mode = report.get("mode") in ("decks", "commands")
    printer = _print_text
    if deck_mode:
        renderer = (
            _print_deck_text if report["mode"] == "decks" else _print_commands_text
        )
        printer = partial(renderer, outdir=_list_outdir(args, report["mode"]))
    emit_success(report, args.format, printer)
    return _exit_code_for(report, deck_mode)


def _list_outdir(args: argparse.Namespace, mode: str) -> str:
    """The real artifacts directory a deck- or command-list run wrote to,
    resolved exactly as ``run_sim`` resolves ``--outdir`` (issue #9226). The
    JSON report's ``outdir`` is the committable ``{path, scope}`` field and
    names no directory outside the request's checkout, so the text
    rendering takes the location from the invocation instead."""
    resolve = (
        sim_commands.resolve_outdir
        if mode == "commands"
        else sim_decks.resolve_deck_outdir
    )
    request_dir = os.path.dirname(os.path.abspath(args.request))
    return os.path.abspath(resolve(args.outdir, request_dir))


def _exit_code_for(report: dict, deck_mode: bool) -> int:
    if deck_mode:
        # Issue #2804: deck-list requests carry no graded measurements, so
        # the 3 ("ran, a limit missed") outcome cannot arise -- the deck
        # verdict is binary. The exit code remains a shortcut derived from
        # the payload's own `status`, which is authoritative.
        return EXIT_CORNER_ERRORED if report["status"] != "pass" else EXIT_PASS
    # Issues #2492 + #2493: `"inconclusive"` joins `"error"`/`"not_checked"`
    # at exit 4, not the `EXIT_PASS` a status matching neither branch below
    # would otherwise fall through to -- a solve this run will not vouch for
    # is exactly as untrustworthy for grading purposes as a corner that
    # errored outright, and must not exit clean.
    if report["status"] in {"error", "not_checked", "inconclusive"}:
        return EXIT_CORNER_ERRORED
    if report["status"] == "fail":
        return EXIT_MEASUREMENT_FAILED
    return EXIT_PASS


def _print_submitted_text(report: dict) -> None:
    print(f"submitted: {report['job_id']}  units: {report['unit_count']}")
    print(f"job: {report['job_uri']}  launched_at: {report['launched_at']}")
    print(f"poll with: klt sim <request> --job-status {report['job_id']}")


def _run_batch_set(args: argparse.Namespace) -> int:
    """Submit a request set. Validation and usage failures return 1 and 2;
    a completed or partial set returns its worst member exit code."""
    conflicts = [
        flag
        for flag, value in (
            ("a positional request", args.request),
            ("--attach", getattr(args, "attach_job_id", None)),
            ("--plot", args.plot),
            ("--op-lint", getattr(args, "op_lint", False)),
            ("--submit-only", getattr(args, "submit_only", False)),
            ("--job-status", getattr(args, "job_status", None)),
            ("--cancel", getattr(args, "cancel", None)),
            ("--list-jobs", getattr(args, "list_jobs", False)),
            ("--require-pdk-match", getattr(args, "require_pdk_match", None)),
            ("--pdk-root", getattr(args, "pdk_root", None)),
            ("--timeout-s", getattr(args, "timeout_s", None)),
        )
        if value is not None and value is not False and value != ""
    ]
    if conflicts:
        return emit_error(
            "sim",
            f"--batch-set cannot be combined with {conflicts[0]}",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    if args.backend not in (None, "batch"):
        return emit_error(
            "sim",
            f"--batch-set always uses the batch backend (got --backend {args.backend})",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    limit = DEFAULT_MAX_IN_FLIGHT if args.max_in_flight is None else args.max_in_flight
    try:
        report = run_sim_set(
            args.batch_set,
            outdir=args.outdir,
            portable_paths=getattr(args, "portable_paths", False),
            aggregate_path=getattr(args, "report_out", None),
            max_in_flight=limit,
            capacity_retries=args.capacity_retries or 0,
            member_capacity_retries=args.capacity_retries,
            retry_interrupted=getattr(args, "retry_interrupted", None) or 0,
            max_workers=args.max_workers,
            hosts=args.hosts,
            budget_s=args.budget_s,
            resume=args.resume,
            fail_fast_probe=args.fail_fast_probe,
            fail_on_diagnostic=args.fail_on_diagnostic,
            max_units_per_job=args.max_units_per_job,
            max_concurrent_jobs=args.max_concurrent_jobs,
            capacity_wait_s=getattr(args, "wait_for_capacity", None),
            dry_run=getattr(args, "dry_run", False),
            collect_partial=bool(getattr(args, "collect_partial", False)),
        )
    except SimError as exc:
        return emit_error("sim", str(exc), args.format, code=exc.code)

    if (write_failure := _write_report_out(report, args)) is not None:
        return write_failure
    emit_success(report, args.format, print_set_text)
    return max((r["exit_code"] for r in report["requests"]), default=EXIT_PASS)


def _run_op_lint(args: argparse.Namespace) -> int:
    """``klt sim --op-lint``: the operating-point sanity lint mode (#1718).

    Same request document, same exit-code vocabulary, different question --
    see this module's docstring.
    """
    try:
        report = run_op_sanity(
            args.request, corner=args.op_lint_corner, pdk_root=args.pdk_root
        )
    except OpSanityError as exc:
        return emit_error("sim", str(exc), args.format)

    emit_success(report, args.format, _print_op_lint_text)

    if report["status"] == "error":
        return EXIT_CORNER_ERRORED
    if report["error_count"] > 0:
        return EXIT_MEASUREMENT_FAILED
    return EXIT_PASS


def _print_commands_text(report: dict, *, outdir: str) -> None:
    """Text courtesy rendering for a command-list report (issue #4443).
    ``outdir`` is the real artifacts directory (issue #9226): the report's
    own `outdir` is the committable `{path, scope}` field."""
    print(f"mode: {report['mode']}")
    print(f"status: {report['status']}")
    print(
        f"units: {report['unit_count']}  passed: {report['passed']}  "
        f"errored: {report['errored']}  timed_out: {report['timed_out']}"
    )
    print(f"outdir: {outdir}")
    remote = report["environment"].get("remote")
    if remote:
        print(
            f"remote: {remote.get('provider', 'remote')} "
            f"job {remote.get('job_id', '-')}"
        )
    for unit in report["units"]:
        exit_desc = "-" if unit["exit_code"] is None else str(unit["exit_code"])
        print(f"  {unit['id']} [{unit['status']}] exit={exit_desc}  {unit['stdout']}")
        for diagnostic in unit["diagnostics"]:
            print(
                f"    diagnostic: {diagnostic['severity']} "
                f"{diagnostic['code']} - {diagnostic['message']}"
            )
        if unit["missing_outputs"]:
            print(f"    missing outputs: {', '.join(unit['missing_outputs'])}")


def _print_deck_text(report: dict, *, outdir: str) -> None:
    """Text courtesy rendering for a deck-list report (issue #2804): one
    line per unit -- id, status, exit code, and where its streams landed --
    after the same summary shape the corner renderer opens with. Stream and
    output paths in the report are relative to `outdir`; the real absolute
    directory (``outdir``, issue #9226 -- the report's own field is the
    committable `{path, scope}` shape) is printed once so a reader can
    compose them."""
    print(f"mode: {report['mode']}")
    print(f"status: {report['status']}")
    print(
        f"units: {report['unit_count']}  "
        f"passed: {report['passed']}  "
        f"errored: {report['errored']}  "
        f"timed_out: {report['timed_out']}"
    )
    env = report["environment"]
    print(f"engine: {env['engine']} {env['engine_version'] or '-'}")
    print(f"outdir: {outdir}")
    if env.get("resume"):
        print(f"resume: skipped {env['resume']['resumed_units']} complete unit(s)")
    if env.get("remote"):
        remote = env["remote"]
        provider = remote.get("provider", "remote")
        instance = remote.get("instance_type") or "-"
        print(f"remote: {provider} {instance}")
    for unit in report["units"]:
        exit_desc = "-" if unit["exit_code"] is None else str(unit["exit_code"])
        resumed_tag = " (resumed)" if unit.get("resumed") else ""
        print(
            f"  {unit['id']} [{unit['status']}]{resumed_tag} exit={exit_desc} "
            f"duration={unit['duration_s']}s  {unit['stdout']}"
        )
        for diagnostic in unit["diagnostics"]:
            print(
                f"    diagnostic: {diagnostic['severity']} "
                f"{diagnostic['code']} - {diagnostic['message']}"
            )
        if unit["missing_outputs"]:
            print(f"    missing outputs: {', '.join(unit['missing_outputs'])}")


def _print_text(report: dict) -> None:
    # Issue #1261: `netlist` is the `{path, scope}` shape
    # `env_provenance.repo_relative_path` defines -- `render_path_field` is
    # the same courtesy-rendering helper `klt env-provenance`'s own text
    # output uses, so a path outside the repo never prints an absolute path
    # here either.
    print(f"netlist: {render_path_field(report['netlist'])}")
    print(f"status: {report['status']}")
    print(
        f"corners: {report['corner_count']}  "
        f"passed: {report['passed']}  "
        f"failed: {report['failed']}  "
        f"errored: {report['errored']}  "
        # Issues #2492 + #2493: always shown (`0` unless the request declared
        # `options.fail_on_diagnostic` or a plausibility bound) so the four
        # counts on this line always add up to `corners:` -- a reader must
        # never have to work out which corners the summary silently dropped.
        f"inconclusive: {report['inconclusive']}"
    )

    env = report["environment"]
    print(f"engine: {env['engine']} {env['engine_version'] or '-'}")
    # Issue #1274: `models_lib` is the same `{path, scope}` shape as
    # `netlist` above -- rendered through the shared helper so a PDK outside
    # the repo prints `<outside repo>`, never an absolute home path.
    print(f"models_lib: {render_path_field(env['models_lib'])}")
    _print_pdk(report)
    _print_worker_pdk(report)

    budget = env.get("budget")
    if budget is not None:
        print(
            f"budget: {budget['elapsed_s']}s / {budget['wall_clock_budget_s']}s  "
            f"exceeded={budget['exceeded']}  skipped={budget['corners_skipped']}"
        )
    if env.get("orphaned"):
        print("orphaned: launching process exited; sweep stopped early")
    probe = env.get("fail_fast_probe")
    if probe is not None:
        print(
            f"fail_fast_probe: rate={probe['measured_rate_s_per_s']:.4g}s/s"
            f"{'(upper bound)' if probe['rate_is_upper_bound'] else ''}  "
            f"estimated_wall_s={probe['estimated_wall_s']:.4g}  "
            f"timeout_s={probe['timeout_s']:g}  abort={probe['abort']}"
        )
    resume = env.get("resume")
    if resume is not None:
        print(
            f"resume: reused {resume['resumed_corners']} checkpointed corner(s)  "
            f"checkpoint_retained={resume['checkpoint_retained']}  "
            f"path={render_path_field(resume['checkpoint_path'])}"
        )

    plots = report.get("plots")
    if plots is not None:
        # Issue #1723 (`--plot`): additive/optional -- only present at all
        # when `--plot` was requested.
        print(f"plots: {len(plots)} SVG(s) written")

    measurements = report["measurements"]
    if measurements:
        print()
        print("measurements:")
        for m in measurements:
            print_measurement_head(m, report["corners"])
            plot = m.get("plot")
            if plot is not None:
                # Issue #1723: name the SVG next to the failing measurement
                # so an agent (or a human) knows exactly what to open.
                print(f"    plot: {plot}")
            print_monte_carlo(m.get("monte_carlo"))

    corners = report["corners"]
    if not corners:
        return

    print()
    for corner in corners:
        runtime = corner["runtime_s"]
        print(f"{corner['corner_id']}  [{corner['status']}]  runtime={runtime}s")
        for diag in corner["diagnostics"]:
            print(f"    diagnostic: {diag['code']} - {diag['message']}")
