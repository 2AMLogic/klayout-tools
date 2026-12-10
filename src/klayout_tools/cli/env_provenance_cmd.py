"""``klt env-provenance`` commands: emit committable environment provenance,
and scan committed records for the identifiers it exists to keep out
(issue #1254).

- ``emit`` -- the reference environment-provenance block an evidence-record
  writer should embed: repo-relative paths only, a pseudonymous
  ``host-<8hex>`` id, no login. For a Python harness, importing
  :func:`klayout_tools.env_provenance.environment_provenance` directly is the
  same payload without a subprocess; this subcommand is for shell/`jq`
  harnesses and for eyeballing what would be recorded. ``--repo-root`` names
  the checkout the ``--path`` entries are scoped to, for a caller that cannot
  ``cd`` into it (issue #8854).
- ``scan`` -- report home-directory-shaped absolute paths in existing files
  (e.g. newly-added ``sim/**/records/*.md`` in a PR), so a regression is
  caught before it is committed rather than by a disclosure audit afterwards.
- ``lint-envelope`` (issue #2224) -- report **any** absolute host path in a
  committed JSON envelope, by field. Where ``scan`` asks "does this name a
  person", this asks "does this still resolve on another checkout":
  ``/opt/build/out.def`` names nobody and still makes a regenerated artifact
  byte-differ, which is how 2AMLogic/gf180-surge#39 broke.
- ``check-engine`` (issue #8511) -- compare each committed report's recorded
  KLayout engine version with the engine this environment would use, so
  drift under an unchanged ``klayout-tools`` pin is detectable from the
  report itself. See :mod:`klayout_tools.env_provenance_check_engine` for
  which recorded version is the engine.

All four emit through the shared envelope helpers in :mod:`.output` -- see
``docs/json-contract.md``.

Exit codes:
    0 - emitted, or scanned/linted/checked with no findings
    1 - failed to run (a malformed ``--path``, an unreadable file, a file
        that is not valid JSON, a ``--klayout-binary``/``$KLT_KLAYOUT_BINARY``
        override that is not runnable, or a payload that would have leaked) --
        ``output.ERROR_EXIT_CODE``
    3 - ``scan``/``lint-envelope``/``check-engine`` only: the run succeeded
        and found something (mirroring ``klt drc``'s exit 3); for
        ``check-engine`` any file that is not ``match``
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand.)
"""

from __future__ import annotations

import argparse

from ..env_provenance import (
    LEAKS_FOUND_EXIT_CODE,
    EnvironmentProvenanceError,
    environment_provenance,
    lint_envelope_files,
    render_text_lines,
    scan_files,
)
from ..env_provenance_check_engine import MATCH, check_engine_files
from ..env_provenance_json_stream import lint_envelope_files_json_stream
from .output import emit_error, emit_success


def run_emit(args: argparse.Namespace) -> int:
    paths: dict[str, str] = {}
    for raw in args.paths or []:
        label, separator, value = raw.partition("=")
        if not separator or not label:
            return emit_error(
                "env-provenance emit",
                f"--path must be given as LABEL=PATH (got {raw!r})",
                args.format,
            )
        paths[label] = value

    try:
        report = environment_provenance(paths=paths, repo_root=args.repo_root)
    except EnvironmentProvenanceError as exc:
        return emit_error("env-provenance emit", str(exc), args.format)

    emit_success(report, args.format, _print_emit_text)
    return 0


def _print_emit_text(report: dict) -> None:
    for line in render_text_lines(report):
        print(line)


def run_scan(args: argparse.Namespace) -> int:
    try:
        report = scan_files(args.files)
    except EnvironmentProvenanceError as exc:
        return emit_error("env-provenance scan", str(exc), args.format)

    emit_success(report, args.format, _print_scan_text)
    return LEAKS_FOUND_EXIT_CODE if report["leak_count"] else 0


def _print_scan_text(report: dict) -> None:
    for entry in report["files"]:
        for leak in entry["leaks"]:
            print(f"{entry['file']}:{leak['line']}: {leak['kind']}: {leak['match']}")
    print(
        f"{report['status']}: {report['leak_count']} leak(s) in "
        f"{len(report['files'])} file(s)"
    )


def run_lint_envelope(args: argparse.Namespace) -> int:
    try:
        if args.json_stream:
            report = lint_envelope_files_json_stream(
                args.files, allow_prefixes=args.allow_prefixes or []
            )
        else:
            report = lint_envelope_files(
                args.files, allow_prefixes=args.allow_prefixes or []
            )
    except EnvironmentProvenanceError as exc:
        return emit_error("env-provenance lint-envelope", str(exc), args.format)

    emit_success(report, args.format, _print_lint_envelope_text)
    return LEAKS_FOUND_EXIT_CODE if report["finding_count"] else 0


def _print_lint_envelope_text(report: dict) -> None:
    for entry in report["files"]:
        for finding in entry["findings"]:
            if "document" in finding:
                print(
                    f"{entry['file']}[{finding['document']}]: "
                    f"{finding['field']}: {finding['match']}"
                )
            else:
                print(f"{entry['file']}: {finding['field']}: {finding['match']}")
    print(
        f"{report['status']}: {report['finding_count']} absolute path(s) in "
        f"{len(report['files'])} file(s)"
    )
    if report["finding_count"]:
        print(report["recommendation"])


def run_check_engine(args: argparse.Namespace) -> int:
    try:
        report = check_engine_files(args.files, klayout_binary=args.klayout_binary)
    except EnvironmentProvenanceError as exc:
        return emit_error("env-provenance check-engine", str(exc), args.format)

    emit_success(report, args.format, _print_check_engine_text)
    return LEAKS_FOUND_EXIT_CODE if report["status"] != MATCH else 0


def _describe_engine(entry: dict) -> str:
    """``<kind> <recorded> recorded, <actual> running`` for the engine
    comparison, plus the pip-wheel comparison of a binary-backed report."""
    kind, recorded = entry["engine"], entry["recorded"]
    if kind is None:
        return "no engine version recorded"
    label = "standalone klayout" if kind == "binary" else "klayout wheel"
    if recorded is None:
        text = f"{label}: no version recorded"
    else:
        text = f"{label} {recorded} recorded, {entry['actual'] or 'none'} running"
    wheel = entry["wheel"]
    if wheel is not None:
        text += (
            f"; pip wheel {wheel['recorded'] or 'none'} recorded, "
            f"{wheel['actual'] or 'none'} running ({wheel['status']})"
        )
    return text


def _print_check_engine_text(report: dict) -> None:
    for entry in report["files"]:
        print(f"{entry['file']}: {entry['status']} ({_describe_engine(entry)})")
        if entry["remedy"]:
            print(f"  {entry['remedy']}")
    running = report["environment"]
    wheel_version = running["klayout_wheel_version"] or "version unknown"
    current = f"klayout wheel {wheel_version}"
    if running["klayout_binary"] is not None:
        version = running["klayout_binary_version"] or "version unknown"
        current += f"; standalone klayout {version} at {running['klayout_binary']}"
    not_matching = sum(entry["status"] != MATCH for entry in report["files"])
    print(
        f"{report['status']}: {report['file_count']} file(s), "
        f"{not_matching} not matching (running: {current})"
    )
    if report["wheel_status"] not in (None, MATCH):
        print(f"wheel comparison: {report['wheel_status']}")


def add_check_engine_parser(
    env_sub: argparse._SubParsersAction, add_format_arg
) -> None:
    """Register ``check-engine`` beside ``emit``/``scan``/``lint-envelope``
    (issue #8511). Lives here, not in ``cli/parser.py``, so that module
    stays at its file-size ratchet ceiling; ``parser.py`` calls this."""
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
    check_parser.set_defaults(func=run_check_engine)
