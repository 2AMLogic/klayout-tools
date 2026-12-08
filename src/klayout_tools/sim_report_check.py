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

**Includes left to the executing host (issue #9462).** Such an entry has no
recorded hash and nothing here to re-hash, and its run records no
``netlist_identity`` (the writer refuses a partial one). A ``pdk_root`` one
is accepted when the report records which PDK revision ran -- the worker's
own stamp, else ``provenance.pdk`` -- and the payload says so: the
``skipped[]`` row carries ``accepted_by: "pdk_stamp"`` and the top-level
``pdk_stamp`` names the field taken. It is never hashed, so the verdict is
``intact`` only over the entries that were. An ``env_var`` include of a
literal ``$PDK_ROOT/...`` that stays inside the root (issue #9468) is
accepted the same way, but only on a stamp the *worker* observed: the
executing host expands that variable, so ``provenance.pdk`` describes the
wrong tree. Any other ``env_var`` one, or a ``pdk_root`` one with no stamp,
stays unjudged and the diagnosis ``indeterminate``. The missing identity is
reported as a ``not_recorded`` row -- a non-match that is a disclosed gap,
not drift -- while an identity recomputed against nothing recorded still
does not match.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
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
from .sim_staging import (
    _PDK_ROOT_LITERAL_PREFIXES,
    IncludeStagingError,
    _normalized_netlist_text,
    _read_text,
)

#: ``checks[]`` ``status`` of a field nothing was recorded for and nothing
#: could be recomputed for (issue #9462): still a non-match, but a gap the
#: diagnosis discloses rather than a drift row.
NOT_RECORDED = "not_recorded"

#: ``skipped[]`` ``accepted_by`` of an unhashed entry the report's own PDK
#: stamp vouches for (issue #9462).
PDK_STAMP = "pdk_stamp"

#: A stamp field taken from a worker's own capture starts here (issue #9468).
_WORKER_STAMP_PREFIX = "environment.remote."

#: The revision stamps a PDK block can carry, in the order they are taken.
_STAMP_KEYS = ("stamp_sha256", "version", "commit", "install.sha256", "install.version")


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


def _stamp(where: str, pdk: Any) -> dict[str, str] | None:
    """``{"field", "value"}`` for the first revision stamp the PDK block
    carries, else ``None``. A variant name alone names a PDK, not a revision."""
    if not isinstance(pdk, Mapping):
        return None
    for key in _STAMP_KEYS:
        node: Any = pdk
        for part in key.split("."):
            node = node.get(part) if isinstance(node, Mapping) else None
        if isinstance(node, str) and node.strip():
            return {"field": f"{where}.{key}", "value": node}
    return None


def _worker_blocks(remote: dict[str, Any]) -> list[tuple[str, Any]]:
    """``(field, block)`` per worker capture: every ``fleet[]`` member under
    sharding, else the single ``worker_environment``."""
    fleet = remote.get("fleet")
    if not isinstance(fleet, list) or not fleet:
        return [
            ("environment.remote.worker_environment", remote.get("worker_environment"))
        ]
    return [
        (
            f"environment.remote.fleet[{index}].worker_environment",
            member.get("worker_environment") if isinstance(member, dict) else None,
        )
        for index, member in enumerate(fleet)
    ]


def _worker_stamps(report: dict[str, Any]) -> list[dict[str, str] | None]:
    """Per worker capture, the PDK stamp it observed: ``None`` for a capture
    that is not ``ok`` or carries no stamp."""
    remote = get_path(report, ("environment", "remote"))
    remote = remote if isinstance(remote, dict) else {}
    return [
        _stamp(f"{where}.pdk", worker.get("pdk"))
        if isinstance(worker, dict) and worker.get("capture") == "ok"
        else None
        for where, worker in _worker_blocks(remote)
    ]


def _stamp_disagreement(report: dict[str, Any]) -> list[dict[str, str]]:
    """The workers' stamps when they do not all carry one value (issue #9474),
    else ``[]``. A worker with no stamp takes no part: the others still
    disagree among themselves."""
    stamps = [stamp for stamp in _worker_stamps(report) if stamp]
    return stamps if len({stamp["value"] for stamp in stamps}) > 1 else []


def _pdk_stamp(report: dict[str, Any]) -> dict[str, str] | None:
    """The PDK revision the report records (issue #9462): the workers' own
    stamps when every capture is ``ok`` -- the host-resolved include came
    from the executing host's tree -- else the submitter's ``provenance.pdk``.
    ``None`` when neither carries one.

    A fleet is one revision only when every member's stamp is equal (issue
    #9474): shards that ran against different PDK trees leave no revision to
    accept an include on, so this returns ``None`` there rather than one
    member's stamp, and never falls back to ``provenance.pdk`` -- the
    submitter's record would mask the disagreement."""
    if _stamp_disagreement(report):
        return None
    stamps = _worker_stamps(report)
    if stamps and all(stamps):
        return stamps[0]
    return _stamp("provenance.pdk", get_path(report, ("provenance", "pdk")))


def _under_pdk_root_literal(target: Any) -> bool:
    """``target`` is a literal ``$PDK_ROOT/<rel>`` whose ``<rel>`` stays
    strictly inside the root, so a worker's PDK stamp describes the tree it
    was read from (issue #9468).

    A prefix match alone is not containment: ``<rel>`` is normalized under a
    stand-in root, so a ``..`` that walks out (``$PDK_ROOT/../x``,
    ``$PDK_ROOT//../x``) or an empty ``<rel>`` is rejected, as is a second
    ``$`` -- the executing host expands it to anything, ``..`` included."""
    if not (isinstance(target, str) and target.startswith(_PDK_ROOT_LITERAL_PREFIXES)):
        return False
    rel = target.partition("/")[2]  # both literal prefixes end at the first "/"
    return "$" not in rel and posixpath.normpath("/root/" + rel).startswith("/root/")


def _unhashed_row(
    entry: Any,
    field: str,
    stamp: dict[str, str] | None,
    disagreement: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """The ``skipped[]`` row for a closure entry with no recorded hash.

    A ``pdk_root`` include -- under the ``models.pdk_root`` the request
    forwarded -- is accepted on the report's PDK stamp when it recorded one
    (issue #9462), and says so: nothing was hashed. So is an ``env_var``
    include of a literal ``$PDK_ROOT/<rel>`` that stays inside the root
    (issue #9468, :func:`_under_pdk_root_literal`), but only on a
    *worker-observed* stamp: the executing host expands that variable, so
    ``provenance.pdk`` describes the wrong tree. Every other unhashed entry
    is left unjudged and keeps the diagnosis ``indeterminate``. When the
    fleet's workers recorded different stamps (``disagreement``, issue
    #9474) the reason of an otherwise acceptable row names that."""
    named = entry if isinstance(entry, dict) else {}
    kind = named.get("unhashed_reason")
    reason = (
        f"include {named.get('target')!r} is resolved by the executing host "
        f"({kind}); its content was never recorded"
    )
    if kind not in ("env_var", "pdk_root") or (
        kind == "env_var" and not _under_pdk_root_literal(named.get("target"))
    ):
        return {"field": field, "reason": reason}
    if stamp is None and disagreement:
        seen = "; ".join(f"{s['field']}={s['value']}" for s in disagreement)
        return {
            "field": field,
            "reason": reason
            + "; the fleet's workers disagree on the PDK revision stamp "
            f"({seen}), so none is accepted",
        }
    if kind == "env_var" and (
        stamp is None or not stamp["field"].startswith(_WORKER_STAMP_PREFIX)
    ):
        return {
            "field": field,
            "reason": reason
            + "; the executing host expands $PDK_ROOT, and the report records "
            "no worker-observed PDK stamp to accept it on",
        }
    if stamp is None:
        return {
            "field": field,
            "reason": reason
            + "; the report records no PDK revision stamp to accept it on",
        }
    return {
        "field": field,
        "reason": (
            f"{reason}; accepted on the report's PDK stamp {stamp['field']}, "
            "not on a content hash"
        ),
        "accepted_by": PDK_STAMP,
    }


def _diagnose(raw_ok: bool, identity: dict[str, Any], complete: bool) -> str:
    if not complete:
        return "indeterminate"
    if identity["expected"] is None:
        # Nothing was compared. Only an identity nothing recorded, over
        # re-hashed entries that all match, reads as intact (#9462); raw
        # drift cannot be sorted into cosmetic or electrical without one.
        intact_on_stamp = raw_ok and identity.get("status") == NOT_RECORDED
        return "intact" if intact_on_stamp else "indeterminate"
    identity_ok = identity["match"]
    if raw_ok and identity_ok:
        return "intact"
    if identity_ok:
        return "cosmetic"
    return "electrical" if not raw_ok else "normalization_changed"


def _identity_check(
    env: dict[str, Any], resolved: list[str], recompute: bool
) -> tuple[dict[str, Any], bool]:
    """Check the normalized identity and report whether it could be read.

    ``recompute`` is false once any closure entry went unhashed, so no partial
    identity is derived. The row is ``not_recorded`` when neither side holds
    one -- a run that left an include to the executing host records none
    (issue #9462) -- while an identity recomputed against nothing recorded
    is an ordinary non-match."""
    recorded = env.get("netlist_identity")
    identity_error = env.get("netlist_identity_error")
    readable = True
    try:
        actual_identity = _recomputed_identity(resolved) if recompute else None
    except IncludeStagingError as exc:
        actual_identity = None
        readable = False
        identity_error = f"{identity_error}. {exc}" if identity_error else str(exc)
    identity_check = hash_check(
        "environment.netlist_identity", recorded, actual_identity
    )
    if recorded is None and actual_identity is None:
        identity_check["status"] = NOT_RECORDED
    if identity_error:
        identity_check["error"] = identity_error
    return identity_check, readable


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
    skipped: list[dict[str, Any]] = []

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

    stamp = _pdk_stamp(report)
    disagreement = _stamp_disagreement(report)
    resolved: list[str] = []
    raw_ok = True
    readable = True  # every re-hashed closure file was found
    unjudged = False  # an entry neither a recorded hash nor a PDK stamp covers
    for index, entry in enumerate(closure):
        field = f"environment.netlist_closure[{index}].sha256"
        if not isinstance(entry, dict) or entry.get("sha256") is None:
            row = _unhashed_row(entry, field, stamp, disagreement)
            skipped.append(row)
            unjudged = unjudged or row.get("accepted_by") != PDK_STAMP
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
            unjudged = True
            continue
        try:
            actual = _closure_file_digest(path)
        except OSError as exc:
            check = hash_check(field, entry["sha256"], None)
            check["error"] = f"could not read closure file {path}: {exc}"
            checks.append(check)
            raw_ok = readable = False
            continue
        check = hash_check(field, entry["sha256"], actual)
        if actual is None:
            check["error"] = f"closure file not found: {path}"
            readable = False
        raw_ok = raw_ok and check["match"]
        checks.append(check)
        resolved.append(path)

    unrehashed = bool(skipped)
    identity_check, identity_readable = _identity_check(
        env, resolved, readable and not unrehashed
    )
    checks.append(identity_check)
    # A verdict needs every entry judged -- re-hashed, or accepted on the
    # report's PDK stamp -- and, where an entry went unrehashed, no identity
    # to have been recorded that this tree cannot recompute.
    complete = (
        readable
        and identity_readable
        and bool(resolved)
        and not unjudged
        and (not unrehashed or identity_check["expected"] is None)
    )

    result = build_check_result(report_path=report_path, checks=checks, skipped=skipped)
    # A stamp-accepted entry and a not-recorded identity are gaps the payload
    # discloses, not drift (#9462); every other non-match still is.
    drifted = not complete or any(
        not check["match"] and check.get("status") != NOT_RECORDED for check in checks
    )
    result["status"] = "drifted" if drifted else "match"
    diagnosis = _diagnose(raw_ok, identity_check, complete)
    accepted = sum(row.get("accepted_by") == PDK_STAMP for row in skipped)
    if stamp is not None and accepted:
        result["pdk_stamp"] = stamp
        if diagnosis == "intact":
            includes = "include" if accepted == 1 else "includes"
            result["note"] = (
                f"every re-hashed closure entry matches; {accepted} {includes} the "
                "executing host resolved accepted on the report's PDK stamp "
                f"{stamp['field']} ({stamp['value']}), not on a content hash; the run "
                "recorded no netlist identity"
            )
    if diagnosis == "normalization_changed":
        result["note"] = (
            "every recorded file hash matches but the recomputed identity differs: "
            "the normalization changed since this report was written, not the netlist"
        )
    result["diagnosis"] = diagnosis
    return result
