"""``klt evidence`` and ``klt kb`` argument parsers (moved out of
``parser.py`` as a pure move under #3962). Parser registration for the
``evidence`` verb (``record``, ``lint``, ``claims``, ``render``,
``canonicalize``) and the ``kb`` verb (``list``, ``show``, ``search``,
``validate``) lives here; the ``run_*`` handlers stay in :mod:`.evidence_cmd`
and :mod:`.kb_cmd`. Parser-wide helpers are callables the caller passes in, so
this module never imports :mod:`parser` back.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import evidence_cmd, kb_cmd


def add_evidence_parser(
    subparsers: argparse._SubParsersAction,
    _no_subcommand_handler: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``evidence`` verb (#4044): the ``evidence-record/1`` writer
    (docs/design/sim-evidence-discipline-spike.md) + lint/claims/render/canon."""
    evidence_parser = subparsers.add_parser(
        "evidence",
        help="evidence records around finished klt sim / klt pex runs",
        description=(
            "Evidence records around finished `klt sim` / `klt pex` runs. "
            "`record` wraps the untouched report with git provenance, a "
            "dirty-inputs flag, pins and the per-corner snapshot, never "
            "overwriting. `canonicalize` emits a report's `--rerun` view."
        ),
    )
    evidence_sub = evidence_parser.add_subparsers(
        dest="evidence_command", metavar="<subcommand>"
    )
    evidence_parser.set_defaults(func=_no_subcommand_handler(evidence_parser))

    record_parser = evidence_sub.add_parser(
        "record",
        help="write one evidence-record/1 file",
        description=(
            "Write <root>/evidence/sim/<block>/<scope>/<YYYYMMDD>-<HHMMSS>-"
            "<short-sha>.json (UTC time, git short SHA of --root) plus a "
            "<id>.d/ sidecar with per-corner corner.cir and log copied from "
            "the report's artifacts. Exits 1 if the record exists (no "
            "--force), --root is not a git work tree, or the wrapper "
            "metadata would carry a local identifier."
        ),
    )
    record_parser.add_argument(
        "report", help="raw klt sim / klt pex JSON report (the -o file)"
    )
    record_parser.add_argument(
        "--request", required=True, help="request JSON the report was produced from"
    )
    record_parser.add_argument("--block", required=True, help="design under test")
    record_parser.add_argument(
        "--scope", required=True, help="evidence scope slug (e.g. full-pvt)"
    )
    record_parser.add_argument(
        "--subset-reason",
        default=None,
        help="why this run is a subset of the full corner matrix",
    )
    record_parser.add_argument(
        "--supersedes",
        action="append",
        metavar="PATH",
        default=None,
        help="an existing record this one supersedes (repeatable)",
    )
    record_parser.add_argument(
        "--root",
        default=".",
        help="git work tree the record is written into (default: cwd)",
    )
    record_parser.add_argument(
        "--extensions",
        metavar="FILE.json",
        default=None,
        help="opaque JSON object stored verbatim under `extensions`",
    )
    record_parser.add_argument(
        "--input",
        dest="inputs",
        action="append",
        metavar="PATH",
        default=None,
        help="extra input (e.g. the netlist) included in the dirty_inputs "
        "check (repeatable)",
    )
    _add_format_arg(record_parser)
    record_parser.set_defaults(func=evidence_cmd.run_record)

    lint_parser = evidence_sub.add_parser(
        "lint",
        help="lint the evidence-record/1 files under a repo",
        description=(
            "Audit <root>/evidence/sim: record shape, id/filename, append-only "
            "history (git diff vs --base), supersession chains, sidecar "
            "SHA-256s and re-derivation of the klt sim verdict. Exits 0 clean, "
            "1 on findings. --schema adds repo-specific required fields, "
            "allowed extensions keys and a corner-id pattern."
        ),
    )
    lint_parser.add_argument(
        "root", nargs="?", default=".", help="git work tree to lint (default: cwd)"
    )
    lint_parser.add_argument(
        "--base",
        default="origin/main",
        help="ref the append-only check diffs against (default: origin/main)",
    )
    lint_parser.add_argument(
        "--schema",
        metavar="FILE.json",
        help="flat declarative repo schema: required_fields, extension_keys, "
        "corner_id_pattern",
    )
    lint_parser.add_argument(
        "--no-append-only",
        action="store_true",
        help="skip the git-diff append-only check (e.g. no base ref available)",
    )
    _add_format_arg(lint_parser)
    lint_parser.set_defaults(func=evidence_cmd.run_lint)
    evidence_cmd.add_claims_parser(evidence_sub, _add_format_arg)
    evidence_cmd.add_render_parser(evidence_sub, _add_format_arg)
    evidence_cmd.add_canonicalize_parser(evidence_sub, _add_format_arg)


def add_kb_parser(
    subparsers: argparse._SubParsersAction,
    _no_subcommand_handler: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``kb`` verb with nested ``list``/``show``/``search``/
    ``validate`` subcommands, mirroring ``pdk``'s grouped-verb pattern (see
    ``parsers/pdk.py``): ``--format`` stays a per-subcommand option.
    """
    kb_parser = subparsers.add_parser(
        "kb",
        help="query the circuit-design knowledge base (kb/)",
        description=(
            "Query kb/, the flat-files corpus of published circuit designs "
            "(topology, sizing strategy, layout idioms) the LLM reasoning "
            "module draws on -- see kb/README.md for the schema and "
            "sourcing rules. Runs entirely against the local repo checkout; "
            "no network access."
        ),
    )
    kb_sub = kb_parser.add_subparsers(dest="kb_command", metavar="<subcommand>")

    kb_parser.set_defaults(func=_no_subcommand_handler(kb_parser))

    list_parser = kb_sub.add_parser(
        "list",
        help="list id, title, spec_class for every kb entry",
        description="Enumerate every kb/entries/*.json entry, id-sorted.",
    )
    _add_format_arg(list_parser)
    list_parser.set_defaults(func=kb_cmd.run_list)

    show_parser = kb_sub.add_parser(
        "show",
        help="show the full kb entry for <id>",
        description="Print the full kb/entries/<id>.json entry.",
    )
    show_parser.add_argument(
        "id", help="entry id (kb/entries/<id>.json's filename stem)"
    )
    _add_format_arg(show_parser)
    show_parser.set_defaults(func=kb_cmd.run_show)

    search_parser = kb_sub.add_parser(
        "search",
        help="keyword and/or numeric search over kb entries",
        description=(
            "Case-insensitive keyword match over title, topology, "
            "spec_class, layout_idioms, and notes, optionally narrowed by "
            "numeric --where filters over an entry's measured.figures and/or "
            "an exact --pdk match against measured.pdk. Plain substring "
            "search for the keyword -- no embeddings, no index "
            "(kb/README.md's flat-files design)."
        ),
    )
    search_parser.add_argument(
        "query", nargs="?", default="", help="keyword to search for (optional)"
    )
    search_parser.add_argument(
        "--where",
        action="append",
        metavar="<figure><op><value>",
        help=(
            "Numeric filter over measured.figures, e.g. 'av_db>=40'. op is "
            "one of >=, <=, ==, !=, >, <. Repeatable -- every --where must "
            "match (AND). An entry with no measured block never matches."
        ),
    )
    search_parser.add_argument(
        "--pdk",
        metavar="<pdk>",
        help="Exact (case-insensitive) match against measured.pdk, e.g. 'sky130'.",
    )
    _add_format_arg(search_parser)
    search_parser.set_defaults(func=kb_cmd.run_search)

    validate_parser = kb_sub.add_parser(
        "validate",
        help="validate every kb entry against the schema",
        description=(
            "Validate that every kb/entries/*.json entry parses, conforms "
            "to kb/schema/entry.schema.json, and has an id matching its "
            "filename stem. Exits nonzero if any entry is invalid -- "
            "suitable for a CI gate."
        ),
    )
    validate_parser.add_argument(
        "--recheck-measured",
        action="store_true",
        help=(
            "Additionally re-run every distinct measured.figures[].testbench "
            "via klt sim and fail if a recorded figure value has drifted "
            "beyond a fixed relative tolerance from what the testbench now "
            "produces. Expensive (actually simulates every measured entry) "
            "-- intended for the nightly kb-drift-canary workflow, not "
            "every-PR CI."
        ),
    )
    _add_format_arg(validate_parser)
    validate_parser.set_defaults(func=kb_cmd.run_validate)
