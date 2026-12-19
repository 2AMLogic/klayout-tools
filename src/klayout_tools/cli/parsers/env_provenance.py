"""``klt env-provenance`` argument parser (consolidated out of ``parser.py``
and ``env_provenance_cmd.py`` under #3962). Parser registration for the
parent verb and all four subcommands (``emit``, ``scan``, ``lint-envelope``,
``check-engine``) lives here; the ``run_*`` handlers stay in
:mod:`.env_provenance_cmd`. Parser-wide helpers are callables the caller
passes in, so this module never imports :mod:`parser` back. See
docs/cli/env-provenance.md.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import env_provenance_cmd


def add_env_provenance_parser(
    subparsers: argparse._SubParsersAction,
    _no_subcommand_handler: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``env-provenance`` verb with nested ``emit``/``scan``/
    ``lint-envelope``/``check-engine`` subcommands (issues #1254, #2224,
    #8511), mirroring ``deck``/``pdk``'s grouped-verb pattern."""
    env_parser = subparsers.add_parser(
        "env-provenance",
        help="emit committable environment provenance for an evidence "
        "record, scan records for leaked home paths, lint committed JSON "
        "envelopes for absolute host paths, or check reports' recorded "
        "KLayout engine against this environment",
        description=(
            "Environment provenance an evidence record can carry in public "
            "forever: repo-relative paths only, a stable pseudonymous "
            "`host-<8hex>` id instead of the hostname, and no login/author "
            "field beyond what git already records (see "
            "docs/design-evidence-tiers.md, 'Provenance hygiene in evidence "
            "records'). `emit` produces that block; `scan` reports home-"
            "directory-shaped absolute paths in existing files, so a "
            "regression is caught at PR time; `lint-envelope` flags any "
            "absolute host path in a committed JSON envelope; `check-engine` "
            "compares a report's recorded KLayout engine with this "
            "environment's. A Python harness can import "
            "klayout_tools.env_provenance directly: same payload, no subprocess."
        ),
    )
    env_sub = env_parser.add_subparsers(
        dest="env_provenance_command", metavar="<subcommand>"
    )
    env_parser.set_defaults(func=_no_subcommand_handler(env_parser))

    add_emit_parser(env_sub, _add_format_arg)
    _add_scan_parser(env_sub, _add_format_arg)
    _add_lint_envelope_parser(env_sub, _add_format_arg)
    add_check_engine_parser(env_sub, _add_format_arg)


def add_emit_parser(
    env_sub: argparse._SubParsersAction, add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``emit`` subcommand of ``env-provenance``."""
    emit_parser = env_sub.add_parser(
        "emit",
        help="emit the environment-provenance block for an evidence record",
        description=(
            "Emit the environment-provenance block: schema_version, host_id, "
            "os (system/release/machine), python_version, klt_version, "
            "klayout_version, and any --path entries normalised to "
            "repo-relative form. A path outside the repo is reported as "
            "{path: null, scope: 'external'} -- never as an absolute path; "
            "pin such an input by identity (name/version/content hash) "
            "instead. Refuses to emit (exit 1) if any collected value would "
            "carry a local identifier."
        ),
    )
    emit_parser.add_argument(
        "--path",
        dest="paths",
        action="append",
        metavar="LABEL=PATH",
        default=None,
        help=(
            "a path to record under LABEL, normalised repo-relative (e.g. "
            "--path netlist=sim/bandgap/bandgap.spice). Repeatable."
        ),
    )
    emit_parser.add_argument(
        "--repo-root",
        dest="repo_root",
        metavar="PATH",
        default=None,
        help=(
            "the repo root each --path entry is normalised against, for a "
            "caller that cannot cd into the checkout a record belongs to "
            "(default: discovered automatically). Relative --path values "
            "still resolve from the current directory."
        ),
    )
    add_format_arg(emit_parser)
    emit_parser.set_defaults(func=env_provenance_cmd.run_emit)


def _add_scan_parser(
    env_sub: argparse._SubParsersAction, add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``scan`` subcommand of ``env-provenance``."""
    scan_parser = env_sub.add_parser(
        "scan",
        help="scan files for home-directory-shaped absolute paths",
        description=(
            "Scan files (e.g. the sim/**/records/*.md a PR adds) for "
            "home-directory-shaped absolute paths -- /Users/<name>/..., "
            "/home/<name>/..., C:\\Users\\<name>\\... A `~/`-rooted path is "
            "not flagged: it names no user. Exits 3 when leaks are found (a "
            "successful run with findings), 0 when clean, 1 if a file cannot "
            "be read. Findings quote the leaking text, so scan output should "
            "not itself be committed to the repo it scanned."
        ),
    )
    scan_parser.add_argument("files", nargs="+", metavar="FILE", help="files to scan")
    add_format_arg(scan_parser)
    scan_parser.set_defaults(func=env_provenance_cmd.run_scan)


def _add_lint_envelope_parser(
    env_sub: argparse._SubParsersAction, add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``lint-envelope`` subcommand of ``env-provenance``."""
    lint_parser = env_sub.add_parser(
        "lint-envelope",
        help="lint committed JSON envelopes for absolute host paths",
        description=(
            "Lint committed `klt --format json` envelopes (or any JSON "
            "artifact) for absolute host paths, reporting the offending "
            "field by dotted path (issue #2224). Distinct from `scan`: that "
            "asks 'does this record name a person' and matches home-shaped "
            "paths in arbitrary text; this asks 'does every reference still "
            "resolve on another checkout' and matches ANY absolute path -- "
            "/opt/build/out.def and /tmp/run-3/top.gds name nobody and still "
            "make a regenerated artifact byte-differ, which is how a "
            "committed corpus artifact broke cross-checkout comparison "
            "downstream. Declare genuinely machine-wide PDK/tool install "
            "locations with --allow-prefix; nothing is allowed by default "
            "(a lint whose verdict depends on the linting machine's "
            "environment cannot be trusted in CI). Exits 3 when findings "
            "exist, 0 when clean, 1 if a file cannot be read or is not "
            "valid JSON."
        ),
    )
    lint_parser.add_argument(
        "files", nargs="+", metavar="FILE", help="JSON envelope files to lint"
    )
    lint_parser.add_argument(
        "--allow-prefix",
        dest="allow_prefixes",
        action="append",
        metavar="PREFIX",
        default=None,
        help=(
            "an absolute install prefix that may legitimately appear (e.g. "
            "--allow-prefix /usr/share/pdk). Matched on a path-component "
            "boundary, so /opt/pdk admits /opt/pdk/sky130A/... but not "
            "/opt/pdk-scratch/... Repeatable."
        ),
    )
    lint_parser.add_argument(
        "--json-stream",
        action="store_true",
        help="treat each FILE as whitespace-separated JSON documents (default: each"
        " FILE is a single JSON document); findings gain a 0-based `document` index",
    )
    add_format_arg(lint_parser)
    lint_parser.set_defaults(func=env_provenance_cmd.run_lint_envelope)


def add_check_engine_parser(
    env_sub: argparse._SubParsersAction, add_format_arg: Callable[..., Any]
) -> None:
    """Register the ``check-engine`` subcommand of ``env-provenance`` (issue #8511)."""
    check_parser = env_sub.add_parser(
        "check-engine",
        help=(
            "check committed reports' recorded KLayout engine version "
            "against this environment"
        ),
        description=(
            "Compare each committed `klt --format json` report's recorded "
            "KLayout engine version with the engine this environment would "
            "use (issue #8511), so drift under an unchanged klayout-tools pin "
            "is detectable from the report itself. A report carrying "
            "provenance.klayout_module_version (`klt drc --engine klayout`, "
            "or the `klayout-runset` engine of `klt lvs`/`klt extract`) "
            "names the standalone application in provenance.klayout_version: "
            "that is compared with the selected application's own -v "
            "(--klayout-binary, then $KLT_KLAYOUT_BINARY, then `klayout` on "
            "PATH), and the pip wheel is compared separately and reported "
            "as `wheel`. Any other report's provenance.klayout_version is the "
            "pip wheel, which is what is compared. Exits 0 only when every "
            "file matches; 3 when any file differs, records no engine "
            "version (unrecorded) or has no determinable current engine "
            "(unresolved); 1 if a file cannot be read, is not valid JSON, "
            "or a named --klayout-binary/$KLT_KLAYOUT_BINARY is not runnable."
        ),
    )
    check_parser.add_argument(
        "files",
        nargs="+",
        metavar="FILE",
        help="committed JSON reports to check (.json or .json.gz)",
    )
    check_parser.add_argument(
        "--klayout-binary",
        dest="klayout_binary",
        metavar="PATH",
        default=None,
        help=(
            "the standalone KLayout application a binary-backed report is "
            "compared against; defaults to $KLT_KLAYOUT_BINARY, else `klayout` "
            "on PATH (the order `klt drc --engine klayout` uses)"
        ),
    )
    add_format_arg(check_parser)
    check_parser.set_defaults(func=env_provenance_cmd.run_check_engine)
