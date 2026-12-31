"""Argument registration for ``klt drc``."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import drc_cmd
from .._deck_hash_parser_args import add_expect_deck_hash_arg
from .._drc_parser_args import (
    DRC_ARGV_FLAG_EXCLUDE,
    add_klayout_app_args,
    add_rule_listing_args,
    add_timeout_and_batch_args,
)
from .abut_check import add_abut_check_parser


def add_drc_parser(
    subparsers: argparse._SubParsersAction,
    _add_pdk_args: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
    _drc_deck_names_str: Callable[[], str],
    _record_request_argv_flags: Callable[..., Any],
    _require_one_input: Callable[..., Any],
    _REQUEST_ARGV_FLAG_EXCLUDE: tuple[str, ...],
) -> None:
    """Register ``drc`` (run a headless DRC deck against a layout) and its
    pairwise-abutment sibling ``abut-check``."""
    drc_parser = subparsers.add_parser(
        "drc",
        help="run a headless DRC deck against a GDSII/OASIS stream",
        description=(
            "Run a DRC rule deck against a GDSII or OASIS layout file and "
            "report violations as structured data. By default (--engine "
            "curated), runs fully headless via KLayout's native Region "
            "check primitives — no GUI, no Qt, no standalone klayout "
            "binary. --engine klayout opts into shelling out to a "
            "standalone klayout binary to run a PDK-native DRC-DSL deck "
            "instead (issue #565)."
        ),
    )
    # `--check` (issue #1106), `--list-rules` (issue #2768) and
    # `--list-rule-categories` (issue #5444) are mutually exclusive input
    # modes. `file` (positional) is *not* in the group: since issue #2699 it
    # may accompany `--check` as an explicit input override. "One of them is
    # required" and "a listing mode takes no file" are still usage errors
    # (exit 2), enforced after parsing by `_require_one_input` so the
    # pre-#1106 contract (omitting `file` is a usage error, not an
    # application-level one) is preserved.
    drc_input_group = drc_parser.add_mutually_exclusive_group()
    drc_parser.add_argument(
        "file",
        nargs="?",
        default=None,
        metavar="file|request",
        help=(
            "path to a GDSII or OASIS layout file, OR a `klt drc` request "
            "document (issue #1867): a path to a JSON file, '-' to read the "
            "request from stdin, or an inline JSON object string. The two "
            "forms share this slot and are told apart by value shape, never "
            "by position -- '-', a value starting with '{', or a file whose "
            "first non-whitespace byte is '{' is a request document; "
            "anything else is a layout path. A request document is mutually "
            "exclusive with this command's own flags (--deck/--top/--engine/"
            "--deck-file/--deck-var/--pdk/--pdk-root/--timeout-s/--rules), "
            "which it carries as fields instead -- see docs/cli/drc.md, "
            "'Request document'. Omit when using --check (the input path is "
            "read from the committed report instead; give it alongside "
            "--check to override that recorded path, issue #2699) or "
            "--list-rules/--list-rule-categories (no layout is read)"
        ),
    )
    drc_parser.add_argument(
        "--deck",
        default=None,
        help=(
            f"DRC deck to run (currently: {_drc_deck_names_str()}). Required "
            "for --engine curated (the default); ignored for --engine "
            "klayout. ASAP7 DRC is a KLayout script, not a curated deck: "
            "run it with --engine klayout --deck-file "
            "src/klayout_tools/decks/asap7.drc (docs/cli/drc.md, 'ASAP7 deck'). "
            "Not validated by argparse -- an unknown deck name exits 1 with "
            "a clean error, per docs/cli/drc.md's exit-code contract, "
            "rather than argparse's usage-error exit 2."
        ),
    )
    drc_parser.add_argument(
        "--top",
        default=None,
        help=(
            "top cell to check when the stream has more than one; omit to "
            "check every top cell. With --engine klayout, a stream with "
            "several top cells requires --top (the deck runs against that "
            "cell's subtree only)."
        ),
    )
    drc_parser.add_argument(
        "--engine",
        choices=("curated", "klayout", "both"),
        default="curated",
        help=(
            "'both' (issue #3973): run the curated deck (--deck) and the "
            "PDK-native deck on the same layout and report where they "
            "differ; an unavailable native run is not_checked, never clean. "
            "'curated' (default): klt's own pip-only Region-primitive deck "
            "(--deck required). 'klayout' (issue #565, opt-in): shells out "
            "to a standalone klayout binary on PATH to run a PDK-native "
            "DRC-DSL script (.lydrc/.drc), resolved via --pdk/--pdk-root or "
            "given directly via --deck-file. See docs/cli/drc.md, 'Engine'."
        ),
    )
    drc_parser.add_argument(
        "--deck-file",
        dest="deck_file",
        default=None,
        help=(
            "KLayout DRC-DSL script (.lydrc/.drc) for --engine klayout, "
            "overriding --pdk/--pdk-root; with --check, the deck to re-hash. "
            "A leading $PDK_ROOT/ or ${PDK_ROOT}/ (quote it) names a file of "
            "the PDK install: it is placed against --pdk-root when given, else "
            "against $PDK_ROOT and then the store install of the variant it "
            "names. See docs/cli/drc.md, 'Engine' -> 'klayout'."
        ),
    )
    _add_pdk_args(
        drc_parser,
        pdk_help=(
            "PDK variant (e.g. sky130A); resolves the native deck for "
            "--engine klayout, and, for either engine, is recorded in "
            "provenance.pdk (issue #1901) when given. Overrides $PDK"
        ),
    )
    add_timeout_and_batch_args(drc_parser)
    drc_parser.add_argument(
        "--deck-var",
        dest="deck_var",
        action="append",
        metavar="NAME=VALUE",
        default=None,
        help=(
            "extra '-rd NAME=VALUE' script global to pass to the klayout "
            "subprocess, beyond the always-set 'input'/'report' (--engine "
            "klayout only; ignored for --engine curated). Repeatable -- "
            "pass once per variable. Some PDK-native decks gate every rule "
            "behind additional globals (FEOL/BEOL enable flags, a "
            "metal-stack selector, etc.) their PDK's own run wrapper would "
            "normally set; without this, such a deck silently checks "
            "nothing and still reports a clean, empty report. Not needed "
            "for a self-contained deck (e.g. sky130A's sky130A.lydrc). "
            "See docs/cli/drc.md, 'Engine' -> 'klayout'."
        ),
    )
    drc_parser.add_argument(
        "--deck-define",
        dest="deck_define",
        action="append",
        metavar="NAME=VALUE",
        default=None,
        help=(
            "override a boolean constant the native deck hard-codes instead "
            "of reading as a -rd global (--engine klayout or both; an error "
            "under --engine curated). Repeatable -- pass once per name. "
            "VALUE is true or false. klt launches a scratch copy of the deck "
            "with that one NAME = true|false line rewritten; the installed "
            "deck is not modified. Refused before any launch unless the deck "
            "is a single file that assigns NAME exactly once as a lone "
            "boolean constant -- sky130A's sky130A_mr.drc sets FEOL in both "
            "branches of an if, so for it pass --deck-var feol=true instead. "
            "provenance.deck keeps the installed deck's content_hash and "
            "records the launched copy's hash and the exact change under "
            "'defines'. Example: --pdk sky130A --deck-define FEOL=true runs "
            "sky130A.lydrc's FEOL section, which ships disabled. Request "
            "field: deck_defines. See docs/cli/drc.md, 'Engine' -> 'klayout' "
            "-> 'Overriding a deck constant'."
        ),
    )
    drc_parser.add_argument(
        "--allow-deck-errors",
        dest="allow_deck_errors",
        action="store_true",
        help=(
            "accept a partial report from a deck run that klayout itself "
            "reported an error for (--engine klayout only; ignored for "
            "--engine curated). By default a non-zero klayout exit status "
            "or an ERROR line in its output fails the run even when a "
            "report file exists (issue #1941), since a deck that calls "
            "report(...) early and then aborts leaves a partial report "
            "behind whose zero violations are not a clean verdict. Use "
            "this only when you have deliberately scoped around a "
            "known-unrunnable rule; the tolerated exit status and ERROR "
            "lines are recorded in the report's own engine_deck_errors "
            "field. See docs/cli/drc.md, 'Engine' -> 'klayout'."
        ),
    )
    add_klayout_app_args(drc_parser)
    drc_parser.add_argument(
        "--negative-control",
        dest="negative_control",
        metavar="LAYOUT",
        default=None,
        help=(
            "known-bad fixture layout the same deck must flag (curated "
            "and klayout engines): run first with identical options "
            "(waivers not applied); zero violations fails the run "
            "(error.code negative_control_failed), proving the deck "
            "executed. See docs/cli/drc.md, 'Negative control'."
        ),
    )
    drc_parser.add_argument(
        "--negative-control-categories",
        dest="negative_control_categories",
        metavar="NAMES",
        default=None,
        help=(
            "comma-separated rule categories the --negative-control "
            "fixture must additionally produce (requires --negative-control)."
        ),
    )
    drc_parser.add_argument(
        "--negative-control-top-var",
        dest="negative_control_top_var",
        metavar="NAME",
        default=None,
        help=(
            "name of the --deck-var that holds the top cell (--engine "
            "klayout/both only): the --negative-control run gets the "
            "fixture's own top cell in that variable, all other deck vars "
            "unchanged. See docs/cli/drc.md, 'Negative control'."
        ),
    )
    drc_parser.add_argument(
        "--expect-rule-categories",
        dest="expect_rule_categories",
        type=int,
        metavar="N",
        default=None,
        help=(
            "opt-in coverage assertion (--engine klayout only; ignored for "
            "--engine curated): vouch that the deck declares exactly N "
            "unique RDB rule categories (positive integer). A mismatch "
            "fails the run naming both counts; an exact match with zero "
            "findings is reported as clean (exit 0) instead of "
            "coverage_unknown (exit 4), and the assertion is recorded in "
            "the report's coverage_assertion field. Never satisfied by a "
            "run that tolerated deck errors (--allow-deck-errors). "
            "A count cannot tell a swapped category from a match; prefer "
            "--expect-rule-categories-file. "
            "See docs/cli/drc.md, 'Engine' -> 'klayout'."
        ),
    )
    drc_parser.add_argument(
        "--expect-rule-categories-file",
        dest="expect_rule_categories_file",
        metavar="PATH",
        default=None,
        help=(
            "opt-in exact-set coverage assertion (--engine klayout only; "
            "ignored for --engine curated; mutually exclusive with "
            "--expect-rule-categories): a UTF-8 file naming, one per line, "
            "exactly the RDB rule categories the deck must declare "
            "(surrounding whitespace trimmed, blank lines ignored, "
            "duplicates merged, case-sensitive; no comments or globs). Any "
            "missing or unexpected name fails the run listing both -- even "
            "when the counts agree -- except that a name a passed "
            "--negative-control in the same run fired is accepted: a deck "
            "declaring a category only when it fires declares nothing on a "
            "clean layout. An exact match is graded like a "
            "satisfied --expect-rule-categories and recorded in the "
            "report's coverage_assertion field. The list must be reviewed "
            "independently for this deck revision, its switches and inputs: "
            "copying the accepted run's own categories is circular, and "
            "categories declared inside data-dependent branches can vary "
            "with the layout. See docs/cli/drc.md, 'Engine' -> 'klayout'."
        ),
    )
    add_expect_deck_hash_arg(drc_parser)
    drc_parser.add_argument(
        "--allow-missing-host-tools",
        dest="allow_missing_host_tools",
        action="store_true",
        help=(
            "skip the host preflight that refuses to run a deck script "
            "shelling out to a command missing from PATH (--engine klayout "
            "only; ignored for --engine curated). By default such a deck "
            "fails up front naming the utility (issue #2333), because a "
            "PDK driver's host assumptions -- e.g. a logger that shells out "
            "to procps pmap(1) -- abort the deck before any rule runs, with "
            "a downstream error that names something else entirely. Use "
            "this when the shell-out is on a branch your run never takes. "
            "See docs/cli/drc.md, 'Engine' -> 'klayout'."
        ),
    )
    drc_input_group.add_argument(
        "--check",
        default=None,
        metavar="REPORT",
        help=(
            "verify a previously committed 'klt drc --format json' report "
            "(REPORT) instead of running a fresh check (issue #1106). The "
            "input layout is read from REPORT itself unless the positional "
            "'file' is also given, which then overrides REPORT's recorded "
            "input unconditionally (issue #2699: needed when REPORT's input "
            "is outside any repository). Cheap mode (default): "
            "re-hash the input layout and deck named in REPORT's "
            "provenance block and compare against the recorded "
            "content_hash values, no DRC engine re-run. Combine with "
            "--rerun for full mode (re-run the deck and diff "
            "verdict-bearing fields). Exits 0 if still consistent, 3 if "
            "drifted -- see docs/cli/drc.md, '--check'"
        ),
    )
    drc_parser.add_argument(
        "--rerun",
        action="store_true",
        help=(
            "full mode for --check (issue #1106): re-run the DRC deck "
            "named in REPORT and diff verdict-bearing fields against the "
            "committed report, excluding provenance.klt_version/"
            "klayout_version/pdk.version (fields that legitimately vary "
            "between runs of identical inputs). Requires --check; a clean "
            "error (exit 1) otherwise"
        ),
    )
    drc_parser.add_argument(
        "--print-deck-hash",
        dest="print_deck_hash",
        action="store_true",
        help=(
            "print the deck this request resolves -- name, content_hash and "
            "released, as `klt deck hash` reports for a built-in deck -- "
            "instead of running DRC (issue #11421). The positional is the "
            "request (a document, or a layout plus flags) exactly as a run "
            "takes it; every other field is ignored and the layout is not "
            "read. For --engine klayout this is how the PDK-native deck the "
            "--pdk/--deck/--deck-file/--deck-var set selects is hashed. Not "
            "with --check/--rerun/--list-rules/--list-rule-categories or "
            "--engine both. See docs/cli/drc.md, 'Deck-pin assertion'"
        ),
    )
    # Issues #2768/#5444: the two listing input modes beside `file` and
    # `--check` -- neither reads a layout, so argparse itself rejects
    # combining them with either (or with each other).
    add_rule_listing_args(drc_input_group)
    drc_parser.add_argument(
        "--rules",
        default=None,
        metavar="ID[,ID...]",
        help=(
            "run only these curated deck rules (issue #2768): comma-separated "
            "exact rule ids and/or case-sensitive shell-style globs over ids "
            "-- quote globs, e.g. --rules 'met1.*,via.width.1'. Whitespace is "
            "trimmed; empty or unmatched tokens are an error. Unselected "
            "rules are not executed; a proper subset is reported as partial "
            "(status clean_partial when clean) and recorded in the report's "
            "rule_selection block, so it never counts as full DRC signoff. "
            "Not supported with --engine klayout or --check (--check --rerun "
            "replays a report's recorded selection)"
        ),
    )
    drc_parser.add_argument(
        "--waivers",
        dest="waivers",
        metavar="PATH",
        default=None,
        help=(
            "rule-scoped cell waivers (issue #3483, --engine curated only): "
            'a JSON file {"waivers": [{"cell": ..., "rule": <id|glob>, '
            '"justification": ...}]}. Markers whose source_cell and rule '
            "match move out of violations/violation_count/status into a "
            "separate waived array (with waiver_justification), never "
            "dropped silently; the file is pinned in provenance.waivers. "
            "See docs/cli/drc.md, 'Waivers'"
        ),
    )
    drc_parser.add_argument(
        "-o",
        "--output",
        dest="output",
        default=None,
        metavar="PATH",
        help=(
            "also write the report envelope to PATH, byte-identical to "
            "`--format json` stdout, whether the run is clean or exits 3 on "
            "violations; gzip-compressed (deterministic) when PATH ends "
            "`.gz`. Stdout and exit codes are unchanged (issue #4393). Not "
            "supported with --check or --list-rules. See docs/cli/drc.md"
        ),
    )
    drc_parser.add_argument(
        "--tile",
        dest="tile",
        metavar="COLSxROWS",
        default=None,
        help=(
            "abutment context (issue #4226, --engine curated only): check "
            "each top cell as the centre of a COLSxROWS array of itself at "
            "its prBoundary (else bbox) pitch, e.g. 3x1; counts must be odd. "
            "Only markers in the centre instance are reported, so a "
            "boundary-cut tileable cell is judged among its neighbours. "
            "See docs/cli/drc.md, 'Abutment context'"
        ),
    )
    drc_parser.add_argument(
        "--max-violations",
        dest="max_violations",
        metavar="N",
        type=int,
        default=None,
        help=(
            "issue #4464 (#8215 for --engine curated): serialize at most N "
            "entries in `violations[]` (first N in the report's sort order); "
            "0 = summary-only. `violation_count`, `rule_counts` and `status` "
            "keep the true totals and `violations_truncated` marks a capped "
            "report. Default: unlimited. See docs/cli/drc.md"
        ),
    )
    drc_parser.add_argument(
        "--max-violations-per-rule",
        dest="max_violations_per_rule",
        metavar="N",
        type=int,
        default=None,
        help=(
            "issue #12294: serialize at most N `violations[]` entries of each "
            "rule (the first N in the report's sort order), so one dominant "
            "rule cannot hide another's locations; 0 = summary-only. Counts "
            "and `status` keep the true totals; a capped report records N in "
            "`max_violations_per_rule`. --engine curated or klayout; not with "
            "--max-violations. Default: unlimited. See docs/cli/drc.md"
        ),
    )
    drc_parser.add_argument(
        "--portable-paths",
        action="store_true",
        help=(
            "rewrite the report's host paths to a committable form (issue "
            "#8986, mirroring `klt lvs`/`klt place-and-route`): "
            "environment.klayout_binary becomes its basename, a packaged deck "
            "is referenced as klayout_tools/decks/<name>, and every other "
            "absolute path becomes a {path, scope} envelope, a $PDK_ROOT/ "
            "token or a repo-relative string. The report gains "
            "portable_paths: true and passes `klt "
            "env-provenance lint-envelope` with an empty allow-list; --check "
            "and --check --rerun still verify it. Default off: the report is "
            "unchanged. Fresh runs only -- refused with --check, --list-rules "
            "and --list-rule-categories. Request field: portable_paths. See "
            "docs/cli/drc.md, 'Pinning the KLayout application'"
        ),
    )
    _add_format_arg(drc_parser)
    _record_request_argv_flags(
        drc_parser,
        exclude=(*_REQUEST_ARGV_FLAG_EXCLUDE, *DRC_ARGV_FLAG_EXCLUDE),
    )
    drc_parser.set_defaults(
        func=drc_cmd.run,
        post_parse=_require_one_input(
            drc_parser,
            "file",
            "check",
            "list_rules",
            "list_rule_categories",
            exclusive=("list_rules", "list_rule_categories"),
        ),
    )
    add_abut_check_parser(subparsers, _add_pdk_args, _add_format_arg)
