"""``klt lvs`` argparse flags (split out of ``parser.py``, issue #5845, to
keep that module under its file-size ceiling -- the same split
``_drc_parser_args.py``/``parsers/sim.py`` made before it).

``add_lvs_parser`` registers the whole ``lvs`` verb exactly as
``parser._add_lvs_parser`` used to inline; the shared helpers
(``_deck_names_str``, ``_add_format_arg``) are passed in by the caller so
this module stays free of ``parser`` imports (which would be circular).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable

from .. import lvs_batch
from .._batch_tree import MAX_BATCH_TREE_BYTES
from . import lvs_cmd
from ._batch_parser_args import add_wait_for_capacity_arg
from ._deck_hash_parser_args import add_expect_deck_hash_arg


def add_lvs_parser(
    subparsers: argparse._SubParsersAction,
    deck_names_str: Callable[[], str],
    add_format_arg: Callable[..., None],
) -> None:
    """Register the ``lvs`` verb for comparing netlist pairs.

    Compare a layout-derived netlist against a reference SPICE netlist and
    report mismatches. See docs/cli/lvs.md for full details.
    """
    lvs_parser = subparsers.add_parser(
        "lvs",
        help="compare an extracted/reference netlist pair and report mismatches",
        description=(
            "Compare a layout-derived netlist (extracted inline, or a "
            "pre-extracted `klt extract` output) against a reference "
            "(schematic/golden) SPICE netlist and report structured "
            "mismatches -- see docs/design/lvs-extraction-spike.md section "
            "2b for the request/response contract and docs/cli/lvs.md for "
            "the CLI surface. Runs fully headless via KLayout's native "
            "NetlistComparer/NetlistSpiceReader -- no GUI, no Qt. Takes a "
            "request-document path (like `klt sim`/`klt gen`), not "
            "positional netlist file args."
        ),
    )
    # `request` (positional) and `--check` (issue #1106) are mutually
    # exclusive input sources -- exactly one is required. See the matching
    # `drc_input_group` comment in parser.py for why this is a required
    # mutually-exclusive group rather than a manual runtime check.
    lvs_input_group = lvs_parser.add_mutually_exclusive_group(required=True)
    lvs_input_group.add_argument(
        "request",
        nargs="?",
        default=None,
        help=(
            "klt lvs request: a path to a JSON file, '-' to read the "
            "request from stdin, or an inline JSON object string. Omit "
            "when using --check (inputs are read from the committed "
            "report instead)"
        ),
    )
    lvs_input_group.add_argument(
        "--check",
        default=None,
        metavar="REPORT",
        help=(
            "verify a previously committed 'klt lvs --format json' report "
            "(REPORT) instead of running a fresh compare: mutually exclusive "
            "with the positional 'request', since inputs are read from "
            "REPORT itself (issue #1106). Cheap mode (default) re-hashes "
            "REPORT's recorded inputs; combine with --rerun for full mode "
            "(re-run the compare and diff verdict-bearing fields). Exits 0 "
            "if consistent, 3 if drifted, or 4 if a recorded input is unavailable "
            "in cheap mode. See docs/cli/lvs.md, '--check'"
        ),
    )
    lvs_parser.add_argument(
        "--layout",
        default=None,
        metavar="PATH",
        help=(
            "explicit layout/netlist input for --check/--rerun (issue "
            "#2699): overrides the layout path REPORT recorded, "
            "unconditionally -- use it when REPORT's layout is outside any "
            "repository or the verifying clone is laid out differently; a "
            "layout that no longer hashes to the recorded value reports "
            "'drifted'. Requires --check; a clean error (exit 1) otherwise"
        ),
    )
    lvs_parser.add_argument(
        "--reference",
        default=None,
        metavar="PATH",
        help=(
            "explicit reference-netlist input for --check/--rerun (issue "
            "#5845): the --layout counterpart for REPORT's reference side. "
            "Overrides the reference path REPORT recorded, "
            "unconditionally -- use it when REPORT's reference is outside "
            "any repository (scope 'external') or wrongly anchored (an "
            "already-committed report of a nested-repo input, where the "
            "recorded relative path is ambiguous); a reference that no "
            "longer hashes to the recorded value reports 'drifted'. "
            "Requires --check; a clean error (exit 1) otherwise. Note "
            "--deck-file applies to a fresh klayout-runset run, never to "
            "--check"
        ),
    )
    lvs_parser.add_argument(
        "--pin-order-file",
        dest="pin_order_file",
        action="append",
        default=None,
        metavar="INDEX=PATH",
        help=(
            "explicit pin-order file for --check (issue #9886): hashes PATH "
            "against the digest REPORT recorded for "
            "provenance.pin_order_sources[INDEX] (zero-based) instead of the "
            "recorded path, unconditionally -- use it for a report whose "
            "pin-order file is recorded with no path (scope 'external', as "
            "portable_paths writes for a file outside the checkout). "
            "Repeatable, one per source; identical bytes verify, changed bytes "
            "report 'drifted' (exit 3), and a missing or unreadable file is "
            "'unverifiable' (exit 4). A malformed or duplicate INDEX=PATH, or "
            "one naming no recorded digest, is a clean error (exit 1). "
            "Requires cheap --check; a clean error (exit 1) with --rerun or "
            "without --check"
        ),
    )
    lvs_parser.add_argument(
        "--skip-external-pin-order",
        dest="skip_external_pin_order",
        action="store_true",
        help=(
            "waive the digests of the pin-order sources and included files "
            'REPORT records as {"path": null, "scope": "external"} (issue '
            "#9886) -- for a host that carries none of the external PDK "
            "libraries. Each waived digest is listed under 'skipped' and every "
            "other input (layout, reference, deck, repo-local and resolvable "
            "PDK pin-order files) is still checked, so exit 0 means all checks "
            "performed matched. Off by default: plain --check reports such a "
            "digest 'unverifiable' (exit 4). A --pin-order-file override is "
            "still checked. Requires cheap --check; a clean error (exit 1) "
            "with --rerun or without --check"
        ),
    )
    lvs_parser.add_argument(
        "--rerun",
        action="store_true",
        help=(
            "full mode for --check (issue #1106): best-effort re-run of "
            "the compare REPORT names (reconstructed from REPORT's own "
            "echoed layout/reference/engine/deck/parameter_tolerance "
            "fields -- see docs/cli/lvs.md for reconstruction limits) and "
            "diff verdict-bearing fields against the committed report, "
            "excluding the provenance version echoes. Requires --check; a "
            "clean error (exit 1) otherwise"
        ),
    )
    lvs_parser.add_argument(
        "--deck",
        default=None,
        metavar="NAME",
        help=f"extraction deck to run (currently: {deck_names_str()}); fills "
        "the request's layout.deck only, never reference.deck (issue "
        "#5733); a clean error (exit 1) if the request sets layout.deck too",
    )
    lvs_parser.add_argument(
        "--deck-file",
        dest="deck_file",
        default=None,
        metavar="PATH",
        help=(
            "a deck file, read per request.engine. Under 'klayout' (the "
            "default) it is a deck module (issue #11060): a Python file "
            "defining EXTRACTION_DECK in the built-in decks' own form, run "
            "on the pip engine as the layout-side deck in place of "
            "layout.deck/--deck; a clean error (exit 1) if the request "
            "already sets layout.deck or deck_file. Under "
            "'klayout-runset' it is the PDK's KLayout LVS runset (issue "
            "#3206); a clean error (exit 1) if the request already sets it "
            "or uses 'netgen'. A relative PATH resolves against the current "
            "directory. Loading a deck module runs its Python code"
        ),
    )
    lvs_parser.add_argument(
        "--deck-var",
        dest="deck_var",
        action="append",
        metavar="NAME=VALUE",
        default=None,
        help=(
            "extra '-rd NAME=VALUE' global passed to the runset (engine "
            "'klayout-runset' only; issue #3206). Repeatable; fills "
            "request.deck_vars; a clean error (exit 1) if the request "
            "already sets it or uses another engine"
        ),
    )
    lvs_parser.add_argument(
        "--progress",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "write stage start/finish lines and a periodic heartbeat to "
            "stderr (stdout stays the pure response) for the gate-level "
            "reference conversion, inline layout extraction, reference and "
            "netlist preparation, and the compare. Default: heartbeat lines "
            "only (every 30s of a long stage) when stderr is not a TTY; "
            "--no-progress forces off"
        ),
    )
    add_expect_deck_hash_arg(lvs_parser)
    lvs_parser.add_argument(
        "--omit-mismatches",
        action="store_true",
        help=(
            "blank the response's mismatches[] array so a failing compare's "
            "report stays small enough to commit verbatim (issue #5610): "
            "mismatches is [] (the key stays present) beside "
            "mismatches_omitted: true, while status, mismatch_count, "
            "error_count, category_counts and category_error_counts keep "
            "their full-run values -- the compare still runs in full, only "
            "the per-entry echo is dropped. Mirrors klt erc "
            "--omit-antenna-tables. The request-document equivalent is "
            "omit_mismatches: true (the flag wins when both are given). "
            "klt lvs --check verifies such a report as-is, and --check "
            "--rerun replays the omission from the report's own echo"
        ),
    )
    lvs_parser.add_argument(
        "--omit-net-correspondence",
        action="store_true",
        help=(
            "blank the response's net_correspondence[] array so a matching "
            "compare's report stays small enough to commit verbatim (issue "
            "#11147): net_correspondence is [] (the key stays present) "
            "beside net_correspondence_omitted: true and "
            "net_correspondence_count, the number of rows dropped, while "
            "status, counts and power_connectivity keep their full-run "
            "values -- the compare still runs in full, only the per-row "
            "echo is dropped. klt extract --net-names-from-lvs refuses "
            "such a report, and klt signoff's T1 item 11 (analog branch) "
            "renders lvs_net_correspondence_omitted instead of reading the "
            "supplies as never paired. The request-document equivalent is "
            "omit_net_correspondence: true (the flag wins when both are "
            "given). klt lvs --check verifies such a report as-is, and "
            "--check --rerun replays the omission from the report's own "
            "echo"
        ),
    )
    lvs_parser.add_argument(
        "--markers",
        default=None,
        metavar="PATH",
        help=(
            "also write the layout locations of every net.merged/net.split "
            "entry to PATH as a KLayout report database (.lyrdb) that opens "
            "on the layout (issue #9502): one item per located entry, in the "
            "report's top cell, carrying each location's bbox and the located "
            "layout net's name. Read off the report's layout_locations, so it "
            "is empty (the file is still written) for a clean compare or a "
            "pre-extracted layout.netlist. An unwritable PATH is a clean "
            "error (exit 1). Rejected with --check. Off by default"
        ),
    )
    lvs_parser.add_argument(
        "--backend",
        choices=lvs_batch.SUPPORTED_BACKENDS,
        default=None,
        help=(
            "where the compare runs: 'local' (this host) or 'batch' (the "
            "batch runner, through the same S3 job contract as `klt extract "
            "--backend batch`). Default: $KLT_LVS_BACKEND, else 'local'. "
            "Carries the layout.file shape on engine 'klayout' against a "
            "standalone SPICE reference (reference.form 'plain-element', the "
            "default, or 'subckt-call'), a gate-level-verilog one, or a "
            "composite of both. layout.top and reference.top are required; "
            "reference.library or reference.pin_order_files only when Verilog "
            "is read. A SPICE netlist must be self-contained (no .include). A "
            "batch failure is an error (exit 1), never a fallback to a local "
            "run. Not with --check/--rerun. "
            "See docs/cli/lvs.md's 'Batch backend'"
        ),
    )
    lvs_parser.add_argument(
        "--submit-only",
        dest="submit_only",
        action="store_true",
        default=False,
        help=(
            "--backend batch only: upload and launch the job, print its job "
            'id (and a `status: "submitted"` JSON payload) and exit 0 at '
            "once -- no polling, no collection (issue #11486). Collect the "
            "job later, from any process, with --attach JOB_ID. Refused with "
            "--attach, --check, -o, --markers and --expect-deck-hash. See "
            "docs/cli/lvs.md's 'Batch backend'"
        ),
    )
    lvs_parser.add_argument(
        "--attach",
        dest="attach_job_id",
        metavar="JOB_ID",
        default=None,
        help=(
            "--backend batch only: collect the job JOB_ID a --submit-only "
            "(or interrupted) run launched -- wait for it to end, then "
            "report, write -o / --markers and exit as the run that submitted "
            "it would have (issue #11486). Pass the request the job was "
            "submitted from, with the same --deck / --omit-mismatches: the "
            "job's own uploaded request is compared with it first, and the "
            "report is bound to the bytes that were uploaded, whatever the "
            "checkout holds now. Never uploads or launches; refused with "
            "--submit-only, --wait-for-capacity, --batch-timeout-s, "
            "--batch-include, --batch-exclude, --progress and --no-progress. "
            "See docs/cli/lvs.md's 'Batch backend'"
        ),
    )
    lvs_parser.add_argument(
        "--batch-timeout-s",
        dest="batch_timeout_s",
        type=float,
        default=lvs_batch.DEFAULT_TIMEOUT_S,
        help=(
            "--backend batch only: wall-clock bound on the runner's `klt lvs` "
            f"in seconds (default: {lvs_batch.DEFAULT_TIMEOUT_S:g}). The job's "
            "timeout is this plus the batch overhead (120 s), and one whose "
            "bound exceeds the fleet's whole-job ceiling is refused before "
            "submission with batch_job_ceiling_exceeded. That ceiling is "
            "3600 s by default (so at most 3480 s here) and follows the "
            "fleet's configuration, so the effective limit may be higher"
        ),
    )
    add_wait_for_capacity_arg(lvs_parser, "Request field: `batch.capacity_wait_s`.")
    lvs_parser.add_argument(
        "--batch-root",
        dest="batch_root",
        default=None,
        help=(
            "--backend batch only: the directory whose git-tracked files are "
            "uploaded as the job's input tree (default: the layout's git "
            "checkout). The layout and every input file must be tracked "
            "under it; the uncompressed total is capped at "
            f"{MAX_BATCH_TREE_BYTES // (1024 * 1024)} MiB"
        ),
    )
    for flag, verb in (("--batch-include", "upload only"), ("--batch-exclude", "skip")):
        lvs_parser.add_argument(
            flag,
            dest=flag[2:].replace("-", "_"),
            action="append",
            default=None,
            metavar="GLOB",
            help=(
                f"--backend batch only, repeatable: {verb} the git-tracked "
                "files under the batch root matching this root-relative glob"
            ),
        )
    add_format_arg(lvs_parser)
    lvs_cmd.configure(lvs_parser)  # -o/--output (issue #4984) + func=run
