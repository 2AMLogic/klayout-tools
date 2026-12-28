"""``klt signoff --migrate-records`` CLI mode (issue #5947).

Flag-combination validation, dispatch and the courtesy text rendering for
the one ``klt signoff`` mode that rewrites attestation evidence into the
record format. Kept out of :mod:`klayout_tools.cli.signoff_cmd` for the
per-file size ratchet, like ``--repin``; the conversion itself lives in
:mod:`klayout_tools.signoff_attest_migrate`.
"""

from __future__ import annotations

import argparse

from ..signoff import SignoffError
from ..signoff_attest_migrate import (
    SKIP_NOT_ATTESTATION,
    STATUS_UNCHANGED,
    migrate_manifest,
)
from .output import EXIT_USAGE_ERROR, emit_error, emit_success
from .signoff_flags import repo_root_problem
from .signoff_repin_cmd import run_repin

#: Every classic citation was converted (or had nothing to convert).
EXIT_OK = 0
#: At least one citation was refused; the rest were still converted -- the
#: code every ``--check`` here spends on "the committed evidence is not good".
EXIT_REFUSED = 3

#: ``--migrate-records`` refuses every flag that selects another mode or
#: grades something, by name -- ``(flag, attribute)``; a truthy attribute is
#: the refusal. ``-o/--output`` is here too (#6147): the payload goes to
#: stdout, so honouring it would be a new feature and ignoring it would
#: silently discard output the user asked for.
_MIGRATE_EXCLUSIVE_FLAGS = (
    ("--fleet", "fleet"),
    ("--attest", "attest"),
    ("--records", "records"),
    ("--resolve", "resolve"),
    ("--accept-member", "accept_member"),
    ("--check", "check"),
    ("--describe-grader", "describe_grader"),
    ("--reproducible", "reproducible"),
    ("--repin", "repin"),
    ("--diff-reports", "diff_reports"),
    ("--record-run", "record_run"),
    ("--bound-by", "bound_by"),
    ("--retry-failed", "retry_failed"),
    ("-o/--output", "output"),
    ("--require-grading-ruleset", "require_grading_ruleset"),
    ("--tiers-doc", "tiers_doc"),
    ("--allow-generator-exec", "allow_generator_exec"),
    ("--generator-approvals", "generator_approvals"),
    ("--artifact-manifest", "artifact_manifest"),
)

_MIGRATE_NO_MANIFEST = (
    "--migrate-records requires --manifest FILE (the manifest whose classic "
    "attestation citations it converts)"
)


def migrate_usage_problem(
    args: argparse.Namespace, manifest_source: str | None
) -> str | None:
    """The one-line reason ``--migrate-records`` cannot run as invoked, or
    ``None``."""
    if args.files:
        return (
            "--migrate-records cannot be combined with positional envelope "
            "<file> arguments"
        )
    stray = [
        flag
        for flag, attr in _MIGRATE_EXCLUSIVE_FLAGS
        if getattr(args, attr, None) not in (None, False)
    ]
    if stray:
        return (
            f"--migrate-records cannot be combined with {'/'.join(stray)} (it "
            "converts a block manifest's classic attestations in place; it "
            "renders and grades nothing)"
        )
    if not manifest_source:
        return _MIGRATE_NO_MANIFEST
    if manifest_source == "-":
        return (
            "--migrate-records requires a --manifest path it can write back to; "
            "stdin ('-') cannot be rewritten"
        )
    return None


def run_manifest_writer(
    args: argparse.Namespace, manifest_source: str | None
) -> int | None:
    """Dispatch the two modes that rewrite what a block manifest cites --
    ``--migrate-records``, then ``--repin`` -- or ``None`` when neither was
    asked for. Both are answered before any mode would read the manifest:
    a flag that writes must never be quietly ignored (``--repin --attest 9``
    refuses the combination, issue #5527). Migration goes first so that
    ``--migrate-records --repin`` reaches its refusal before anything is
    written."""
    if getattr(args, "migrate_records", False):
        return run_migrate(args, manifest_source)
    if getattr(args, "repin", False):
        return run_repin(args, manifest_source)
    return None


def run_migrate(args: argparse.Namespace, manifest_source: str | None) -> int:
    """``klt signoff --migrate-records --manifest FILE`` (issue #5947)."""
    problem = migrate_usage_problem(args, manifest_source)
    if problem is not None or not manifest_source:
        return emit_error(
            "signoff", problem or _MIGRATE_NO_MANIFEST, args.format, EXIT_USAGE_ERROR
        )
    repo_root = getattr(args, "repo_root", None)
    root_problem = repo_root_problem(repo_root)
    if root_problem is not None:
        return emit_error("signoff", root_problem, args.format)

    try:
        result = migrate_manifest(manifest_source, repo_root=repo_root)
    except SignoffError as exc:
        return emit_error("signoff", str(exc), args.format)

    emit_success(result, args.format, _print_text)
    return EXIT_REFUSED if result["refused_count"] else EXIT_OK


def _print_text(result: dict) -> None:
    """Courtesy rendering of the ``--migrate-records`` payload; the JSON is
    the contract. Citations that are not klt attestations (drc reports, sim
    envelopes, hand-written generic envelopes) are counted, not listed."""
    if (
        result["status"] == STATUS_UNCHANGED
        and not result["skipped"]
        and not result["refused"]
    ):
        print(
            f"{result['manifest']}: no classic attestation to convert (not rewritten)"
        )
        return
    quiet = 0
    for record in result["skipped"]:
        if record["reason"] == SKIP_NOT_ATTESTATION:
            quiet += 1
        else:
            print(f"skipped item {_label(record)} ({record.get('file')}):")
            print(f"  {record['reason']}")
    if quiet:
        print(f"{quiet} citation(s) are not klt signoff --attest envelopes: left alone")
    for record in result["migrated"]:
        print(
            f"converted item {_label(record)} ({record['file']}): "
            f"{record['members']} pin(s) -> {record['records']}, "
            f"{record['judgments']} judgment(s) carried; {_pin(record)}"
        )
    for record in result["refused"]:
        print(f"refused item {_label(record)}: {record['reason']}: {record['detail']}")
    verb = "rewritten" if result["status"] != STATUS_UNCHANGED else "not rewritten"
    print(
        f"{result['manifest']}: {result['migrated_count']} converted, "
        f"{result['skipped_count']} skipped, {result['refused_count']} refused "
        f"({verb})"
    )
    if result["migrated_count"]:
        print(
            "next: git add the .records file(s) before grading with --manifest "
            "(the git index is the grading basis), then compare --check and "
            "--manifest with the classic baseline"
        )


def _label(record: dict) -> str:
    label = str(record["item"])
    if (group_index := record.get("group_index")) is not None:
        label = f"{label}[{group_index}]"
    if record["index"] is not None:
        label = f"{label}[{record['index']}]"
    return label


def _pin(record: dict) -> str:
    old, new = record["old_content_hash"], record["new_content_hash"]
    if old is None:
        return "manifest entry unpinned, left so"
    if old == new:
        return "manifest pin unchanged"
    return f"manifest pin {old} -> {new}"
