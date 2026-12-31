"""``klt drc`` KLayout-application flags (split out of ``parser.py``, issue
#4950, to keep that module under its file-size ceiling)."""

import argparse

from .. import drc_batch
from .._batch_tree import MAX_BATCH_TREE_BYTES
from ..deck_hash_assertion import EXPECTED_FORM
from ._batch_parser_args import add_wait_for_capacity_arg

#: Dests kept out of the request-document conflict table: the listing modes
#: (issues #2768/#5444), ``--print-deck-hash`` (issue #11421) and the
#: ``--backend batch`` flags (issue #8360), which say where the run goes or
#: what it prints rather than what it checks, so they combine with a request
#: document.
DRC_ARGV_FLAG_EXCLUDE = (
    "list_rules",
    "list_rule_categories",
    "print_deck_hash",
    "backend",
    "batch_timeout_s",
    "wait_for_capacity",
    "batch_root",
    "batch_include",
    "batch_exclude",
)

#: ``drc_batch.DECK_TIMEOUT_SHARE`` as help text spells it (issue #11420):
#: a literal ``%`` is doubled, because ``argparse`` runs every help string
#: through ``%`` formatting.
_DECK_TIMEOUT_SHARE = f"{drc_batch.DECK_TIMEOUT_SHARE:.0%}".replace("%", "%%")


def _input_hash_arg_type(value: str) -> str:
    """argparse ``type=`` for ``--expect-input-hash``: a malformed pin is a
    usage error (exit 2) before anything is submitted."""
    if not EXPECTED_FORM.fullmatch(value):
        raise argparse.ArgumentTypeError(
            f"must be 'sha256:<64 hex>' in lower case (got {value!r})"
        )
    return value


def add_timeout_and_batch_args(drc_parser: argparse.ArgumentParser) -> None:
    """``--timeout-s`` plus the ``--backend batch`` flags (issue #8360)."""
    drc_parser.add_argument(
        "--timeout-s",
        dest="timeout_s",
        type=float,
        default=None,
        help=(
            "wall-clock budget in seconds for each klayout subprocess "
            "(--engine klayout or both only). Default: 300 locally. With "
            "--backend batch a stated value reaches the runner unchanged, and "
            "an unstated one is derived as "
            f"{_DECK_TIMEOUT_SHARE} of --batch-timeout-s, so a "
            "large layout is not cut off at the local default after the "
            "capacity wait. Request field: timeout_s"
        ),
    )
    drc_parser.add_argument(
        "--backend",
        choices=drc_batch.SUPPORTED_BACKENDS,
        default=None,
        help=(
            "where DRC runs: 'local' (this host) or 'batch' (the batch "
            "runner, through the same S3 job contract as `klt extract "
            "--backend batch`; requires --pdk). Default: $KLT_DRC_BACKEND, "
            "else 'local'. A batch failure is an error (exit 1), never a "
            "fallback to a local run. One layout per job; not with --check/"
            "--rerun/--list-rules/--list-rule-categories. See "
            "docs/cli/drc.md's 'Batch backend'"
        ),
    )
    drc_parser.add_argument(
        "--batch-timeout-s",
        dest="batch_timeout_s",
        type=float,
        default=drc_batch.DEFAULT_TIMEOUT_S,
        help=(
            "--backend batch only: wall-clock bound on the runner's `klt drc` "
            f"in seconds (default: {drc_batch.DEFAULT_TIMEOUT_S:g}). The job's "
            "timeout is this plus the batch overhead (120 s), and one whose "
            "bound exceeds the fleet's whole-job ceiling is refused before "
            "submission with batch_job_ceiling_exceeded. That ceiling is "
            "3600 s by default (so at most 3480 s here) and follows the "
            "fleet's configuration, so the effective limit may be higher. "
            "With --engine klayout or both and no --timeout-s stated, each "
            f"klayout subprocess gets {_DECK_TIMEOUT_SHARE} of this as its "
            "budget"
        ),
    )
    add_wait_for_capacity_arg(drc_parser, "Request field: `batch.capacity_wait_s`.")
    drc_parser.add_argument(
        "--expect-input-hash",
        dest="expect_input_hash",
        type=_input_hash_arg_type,
        metavar="HASH",
        default=None,
        help=(
            "--backend batch --engine klayout only, and required there when "
            "the layout is an http(s) URL: the 'sha256:<64 hex>' digest of the "
            "exact bytes the URL serves (the gzip file's, for a .gz layout). "
            "The runner fetches the layout itself, so it is neither uploaded "
            "nor capped with the source tree, and DRC starts only if the "
            "digest matches. Request field: expect_input_hash. See "
            "docs/cli/drc.md, 'Release layout by URL'"
        ),
    )
    drc_parser.add_argument(
        "--batch-root",
        dest="batch_root",
        default=None,
        help=(
            "--backend batch only: the directory whose git-tracked files are "
            "uploaded as the job's input tree (default: the layout's git "
            "checkout; for a layout URL, the deck file's, else the current "
            "directory's). The layout path and every input file must be "
            "tracked under it; the uncompressed total is capped at "
            f"{MAX_BATCH_TREE_BYTES // (1024 * 1024)} MiB"
        ),
    )
    for flag, verb in (("--batch-include", "upload only"), ("--batch-exclude", "skip")):
        drc_parser.add_argument(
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


def add_klayout_app_args(drc_parser: argparse.ArgumentParser) -> None:
    """Add native executable selection and execution options."""
    drc_parser.add_argument(
        "--keep-deck-artifacts",
        metavar="DIR",
        help=(
            "keep report.lyrdb and full logs from native run 1 in DIR "
            "(--engine klayout or both)"
        ),
    )
    drc_parser.add_argument(
        "--omit-deck-output",
        action="store_true",
        help=(
            "leave `deck_output` (the deck's captured log, which can carry "
            "timing and memory values) out of the native report, so runs "
            "that differ only there write identical reports (--engine "
            "klayout or both). Not with --check. Request field: "
            "`omit_deck_output`. See docs/cli/drc.md, 'Engine' -> 'klayout'."
        ),
    )
    drc_parser.add_argument(
        "--min-klayout-version",
        dest="min_klayout_version",
        metavar="VERSION",
        default=None,
        help=(
            "minimum standalone KLayout application version (e.g. 0.30.12) "
            "the native deck needs (--engine klayout only; ignored for "
            "--engine curated). The `klayout` on PATH is probed with -v "
            "before the deck runs; an older, missing or unparseable "
            "version fails up front. Omitted: no check. Not bypassed by "
            "--allow-deck-errors/--allow-missing-host-tools, and passing "
            "does not prove the deck is compatible. "
            "See docs/cli/drc.md, 'Engine' -> 'klayout'."
        ),
    )
    drc_parser.add_argument(
        "--klayout-binary",
        dest="klayout_binary",
        metavar="PATH",
        default=None,
        help=(
            "standalone KLayout application to run the native deck with "
            "(--engine klayout/both only). Precedence: this flag, then "
            "$KLT_KLAYOUT_BINARY, then `klayout` on PATH. A named but "
            "non-runnable binary is an error, never a PATH fallback. "
            "Lets a throwaway pinned env supply a newer KLayout than the "
            "distro one. See docs/cli/drc.md, 'Engine' -> 'klayout'."
        ),
    )
    drc_parser.add_argument(
        "--repeat",
        dest="repeat",
        metavar="N",
        default=None,
        help=(
            "run the native deck N times, each in a fresh klayout "
            "subprocess (--engine klayout or both, 1-50). The native report's "
            "`repeat` block records marker-set stability and each run's "
            "violation count and fingerprint. Run 1 supplies the native "
            "verdict and artifacts. With --engine both, the curated deck runs "
            "once and the block appears at reports.native.repeat. An unstable "
            "set warns on stderr. Request field: `repeat`. See docs/cli/drc.md, "
            "'Engine' -> 'klayout' -> 'Pinning the KLayout application'."
        ),
    )


def add_rule_listing_args(drc_input_group: argparse._MutuallyExclusiveGroup) -> None:
    """Add the two listing input modes, ``--list-rules`` (issue #2768) and
    ``--list-rule-categories`` (issue #5444).

    Both read no layout and reach no verdict, so argparse itself rejects
    combining either with ``file``/``--check``/each other; ``file`` is kept
    out of the group and handled by ``parser._require_one_input``.
    """
    drc_input_group.add_argument(
        "--list-rules",
        dest="list_rules",
        action="store_true",
        help=(
            "list the curated --deck's registered rules (id, description, "
            "check kind, layers, scope) and their total count instead of "
            "running DRC: no layout is read and the output is not a DRC "
            "verdict. Requires --deck; not supported with --engine klayout "
            "-- a PDK-native deck has no curated rule registry, so use "
            "--list-rule-categories for it. See docs/cli/drc.md, 'Rule "
            "listing and selection'"
        ),
    )
    drc_input_group.add_argument(
        "--list-rule-categories",
        dest="list_rule_categories",
        action="store_true",
        help=(
            "--engine klayout only (issue #5444): list the rule categories "
            "the native deck declares, instead of running DRC on a layout. "
            "The deck is run under the given --deck-var set against a "
            "tool-generated EMPTY layout, so the set is independent of any "
            "layout being signed off -- unlike copying an accepted run's "
            "own coverage.rule_categories, which is circular. --format "
            "text prints exactly the names, one per line, so stdout "
            "redirects straight into an --expect-rule-categories-file "
            "manifest (notes go to stderr). Categories a deck declares only "
            "inside a geometry-dependent branch are NOT listed; see the "
            "payload's `limitations`. Fails closed (exit 1) if the deck "
            "does not complete or declares nothing. Takes only --deck/"
            "--deck-file/--pdk/--pdk-root/--deck-var/--timeout-s/"
            "--klayout-binary/--min-klayout-version/"
            "--allow-missing-host-tools. See docs/cli/drc.md, 'Rule listing "
            "and selection'"
        ),
    )
