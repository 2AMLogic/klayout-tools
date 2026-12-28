"""``klt signoff --attest ... -o OUT --skip-local-only`` (issue #5209).

Refresh an attestation on a host that cannot run its ``local_only`` commands:
those commands are not executed; their outcome is carried from the envelope
being refreshed (``OUT``), exactly as ``--check`` carries it. Every other
check is recomputed. Split out of :mod:`.signoff_attest` for the file-size
ratchet.
"""

from __future__ import annotations

import fnmatch
import os
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from functools import partial
from typing import Any

from . import signoff_attest_retry as retry
from . import signoff_records, signoff_records_guard
from .signoff_attest import (
    _PATH_LISTS,
    STREAM_ATTESTABLE_ITEM,
    AttestationError,
    _load_committed_attestation,
    _read_inventory,
    build_attestation,
    check_attestation,
    render_envelope,
    write_attestation,
)
from .signoff_attest_build import add_require_build_match_argument
from .signoff_attest_build import flag_problem as _build_match_problem
from .signoff_attest_drift import SKIPPED_CHECK_KEYS
from .signoff_attest_glob import _inventory_globs
from .signoff_attest_resolve import Resolution, current_pair
from .signoff_attest_resolve import resolve_flag_problem as _resolve_flag_problem
from .signoff_attest_stream import build_stream_attestation, check_stream_attestation
from .signoff_attest_text import documented_suffix
from .signoff_input_set import uses_record_format
from .signoff_publish import lock_publication_directories, publish_together


def add_skip_local_only_argument(parser: Any) -> None:
    """Register ``--skip-local-only`` (and ``--require-build-match``, issue
    #5875) on the ``klt signoff`` parser."""
    add_require_build_match_argument(parser)
    parser.add_argument(
        "--skip-local-only",
        action="store_true",
        help=(
            "with --attest and --output (issue #5209): do not run local_only "
            "commands; carry their committed outcome from the existing --output "
            "envelope and recompute every other check. For refreshing hashes on "
            "a host lacking the toolchain when the change cannot affect that "
            "command. Skipped checks are listed as skipped_checks / [SKIP]. "
            "Refused with --check or without --output."
        ),
    )


def add_records_argument(parser: Any) -> None:
    """Register ``--records`` on the ``klt signoff`` parser (issue #5945)."""
    parser.add_argument(
        "--records",
        metavar="FILE",
        help=(
            "with --attest 1/8/9/10 and --output (issue #5945): the mergeable "
            "record format. Write one line per covered file (path, role, "
            "sha256) to FILE, sorted by path, and commit only a judgment "
            "envelope -- no counts and no per-file hashes -- that pins the "
            "inventory and names FILE. Content edits to distinct existing members "
            "merge when judgments stay fixed. A covered file whose "
            "line is not renewed fails --check and grades stale_evidence. "
            "--check reads the format off the committed envelope."
        ),
    )


def _same_file(left: str, right: str) -> bool:
    return os.path.realpath(os.path.abspath(left)) == os.path.realpath(
        os.path.abspath(right)
    )


def _records_problem(args: Any) -> str | None:
    """The one-line reason a ``--records`` invocation cannot run, else
    ``None``: the records file is written beside a judgment envelope, so it
    needs ``--output``, excludes the write-less and the stream modes, and
    cannot be the envelope itself."""
    records = getattr(args, "records", None)
    if records is None:
        return None
    if not records:
        return "--records needs a file name (got an empty string)"
    if args.check is not None:
        return (
            "--records applies when writing; --check verifies the records "
            "file the committed envelope names"
        )
    if args.attest == STREAM_ATTESTABLE_ITEM:
        return "--records applies to --attest 1, 8, 9 and 10 (not item 2)"
    output = getattr(args, "output", None)
    if not output:
        return (
            "--records requires --output <envelope>: the judgment envelope "
            "is what names the records file"
        )
    if getattr(args, "update_tool_pin", False):
        return "--records cannot be combined with --update-tool-pin"
    if _same_file(records, output):
        return f"--records must name a different file than --output ('{records}')"
    return None


def flag_problem(args: Any) -> str | None:
    """The refusal message for an invalid ``--attest`` flag combination
    (``--attest`` presence is checked by the caller), else ``None``."""
    problem = (
        _skip_local_only_problem(args)
        or _build_match_problem(args)
        or _records_problem(args)
        or _resolve_flag_problem(args)
        or retry.flag_problem(args)
    )
    if problem is None and args.check is not None and args.output:
        return (
            "--check and --output are mutually exclusive with --attest: "
            "--check verifies a committed envelope and never writes"
        )
    return problem


def _skip_local_only_problem(args: Any) -> str | None:
    if not getattr(args, "skip_local_only", False):
        return None
    if getattr(args, "check", None) is not None:
        return (
            "--skip-local-only refreshes the envelope named by --output; "
            "--check already carries local_only outcomes and cannot be combined"
        )
    if not getattr(args, "output", None):
        return (
            "--skip-local-only requires --output <envelope> (the committed "
            "envelope whose local_only outcomes are carried)"
        )
    return None


def attest_carrying(
    output: str,
    build: Callable[..., dict[str, Any]],
    *,
    classic_item: int | None = None,
) -> dict[str, Any]:
    """Run ``build(committed_checks=...)`` with ``output``'s committed checks,
    then strip the transient ``skipped`` marker from the checks (so the written
    envelope carries no drift against a later ``--check``) and list the skipped
    checks under ``skipped_checks`` (the ``--check`` shape)."""
    committed = _load_committed_attestation(output)
    if classic_item is not None and uses_record_format(committed):
        raise AttestationError(
            _classic_over_records_message(output, classic_item, carry=True)
        )
    checks = (committed.get("attestation") or {}).get("checks")
    if not isinstance(checks, list):
        raise AttestationError(f"committed envelope '{output}' has no checks list")
    result = build(committed_checks=checks)
    skipped = []
    for check in result["attestation"]["checks"]:
        if check.pop("skipped", False):
            skipped.append({k: check[k] for k in SKIPPED_CHECK_KEYS if k in check})
    result["skipped_checks"] = skipped
    return result


def skip_lines(result: Mapping[str, Any], label: Callable[[Any], str]) -> list[str]:
    """``[SKIP]`` text lines for a result's ``skipped_checks``."""
    lines = []
    for check in result.get("skipped_checks", []):
        outcome = "pass" if check["passed"] else "fail"
        lines.append(
            f"[SKIP] {check['role']} {label(check)}: {' '.join(check['argv'])} "
            f"(local_only, not run; committed outcome: {outcome})"
            f"{documented_suffix(check)}"
        )
    return lines


def _classic_over_records_message(output: str, item: int, *, carry: bool) -> str:
    """Name a remedy this item and refresh mode can actually use."""
    if item == STREAM_ATTESTABLE_ITEM:
        remedy = (
            "name the committed stream envelope to refresh as --output"
            if carry
            else "name a new --output, or remove the old envelope to write over it"
        )
        return (
            f"--output '{output}' is in record format, and --attest 2 writes "
            f"a classic envelope that would orphan its records file -- {remedy}. "
            "Nothing was written"
        )
    if carry:
        return (
            f"--output '{output}' is in record format; refreshing it "
            "without --records would orphan its records file -- pass "
            "--records <file>. Nothing was written"
        )
    return (
        f"--output '{output}' is in record format; re-attesting it without "
        "--records would write a classic envelope over it and orphan its "
        "records file -- pass --records <file> to renew the pair, or remove "
        "the old envelope to write a classic one. Nothing was written"
    )


def compute_attestation(
    args: Any,
    inventory: str | None,
    stream: list[str] | None,
    committed: str | None,
) -> dict[str, Any]:
    """Build (or, with ``committed``, re-check) the attestation for ``klt
    signoff --attest``; with ``--skip-local-only`` carry ``local_only``
    outcomes from ``--output``. A write whose ``--output`` is in record format
    is refused without ``--records``, before any command runs. The flag
    combination was validated by the CLI."""
    records = getattr(args, "records", None)
    if getattr(args, "skip_local_only", False):
        return attest_carrying(
            args.output,
            lambda **kw: _compute(args, inventory, stream, None, **kw),
            classic_item=args.attest if records is None else None,
        )
    output = getattr(args, "output", None)
    if (
        committed is None
        and output
        and records is None
        and signoff_records_guard.file_uses_record_format(output)
    ):
        raise AttestationError(
            _classic_over_records_message(output, args.attest, carry=False)
        )
    return _compute(args, inventory, stream, committed)


def _compute(
    args: Any,
    inventory: str | None,
    stream: list[str] | None,
    committed: str | None,
    committed_checks: list[Any] | None = None,
) -> dict[str, Any]:
    if args.attest == STREAM_ATTESTABLE_ITEM:
        assert stream is not None
        options: dict[str, Any] = {
            "generator": getattr(args, "generator", None),
            "regenerated_hash": getattr(args, "regenerated_hash", None),
            # Pass an absent --hash-kind through as None, never collapsed to
            # "bytes": check_stream_attestation() adopts the committed
            # regeneration claim only when no flag was given, so absence has
            # to stay visible past this boundary (issue #5572).
            "hash_kind": getattr(args, "hash_kind", None),
            "inventory_path": inventory,
        }
        if committed is not None:
            return check_stream_attestation(stream, committed, **options)
        return build_stream_attestation(
            stream, committed_checks=committed_checks, **options
        )
    assert inventory is not None
    if committed is not None:
        return check_attestation(args.attest, inventory, committed)
    return build_attestation(
        args.attest, inventory, committed_checks, records=getattr(args, "records", None)
    )


def destination_glob_problem(
    result: Mapping[str, Any], records_file: str, output: str
) -> str | None:
    """Why publishing a live record-format ``result`` would add one of its two
    files to a glob of the inventory it attests (issue #5945), else ``None``:
    once tracked, that file would be an input of its own attestation. Judged
    on the pattern, not the index, so a file git does not track yet counts.
    """
    real = os.path.realpath(os.path.abspath(records_file))
    root = real[: -len(result["records"]["path"])]
    try:
        inventory, _ = _read_inventory(root + result["source"])
    except AttestationError as exc:
        return str(exc)
    globs = _inventory_globs(inventory, _PATH_LISTS.get(result["t1_item"], ()))
    for flag, destination in (("--records", records_file), ("--output", output)):
        parent, name = os.path.split(os.path.abspath(destination))
        # The name git would track, and the file a symlink there leads to.
        tracked_name = os.path.join(os.path.realpath(parent), name)
        for spelling in (tracked_name, os.path.realpath(destination)):
            relative = os.path.relpath(spelling, root).replace(os.sep, "/")
            for _role, pattern in globs or ():
                if fnmatch.fnmatchcase(relative, pattern):
                    return (
                        f"{flag} '{destination}' matches the inventory glob "
                        f"'{pattern}' -- once tracked it would be an input of "
                        "its own attestation; name a file outside the glob"
                    )
    return None


def write_result(
    result: dict[str, Any],
    output: str,
    records_file: str | None,
    *,
    carry: bool = False,
    resolution: Resolution | None = None,
) -> str | None:
    """Write a passing ``--attest`` result: the envelope to ``output`` (only
    if its bytes changed) and, in record format, the per-file lines to
    ``records_file``. The record-format pair is published together -- records
    first, so a crash never leaves an envelope naming records that were not
    written; a failed write leaves both as they were -- and refused when
    either destination is an attested input. Returns the error message, else
    ``None``."""
    envelope = {k: v for k, v in result.items() if k != "skipped_checks"}
    try:
        if records_file is None:
            # A records publisher may have finished while inventory commands ran.
            with ExitStack() as locks:
                lock_publication_directories(locks, [output])
                if signoff_records_guard.file_uses_record_format(output):
                    return _classic_over_records_message(
                        output, envelope["t1_item"], carry=carry
                    )
                write_attestation(envelope, output)
            return None
        problem = signoff_records_guard.overlap_problem(
            envelope, records_file, output
        ) or destination_glob_problem(envelope, records_file, output)
        if problem is not None:
            return problem
        owner = envelope["source"]
        lines = signoff_records.render_records(envelope["records"]["lines"], owner)
        view = signoff_records.committed_view(envelope)
        if resolution is not None and resolution.sides is None:
            if current_pair(result, records_file, lines, output):
                resolution.verify()
                return None

        def ownership_problem() -> str | None:
            conflicted = resolution is not None and resolution.records_conflicted(
                records_file
            )
            return signoff_records_guard.ownership_problem(
                records_file, owner, conflicted=conflicted
            )

        return publish_together(
            [
                (records_file, lines.encode("utf-8")),
                (output, render_envelope(view).encode("utf-8")),
            ],
            ownership_problem,
            guard=partial(resolution.publication_guard, output, view)
            if resolution is not None
            else None,
        )
    except AttestationError as exc:
        return str(exc)
    except OSError as exc:
        named = f"'{exc.filename or output}'"
        where = named if records_file is not None else f"--output '{output}'"
        return f"could not write {where}: {exc}"
