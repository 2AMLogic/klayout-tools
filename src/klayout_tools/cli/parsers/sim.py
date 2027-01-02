"""Register the arguments for ``klt sim``."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import sim_check_cmd
from .._batch_parser_args import add_wait_for_capacity_arg
from ..sim_find_completed import add_store_read_args
from ..sim_retry_args import add_resume_args
from ..sim_submit_args import add_submit_only_args
from .sim_check import add_sim_check_args


def add_sim_parser(
    subparsers: argparse._SubParsersAction,
    _add_pdk_args: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
    _record_request_argv_flags: Callable[..., Any],
) -> None:
    """Register the sim verb for headless SPICE corner sweeps."""
    sim_parser = subparsers.add_parser(
        "sim",
        help="run a headless SPICE PVT corner matrix (ngspice)",
        description=(
            "Run a SPICE process/voltage/temperature corner matrix declared "
            "by a request JSON file and report per-corner measurement "
            "pass/fail as structured data. Invokes `ngspice -b` as a "
            "subprocess, one process per corner -- see "
            "docs/design/spice-corner-runner-spike.md for the design and "
            "docs/cli/sim.md for the request/response contract."
        ),
    )
    sim_parser.add_argument(
        "request",
        nargs="?",
        default=None,
        help="path to a klt sim request JSON file (or use --batch-set)",
    )
    sim_parser.add_argument(
        "--batch-set",
        dest="batch_set",
        nargs="+",
        metavar="REQUEST",
        default=None,
        help=(
            "submit several independent request files to the batch fleet in one "
            "invocation (issue #2869) instead of the single positional request: at "
            "most --max-in-flight run at once, the rest queue, and one aggregate JSON "
            "envelope reports every request. Each member gets its own directory under "
            "-o named after the request stem (a trailing `.request.json` is stripped); "
            "read `requests[].report` from the envelope to locate a member's report. "
            "Always backend `batch`; never falls back to local ngspice. See "
            "docs/cli/sim.md 'Submitting a set of requests'."
        ),
    )
    sim_parser.add_argument(
        "--max-in-flight",
        dest="max_in_flight",
        type=int,
        default=None,
        help="with --batch-set, how many requests are in flight at once (default: 4)",
    )
    sim_parser.add_argument(
        "--capacity-retries",
        dest="capacity_retries",
        type=int,
        default=None,
        help=(
            "with --batch-set, re-submit a request refused for fleet capacity "
            "(batch_no_capacity / batch_concurrency_cap) up to N more times "
            "with doubling backoff (default: 0, off); on a sharded request "
            "(each sharded corner --batch-set member too), re-run the shards "
            "lost to a capacity refusal in up to N more passes once the other "
            "shards finish, each with a fresh --wait-for-capacity budget "
            "(default: 3; 0 turns it off). A split deck-list --batch-set "
            "member has no passes of its own, only the re-submit above. "
            "Re-submitting a member whose returned report carries the refusal "
            "(as a split deck list's does), with --resume too, needs a fleet "
            "provisioner with queued-only withdrawal (cancel-queued); without "
            "it the member ends after that attempt, keeping finished results "
            "and job ids. Other failures are never retried (issues #3520, "
            "#5567, #9725, #12109)"
        ),
    )
    sim_parser.add_argument(
        "--retry-interrupted",
        dest="retry_interrupted",
        type=int,
        default=None,
        help=(
            "with --batch-set, resume a request whose Spot instance the fleet "
            "reclaimed mid-run (its units report batch_job_interrupted) up to N "
            "more times with doubling backoff, re-running only that request "
            "with --resume from its own directory (finished requests are "
            "untouched; default: 0, off); no other failure is retried "
            "(issue #9310)"
        ),
    )
    add_submit_only_args(sim_parser)
    add_wait_for_capacity_arg(
        sim_parser,
        "Also applies with --submit-only (issue #3564). With --batch-set, "
        "applies to each member. Ignored with a notice with --attach and "
        "--find-completed. See docs/cli/sim.md.",
    )
    sim_parser.add_argument(
        "--job-status",
        metavar="JOB_ID",
        help=(
            "read one batch job's state by id (one status.json read; "
            "state `pending` before the instance writes one) and exit. "
            "The positional request, when given, supplies the "
            "bucket/region/profile; without one they resolve from the "
            "KLT_BATCH_* environment and the fleet batch-fleet.env "
            "(issue #5810). Submits and launches nothing. Unit counts "
            "are not published by the fleet and are not reported. See "
            "docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--require-pdk-match",
        action="store_true",
        default=None,
        help="require the batch worker's PDK revision stamp to match",
    )
    add_store_read_args(sim_parser)
    sim_parser.add_argument(
        "--cancel",
        metavar="JOB_ID_OR_MANIFEST",
        help=(
            "cancel one batch job by id through 2am's batch-fleet-provision.sh cancel "
            "--apply: its pending/running fleet instances are terminated and the job's "
            "status.json reports cancelled, while its S3 prefix and partial results "
            "are left in place (issue #4351). The positional request, when given, "
            "supplies the bucket/region/profile; without one they resolve from the "
            "KLT_BATCH_* environment and the fleet batch-fleet.env. The bucket and "
            "jobs prefix must match that file. --dry-run conflicts with --cancel. A "
            "refusal saying nothing to cancel has error.code "
            "batch_cancel_nothing_to_cancel; a finished job's refusal has none. A "
            "batch-shards.json path instead cancels, one at a time, each submitted, "
            "launching or launched job still eligible in the map, skipping jobs "
            "cleared for replacement, and records each outcome (issue #12375). With "
            "the request, repeat the split and override flags of the submit. A "
            "set-manifest.json (bare name or path) instead cancels every job a stopped "
            "--batch-set lists, retries and shards included, and records each outcome "
            "(issue #12616): klt sim --cancel out/set-manifest.json. The resolved "
            "fleet must match the members' batch receipts and shard maps. For either "
            "file, a repeat skips jobs recorded cancelled or finished and sends the "
            "cancel again for every other one. Exit 0 when every job is settled and "
            "recorded, else 4. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "-o",
        "--outdir",
        default=None,
        help=(
            "override where per-corner logs/rawfiles are written when the request sets "
            "options.keep_artifacts (default: a `.klt/sim/` directory next to the "
            "request file, shared by every request in that directory: one run owns "
            "<dir> at a time and one batch receipt lives there, so give requests run "
            "from one directory a distinct -o each and attach each job with the same "
            "-o, issue #11323). Without --report-out, a completed run also writes its "
            "report envelope to <dir>/report.json (issue #5776); --report-out chooses "
            "another path instead and wins when given. With --batch-set, -o is instead "
            "the parent of one directory per member, named after its request's stem (a "
            "trailing `.request.json` is stripped); `requests[].report` in the "
            "aggregate envelope is the authoritative path to each member's report. See "
            "docs/cli/sim.md 'Submitting a set of requests'."
        ),
    )
    sim_parser.add_argument(
        "--backend",
        default=None,
        help=(
            "execution backend (default: local, or the request's `backend` field); "
            "overrides the request field when given. `local`, `local-parallel`, "
            "`remote` (provisions an EC2 instance), and `batch` (submits an S3 job "
            "contract to 2am's EDA batch fleet) are implemented -- see docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--attach",
        dest="attach_job_id",
        metavar="JOB_ID_OR_SHARD_MAP",
        help=(
            "collect an existing batch job by ID, or a sharded submit by its "
            "batch-shards.json path. Use the submitted request and --backend "
            "batch. Waits up to batch.poll_timeout_s without launching."
        ),
    )
    sim_parser.add_argument(
        "--attach-deck",
        dest="attach_decks",
        action="append",
        metavar="ID",
        help="for --attach JOB_ID, select a submitted deck ID (repeat for each deck)",
    )
    sim_parser.add_argument(
        "--collect-partial",
        action="store_true",
        help=(
            "with `--attach <batch-shards.json>`: read each shard's status "
            "once instead of waiting; finished shards are merged, every "
            "other shard's units are reported `lost_shard` and listed in "
            "`environment.remote.unfinished_shards` (exit 4). Nothing is "
            "re-launched; a later plain --attach finishes the rest. "
            "Refused without --attach <shard map>. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--adopt-legacy-fingerprint",
        dest="adopt_legacy",
        action="store_true",
        default=False,
        help=(
            "recover a legacy shard map with --resume. Pre-#8390 Monte Carlo "
            "jobs need matching worker seeds. For eligible blocking maps you "
            "assert the unrecorded init lines and request settings. With "
            "--attach <map> --collect-partial, report a digest-backed pre-#8390 "
            "map without rewriting it. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--command-approvals",
        dest="command_approvals",
        metavar="FILE",
        default=None,
        help=(
            "trusted approvals file for a command-list request (`commands`) "
            "or a deck list's `decks[].reduce` step (default: "
            "$KLT_SIM_COMMAND_APPROVALS). Every step's or reducer's argv must "
            "match an approval or the request is refused before anything "
            "runs or uploads. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--max-workers",
        dest="max_workers",
        type=int,
        default=None,
        help=(
            "worker-pool size for the `local-parallel` backend (default: "
            "the request's `options.max_workers`, or a conservative estimate "
            "derived from the local CPU count); overrides the request field "
            "when given. Ignored by `local`. Useful on a workstation, "
            "harmful on a shared/CI box -- on a shared box set "
            "$KLT_SIM_MAX_WORKERS once in the environment, which caps this "
            "flag (a larger value is clamped to the cap, with a notice, not "
            "refused) and the derived default alike. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--hosts",
        dest="hosts",
        type=int,
        default=None,
        help=(
            "shard the expanded corner/Monte-Carlo unit list across this many hosts "
            "and merge the per-shard reports (default: 1, or the request's "
            "`remote.hosts` field); overrides the request field when given. "
            "`local`/`local-parallel` shard in-process, `remote` provisions this many "
            "instances, `batch` submits one fleet job per shard -- see docs/cli/sim.md "
            "'Fleet sharding'."
        ),
    )
    sim_parser.add_argument(
        "--max-units-per-job",
        dest="max_units_per_job",
        type=int,
        default=None,
        help=(
            "backend `batch`: split the corner/Monte-Carlo unit list into batch jobs "
            "of at most N units, so no job outruns the fleet's whole-job ceiling "
            "(default: the request's `batch.max_units_per_job`, else no split); "
            "overrides the request field when given. Applies to `remote.hosts > 1` too "
            "(`max(hosts, ceil(units / N))` jobs). Rejected before any submit when a "
            "job of that size would still exceed the ceiling. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--max-concurrent-jobs",
        dest="max_concurrent_jobs",
        type=int,
        default=None,
        help=(
            "backend `batch`, sharded runs: keep at most this many shard "
            "jobs in flight at once and start the rest as earlier ones "
            "finish, so a large split does not exceed the fleet's instance "
            "cap (default: the request's `batch.max_concurrent_jobs`, else "
            "every shard is submitted at once); overrides the request "
            "field when given. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--budget-s",
        dest="budget_s",
        type=float,
        default=None,
        help=(
            "overall wall-clock budget in seconds for the whole sweep "
            "(default: unbounded, or the request's `options.wall_clock_"
            "budget_s`); overrides the request field when given. Distinct "
            "from `options.timeout_s`, which bounds one corner -- exceeding "
            "the budget stops launching new corners rather than aborting "
            "in-flight ones; see docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--timeout-s",
        dest="timeout_s",
        type=float,
        default=None,
        help=(
            "per-corner timeout in seconds (default: the request's "
            "`options.timeout_s`); overrides the request field when given. "
            "On backend `batch`, lowering it lowers the pre-submit job-ceiling "
            "bound (timeout_s x units + 120 s); the warning still fires when "
            "the bound truly exceeds the ceiling. Must be > 0; corner "
            "requests only. See docs/cli/sim.md."
        ),
    )
    add_resume_args(sim_parser)
    sim_parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help=(
            "validate the request and print its expansion (resolved "
            "backend/engine, corner ids, per-sample Monte Carlo seeds, "
            "staged model files, unknown-key warnings) without running "
            "ngspice or touching SSH/S3/EC2; exits 1 on any validation "
            "failure. Corner/Monte Carlo and deck-list requests (staging "
            "check, planned units). See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--fail-fast-probe",
        dest="fail_fast_probe",
        action="store_true",
        default=None,
        help=(
            "before dispatching any real corner, run a short bounded `tran` "
            "calibration slice on the grid's first corner to measure this "
            "deck's own simulated-time-per-wall-clock-second rate, and "
            "abort the whole grid up front if that rate implies "
            "`options.timeout_s` cannot plausibly cover the full analysis "
            "window (issue #1694's two-pass probe model); overrides the "
            "request's own `options.fail_fast_probe` when given. Only "
            "applies to `tran` analyses on the `local`/`local-parallel` "
            "backends -- see docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--fail-on-diagnostic",
        dest="fail_on_diagnostic",
        action="append",
        metavar="CODE",
        default=None,
        help=(
            "grade any corner that emitted this diagnostic code `inconclusive` "
            "rather than pass/fail -- 'the solve did not convincingly converge' "
            "reported as a distinct claim from 'the circuit missed its spec' "
            "(issue #2492). Repeatable. Matches on the code even when the "
            "recovered-stepping rule downgraded that diagnostic to severity "
            "`warning`, which is the point: it is how a caller says they do not "
            "trust a solve that needed gmin/source stepping to converge "
            "(`--fail-on-diagnostic singular_matrix`). Overrides the request's "
            "own `options.fail_on_diagnostic` when given; an unknown code is an "
            "error. Applies to the `local`/`local-parallel` backends -- an "
            "off-host shard reads the request's own option instead. The "
            "pre-flight code `model_option_excluded` (issue #10314) instead fails "
            "the request before anything runs, on every backend. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--portable-paths",
        action="store_true",
        help=(
            "omit the client binary path from batch reports, reduce a local report's "
            "ngspice_binary to a basename, and make artifact and member paths relative"
        ),
    )
    sim_parser.add_argument(
        "--report-out",
        dest="report_out",
        default=None,
        metavar="PATH",
        help=(
            "also write the report envelope to PATH, byte-identical to "
            "`--format json` stdout; gzip-compressed (deterministic) when "
            "PATH ends `.gz`, plain indented JSON otherwise. Stdout is "
            "unchanged (issue #2975). `klt yield` and `klt signoff` read "
            "`.json.gz` directly. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--plot",
        dest="plot",
        default=None,
        help=(
            "write one self-contained, dependency-free waveform SVG per "
            "non-sweep signal per corner to this directory -- forces "
            "options.waveforms/keep_artifacts on for this run regardless of "
            "the request's own settings (a waveform can only be plotted "
            "once captured). Deterministic filenames, listed in the JSON "
            "response's `plots` field; a measurement whose `.meas` card "
            "names a plotted signal gets that path attached to its own "
            "`measurements[].plot` entry too -- see docs/cli/sim.md's "
            "'Waveform plots' section."
        ),
    )
    sim_parser.add_argument(
        "--op-lint",
        dest="op_lint",
        action="store_true",
        default=False,
        help=(
            "instead of running the corner sweep, run the per-device "
            "operating-point sanity lint on this same request's netlist: "
            "every MOS instance's off/triode region, wiring smells (drain "
            "on its own rail, gate shorted to source, untied bulk) and "
            "netlist hygiene (a declared/measured node the netlist never "
            "creates, a floating node). Run this first when a measurement "
            "misses -- see docs/cli/sim.md's 'Operating-point lint'."
        ),
    )
    sim_parser.add_argument(
        "--op-lint-corner",
        dest="op_lint_corner",
        default=None,
        help=(
            "corner_id from this request's own corner matrix to bias the "
            "--op-lint operating point at (default: the first expanded "
            "corner), or 'all' to also bias every other corner and report "
            "the worst Vds-Vdsat margin per corner in corner_margins. "
            "Ignored without --op-lint."
        ),
    )
    _add_pdk_args(
        sim_parser,
        include_pdk=False,
        pdk_root_help=(
            "pin the PDK install root for this run, as if the request had "
            "models.pdk_root (wins over it; relative paths resolve against the "
            "CWD); disables the first-match-wins search and its ambiguity warning"
        ),
    )
    _add_format_arg(sim_parser)
    sim_parser.add_argument(
        "--regrade",
        dest="regrade",
        metavar="REPORT",
        default=None,
        help=(
            "re-run only the check-failing points of this same request with "
            "the tightened solver settings it declares in "
            "options.tightened_rerun (issue #6778): REPORT is the first "
            "pass's committed report, --check-id names the failed check and "
            "--corner selects the affected corner ids from it. Returns a "
            "companion record holding both attempts' values; the tightened "
            "observation carries the grade, and a timeout or unusable "
            "re-run grades unresolved, never pass. A batch baseline "
            "dispatches the subset on batch even for one unit. See "
            "docs/cli/sim.md 'Tightened re-run of check-failing points'."
        ),
    )
    sim_parser.add_argument(
        "--check-id",
        dest="check_id",
        metavar="ID",
        default=None,
        help=(
            "with --regrade: the identifier of the failed checker that "
            "selected the units (recorded per re-run unit; the chip's own "
            "checker re-grades the tightened observations)"
        ),
    )
    sim_parser.add_argument(
        "--corner",
        dest="corners",
        action="append",
        metavar="CORNER_ID",
        default=None,
        help=(
            "plain run: one units[].corner_id from --dry-run to run instead of "
            "the whole grid (repeatable; an unknown id exits 1 before any unit "
            "runs; the report reads N of M units). --regrade: one corners[]."
            "corner_id from the source report to re-run tightened. "
            "--compare-decks: exactly one corner in both reports."
        ),
    )
    add_sim_check_args(sim_parser)
    _record_request_argv_flags(
        sim_parser, exclude=("help", "format", "compare_decks", "corners")
    )
    sim_parser.set_defaults(func=sim_check_cmd.run)
