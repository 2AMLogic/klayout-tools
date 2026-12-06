"""Re-check a finished ``klt sim`` report's netlist evidence (issue #5821).

``environment.netlist_closure`` / ``environment.netlist_identity`` were
write-only: nothing could tell, after the fact, that a pinned netlist had been
edited. :func:`check_sim_report` is the reader half behind ``klt sim --check``
-- no engine run, no network, no PDK, only text hashing over the files the
report already names -- built on the shared ``--check`` core in
:mod:`klayout_tools._report_verify` (as ``klt drc``/``lvs``/``extract`` do).

Two independent signals are compared, because replaying the recorded paths
alone can return a false ``match`` (``_normalized_netlist_text`` replaces an
``.include`` *target* with the bare directive, so a repointed include leaves
the top file's normalized text unchanged):

1. each entry's recorded raw ``sha256`` vs. the file on disk now;
2. the recorded ``netlist_identity`` vs. one recomputed with the writer's own
   :func:`~klayout_tools.sim_staging._normalized_netlist_text` (imported, not
   re-implemented).

``diagnosis`` in the payload reads them together: ``intact``, ``cosmetic``
(bytes moved, identity did not), ``electrical`` (both moved),
``normalization_changed`` (bytes identical, identity moved -- the tool's
normalization changed, not the netlist; see #5438) or ``indeterminate``.

A recorded path may be a build location a clean checkout does not keep
(issue #8865). ``--netlist-at INDEX=PATH`` names the file to hash for one
closure entry instead -- a committed snapshot, elsewhere in the tree -- and
:func:`check_sim_report` uses it for both signals. Only the *location* comes
from the caller: the recorded ``sha256`` and ``netlist_identity`` stay the
sole things compared against, so a named file that differs is ``drifted``.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from typing import Any

from ._digest import sha256_file
from ._report_verify import (
    build_check_result,
    get_path,
    hash_check,
    load_committed_report,
    resolve_committed_path,
)
from .sim_errors import SimError
from .sim_staging import IncludeStagingError, _normalized_netlist_text, _read_text


class SimCheckUsageError(SimError):
    """A ``--check`` option names something the report cannot verify: a
    ``--netlist-at`` selector for an index the closure does not have, or for
    an entry with no recorded hash. An argument problem the CLI reports as a
    usage error (exit 2) -- never a drift verdict over the report."""


def entry_path(
    entry: dict[str, Any],
    *,
    report_path: str,
    root: str | None,
    override: str | None = None,
) -> str | None:
    """The on-disk path of one closure entry, or ``None`` when unresolvable.

    Public so ``klt signoff`` re-resolves a cited report's closure the same
    way ``--check`` does (issue #7860), not with a second implementation.

    ``override`` (issue #8865) is a caller-named file for this entry (``klt
    sim --check --netlist-at INDEX=PATH``). Like ``resolve_committed_path``'s
    own ``override`` it always wins over the recorded value and is returned
    verbatim, so a relative path anchors to the cwd."""
    if override:
        return override
    if root and entry.get("scope") == "repo":
        relative = entry.get("path")
        return (
            os.path.join(root, relative)
            if isinstance(relative, str) and relative
            else None
        )
    return resolve_committed_path(entry, report_path=report_path)


def _closure_file_digest(path: str) -> str | None:
    """Return the raw digest, preserving lookup errors for the report."""
    try:
        digest = sha256_file(path)
        if digest is None:
            # sha256_file's isfile probe suppresses stat errors. On a miss,
            # distinguish a missing path from a directory we cannot search.
            os.stat(path)
        return digest
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None


def _recomputed_identity(paths: list[str]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        text, _ = _read_text(path)
        digest.update(_normalized_netlist_text(text).encode("utf-8"))
        digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


def _diagnose(raw_ok: bool, identity_ok: bool, complete: bool) -> str:
    if not complete:
        return "indeterminate"
    if raw_ok and identity_ok:
        return "intact"
    if identity_ok:
        return "cosmetic"
    return "electrical" if not raw_ok else "normalization_changed"


def _identity_check(
    env: dict[str, Any], resolved: list[str], complete: bool
) -> tuple[dict[str, Any], bool]:
    """Check the normalized identity and report whether the comparison is complete."""
    recorded = env.get("netlist_identity")
    identity_error = env.get("netlist_identity_error")
    try:
        actual_identity = _recomputed_identity(resolved) if complete else None
    except IncludeStagingError as exc:
        actual_identity = None
        complete = False
        identity_error = f"{identity_error}. {exc}" if identity_error else str(exc)
    identity_check = hash_check(
        "environment.netlist_identity", recorded, actual_identity
    )
    if identity_error:
        identity_check["error"] = identity_error
    return identity_check, complete and recorded is not None


def _closure_overrides(
    netlist_at: Mapping[int, str] | None, closure: Any
) -> dict[int, str]:
    """``netlist_at`` checked against the report's own ``closure`` (issue
    #8865): every selector must name an entry that exists *and* recorded a
    hash, since the file is only where to re-hash -- with nothing recorded to
    compare against, a supplied file could never verify the entry."""
    if not netlist_at:
        return {}
    entries = closure if isinstance(closure, list) else []
    for index, path in netlist_at.items():
        if not isinstance(path, str) or not path.strip():
            raise SimCheckUsageError(
                f"--netlist-at {index} names no file -- use --netlist-at INDEX=PATH"
            )
        if not isinstance(index, int) or not 0 <= index < len(entries):
            recorded = (
                f"{len(entries)} {'entry' if len(entries) == 1 else 'entries'}"
                f" (index 0-{len(entries) - 1})"
                if entries
                else "no netlist_closure"
            )
            raise SimCheckUsageError(
                f"--netlist-at {index} names environment.netlist_closure[{index}], "
                f"but the report records {recorded}"
            )
        entry = entries[index]
        if not isinstance(entry, dict) or entry.get("sha256") is None:
            target = entry.get("target") if isinstance(entry, dict) else None
            raise SimCheckUsageError(
                f"--netlist-at {index} names environment.netlist_closure[{index}] "
                f"({target!r}), which has no recorded sha256 to compare a file "
                "against; supplying one cannot verify it"
            )
    return dict(netlist_at)


def check_sim_report(
    report_path: str,
    *,
    root: str | None = None,
    netlist_at: Mapping[int, str] | None = None,
) -> dict[str, Any]:
    """``klt sim --check``: verify a committed report's netlist closure and
    identity against the working tree. Raises :class:`SimError` for a
    missing/unparseable report, :class:`SimCheckUsageError` for a
    ``netlist_at`` selector the report cannot verify.

    ``netlist_at`` (issue #8865) maps a closure index -- the zero-based one
    ``checks[].field`` prints -- to the file to hash in that entry's place,
    for both its raw ``sha256`` row and the identity recomputation. It is
    keyed by index, so closure order always comes from the report; entries
    it does not name resolve exactly as before, ``root`` included."""
    report = load_committed_report(report_path, SimError)
    env = get_path(report, ("environment",))
    env = env if isinstance(env, dict) else {}
    closure = env.get("netlist_closure")
    overrides = _closure_overrides(netlist_at, closure)
    checks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    if not isinstance(closure, list) or not closure:
        check = hash_check("environment.netlist_closure", None, None)
        check["error"] = env.get("netlist_closure_error") or (
            "report records no netlist_closure (predates #2799); cannot verify"
        )
        checks.append(check)
        return {
            **build_check_result(
                report_path=report_path, checks=checks, skipped=skipped
            ),
            "diagnosis": "indeterminate",
        }

    resolved: list[str] = []
    raw_ok = True
    complete = True
    for index, entry in enumerate(closure):
        field = f"environment.netlist_closure[{index}].sha256"
        if not isinstance(entry, dict) or entry.get("sha256") is None:
            target = entry.get("target") if isinstance(entry, dict) else None
            reason = entry.get("unhashed_reason") if isinstance(entry, dict) else None
            skipped.append(
                {
                    "field": field,
                    "reason": f"include {target!r} is resolved by the executing host "
                    f"({reason}); its content was never recorded",
                }
            )
            complete = False
            continue
        path = entry_path(
            entry,
            report_path=report_path,
            root=root,
            override=overrides.get(index),
        )
        if path is None:
            skipped.append(
                {
                    "field": field,
                    "reason": f"scope {entry.get('scope')!r} has no resolvable "
                    "path here; pass --root or check where the file lives",
                }
            )
            complete = False
            continue
        try:
            actual = _closure_file_digest(path)
        except OSError as exc:
            check = hash_check(field, entry["sha256"], None)
            check["error"] = f"could not read closure file {path}: {exc}"
            checks.append(check)
            raw_ok = complete = False
            continue
        check = hash_check(field, entry["sha256"], actual)
        if actual is None:
            check["error"] = f"closure file not found: {path}"
            complete = False
        raw_ok = raw_ok and check["match"]
        checks.append(check)
        resolved.append(path)

    identity_check, identity_complete = _identity_check(env, resolved, complete)
    checks.append(identity_check)

    result = build_check_result(report_path=report_path, checks=checks, skipped=skipped)
    if skipped:
        result["status"] = "drifted"
    diagnosis = _diagnose(raw_ok, identity_check["match"], identity_complete)
    if diagnosis == "normalization_changed":
        result["note"] = (
            "every recorded file hash matches but the recomputed identity differs: "
            "the normalization changed since this report was written, not the netlist"
        )
    result["diagnosis"] = diagnosis
    return result
