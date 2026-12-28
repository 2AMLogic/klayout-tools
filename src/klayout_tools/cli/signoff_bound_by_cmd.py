"""``klt signoff --bound-by`` CLI mode (issue #10832).

Flag-combination validation, dispatch and the courtesy text rendering for the
one ``klt signoff`` mode that answers a question instead of grading or
attesting: which git-tracked inventories bind a file, asked before the file
is edited. Kept out of :mod:`klayout_tools.cli.signoff_cmd` for the per-file
size ratchet (the same reason :mod:`.signoff_diff_cmd` and
:mod:`.signoff_repin_cmd` exist), and dispatched through
:func:`klayout_tools.cli.signoff_attest_cmd.maybe_run_attest` -- the
attestation family's own dispatch, which ``--record-run`` rides as well;
the lookup itself lives in :mod:`klayout_tools.signoff_bound_by`.

Exit codes: ``0`` for any completed query, a path bound by nothing included
-- the answer is in the payload, not the code -- and that is what a
pre-commit or pre-push hook reads. ``2`` for a usage error the mode detects
itself: another mode's flag, or a queried path that is not
repository-relative. ``1`` when nothing could be scanned: not inside a git
checkout, or git could not list the tracked files. The report modes'
``--artifact-manifest``/``--reproducible``/``--require-grading-ruleset``
never reach this mode: the dispatcher's shared pre-dispatch check refuses
them first (exit ``1``, "only applies to --manifest/--fleet").
"""

from __future__ import annotations

import argparse
from typing import Any

from ..signoff_base import AttestationError, SignoffError
from ..signoff_bound_by import bound_by
from ._stdout_encoding import encodable_on_stdout, escaped
from .output import EXIT_USAGE_ERROR, emit_error, emit_success

#: A completed query is not a failure, a path bound by nothing included.
EXIT_OK = 0

#: The text remark on an unbound path git does not know: it may be mistyped.
_NOT_TRACKED = " (not a git-tracked file; paths start at the repository root)"

#: ``--bound-by`` refuses every flag that selects another mode or names a
#: grading input it cannot use, by name -- ``(flag, attribute)``; a truthy
#: attribute is the refusal (the shape ``--diff-reports`` and ``--repin``
#: use). ``--repo-root`` is here for the reason ``--describe-grader`` refuses
#: it: the scan has one source, the checkout around the cwd, so the flag
#: would be silently ignored. ``--cwd``/``--timeout-s``/``--update-tool-pin``
#: and ``--offline`` are refused ahead of dispatch by
#: :mod:`.signoff_attest_cmd`'s ``usage_error`` with their own wording.
_BOUND_BY_EXCLUSIVE_FLAGS = (
    ("--manifest", "manifest"),
    ("--fleet", "fleet"),
    ("--attest", "attest"),
    ("--inventory", "inventory"),
    ("--input", "attest_input"),
    ("--generator", "generator"),
    ("--regenerated-hash", "regenerated_hash"),
    ("--hash-kind", "hash_kind"),
    ("--require-build-match", "require_build_match"),
    ("--skip-local-only", "skip_local_only"),
    ("--records", "records"),
    ("--retry-failed", "retry_failed"),
    ("--check", "check"),
    ("--describe-grader", "describe_grader"),
    ("--repin", "repin"),
    ("--require-grading-ruleset", "require_grading_ruleset"),
    ("--tiers-doc", "tiers_doc"),
    ("--repo-root", "repo_root"),
    ("--artifact-manifest", "artifact_manifest"),
    ("--allow-generator-exec", "allow_generator_exec"),
    ("--generator-approvals", "generator_approvals"),
    ("--reproducible", "reproducible"),
    ("--record-run", "record_run"),
    ("--diff-reports", "diff_reports"),
    ("-o/--output", "output"),
)


def _bound_by_usage_problem(args: argparse.Namespace) -> str | None:
    """The one-line reason ``--bound-by`` cannot run as invoked, else
    ``None`` -- the shape :mod:`.signoff_flags`' checks return. Another
    mode's flag is named before a positional argument, because
    ``--record-run -- CMD`` puts ``CMD`` in the positional list: the caller
    asked to record a command, not to aggregate envelopes."""
    stray = [
        flag
        for flag, attr in _BOUND_BY_EXCLUSIVE_FLAGS
        if getattr(args, attr, None) not in (None, False)
    ]
    if stray:
        return (
            f"--bound-by cannot be combined with {'/'.join(stray)} (it reads "
            "the tracked inventories; it attests, grades, runs and writes nothing)"
        )
    if args.files:
        return "--bound-by cannot be combined with positional envelope <file> arguments"
    return None


def run_bound_by(args: argparse.Namespace) -> int:
    """``klt signoff --bound-by PATH...``: look the paths up, or refuse.

    Dispatched from :func:`klayout_tools.cli.signoff_attest_cmd.maybe_run_attest`,
    where ``--record-run`` rides too -- ahead of ``--attest`` and of the
    non-``--attest`` flag check, which knows neither flag. The modes
    dispatched before it (``--diff-reports``, ``--repin``, ``--record-run``)
    refuse ``--bound-by`` by their own tables, so no mode ever silently
    ignores another's flag.
    """
    problem = _bound_by_usage_problem(args)
    if problem is not None:
        return emit_error("signoff", problem, args.format, exit_code=EXIT_USAGE_ERROR)
    try:
        result = bound_by(args.bound_by)
    except AttestationError as exc:
        # Raised for one thing only: a queried path that is not
        # repository-relative, which is the caller's argument, not the
        # checkout's state.
        return emit_error(
            "signoff",
            str(exc),
            args.format,
            exit_code=EXIT_USAGE_ERROR,
            carried=args.bound_by,
        )
    except SignoffError as exc:
        return emit_error("signoff", str(exc), args.format)
    emit_success(result, args.format, _print_text)
    return EXIT_OK


def _shown(value: object) -> str:
    """``value`` as a text line may carry it: control characters as visible
    escapes, and whatever a ``surrogateescape`` stdout cannot encode too."""
    return encodable_on_stdout(escaped(value))


def _print_text(result: dict[str, Any]) -> None:
    """Courtesy rendering of the ``--bound-by`` payload; the JSON is the
    contract. One block per queried path in the order given, then the
    inventories that could not be read -- a caveat on every answer above.
    Every name from the caller or the checkout is printed ``_shown``."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in result["bound_by"]:
        grouped.setdefault(record["path"], []).append(record)
    for path in result["paths"]:
        records = grouped.get(path, ())
        if not records:
            remark = _NOT_TRACKED if path in result["not_tracked"] else ""
            print(f"{_shown(path)} is bound by no git-tracked inventory{remark}")
            continue
        plural = "inventory" if len(records) == 1 else "inventories"
        print(f"{_shown(path)} is bound by {len(records)} {plural}:")
        for line in _record_lines(records):
            print(f"  {line}")
    unreadable = result["unreadable"]
    if unreadable:
        plural = "inventory" if len(unreadable) == 1 else "inventories"
        print(
            f"{len(unreadable)} tracked {plural} could not be read and may bind "
            "any of these paths:"
        )
        for entry in unreadable:
            print(f"  {_shown(entry['inventory'])}: {_shown(entry['reason'])}")


def _record_lines(records: list[dict[str, Any]]) -> list[str]:
    """One line per inventory -- its path, the item, the list(s) naming the
    file and the mode -- with the columns aligned within the group."""
    columns = (
        [_shown(record["inventory"]) for record in records],
        [f"item {record['t1_item']}" for record in records],
        [", ".join(record["lists"]) for record in records],
    )
    widths = [max(map(len, column)) for column in columns]
    return [
        f"{inventory:<{widths[0]}}  {item:<{widths[1]}}  {lists:<{widths[2]}}  {mode}"
        for inventory, item, lists, mode in zip(
            *columns, map(_mode_label, records), strict=True
        )
    ]


def _mode_label(record: dict[str, Any]) -> str:
    """The mode as a line prints it: a ``yaml`` entry's ``select`` follows it,
    then how the inventory spells the path if it does so differently."""
    select = record.get("select")
    label = f"{record['mode']} {_shown(select)}" if select else record["mode"]
    spelled = record.get("spelled_as")
    if spelled:
        label += f" (listed as {', '.join(map(_shown, spelled))})"
    return label
