"""Parse, bind and verify the members of a generic signoff input set."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ._digest import content_hash_bytes, sha256_file
from .env_provenance import find_repo_root
from .signoff_artifact import (
    _REASONS,
    resolve_input_artifact_value,
    unverifiable_input_reason,
)
from .signoff_base import AttestationError, input_set_digest
from .signoff_git_source import GitPath, git_scoped
from .signoff_unmet_reasons import (
    _REASON_STALE_EVIDENCE,
    _REASON_UNVERIFIABLE_PROVENANCE,
)


def member_identity(path: Any) -> tuple[str, ...] | None:
    if git_scoped(path):
        if set(path) != {"repo", "commit", "path", "scope"}:
            return None
        try:
            git = GitPath.parse(path, "Git member")
        except AttestationError:
            return None
        return ("git", git.repo, git.commit, git.path)
    if isinstance(path, Mapping) and path.get("scope") == "repo":
        path = path.get("path")
    return ("path", path) if isinstance(path, str) and path else None


def member_set_digest(members: Sequence[tuple[Any, str]]) -> str:
    """Historical sha256sum lines for local sets, typed JSON records for mixed sets."""
    records = []
    for path, digest in members:
        identity = member_identity(path)
        if identity is None:
            raise ValueError("input set member has no identity")
        records.append((*identity, digest))
    if any(record[0] == "git" for record in records):
        data = json.dumps(sorted(records), ensure_ascii=True, separators=(",", ":"))
        return content_hash_bytes(b"klt-git-input-set-v1\0" + data.encode("ascii"))
    return input_set_digest((record[1], record[-1]) for record in records)


def generic_input_set(
    envelope: Mapping[str, Any],
) -> tuple[bool, list[tuple[Any, str]] | None]:
    """``(declared, members)`` for a generic envelope's opt-in
    ``provenance.input.paths`` (issue #3044): a non-empty list of ``{path,
    content_hash}`` members, ``path`` being as for ``input.path``.

    ``declared`` is whether the key is present at all; ``members`` is the
    ``(path value, recorded hash)`` pairs, or ``None`` when it is present
    but malformed (not a list, empty, a member of the wrong shape, a
    non-string or empty ``content_hash``, or two members naming the same
    path). A malformed set never falls back to ``input.path``."""
    provenance = envelope.get("provenance")
    input_block = provenance.get("input") if isinstance(provenance, Mapping) else None
    if not isinstance(input_block, Mapping) or "paths" not in input_block:
        return False, None
    raw = input_block["paths"]
    if not isinstance(raw, list) or not raw:
        return True, None
    members: list[tuple[Any, str]] = []
    names: set[tuple[str, ...]] = set()
    for entry in raw:
        if not isinstance(entry, Mapping):
            return True, None
        path = entry.get("path")
        if git_scoped(path) and envelope.get("t1_item") != 1:
            return True, None
        name = member_identity(path)
        recorded = entry.get("content_hash")
        if name is None or not isinstance(recorded, str) or not recorded:
            return True, None
        if name in names:
            return True, None
        names.add(name)
        members.append((entry["path"], recorded))
    return True, members


def _local_status(
    path: Any,
    recorded: str,
    spec: Mapping[str, Any],
    evidence_dir: str | None,
    repo_root: str | Path | None,
) -> str:
    status = "unverifiable"
    for candidate in resolve_input_artifact_value(path, spec, evidence_dir, repo_root):
        digest = sha256_file(candidate)
        if digest is not None:
            if f"sha256:{digest}" == recorded:
                return "verified"
            status = "stale"
    return status


def unverified_members(results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The rows of a member re-hash that did not verify, in the shape
    ``detail.artifact_binding.members`` lists them: a local member by its
    repo-relative path string, a Git member by its binding, and -- for a row
    that says why -- its ``reason`` (issues #10732 and #11247)."""
    return [
        {
            "path": member["path"]
            if git_scoped(member["path"])
            else member["path"]["path"],
            "content_hash": member["content_hash"],
            "status": member["status"],
            **({"reason": member["reason"]} if "reason" in member else {}),
        }
        for member in results
        if member["status"] != "verified"
    ]


def unverifiable_members_hint(members: Sequence[Mapping[str, Any]]) -> str | None:
    """The ``reason`` remedy (the #9471 texts) for the first ``unverifiable``
    member that carries one (issue #11247), or ``None`` when none does -- a
    set of Git members, whose rows say no cause. With mixed causes the hint
    names one remedy and each member keeps its own ``reason``, so no cause
    is hidden; the first is simply where an author starts."""
    for member in members:
        reason = member.get("reason")
        if member.get("status") == "unverifiable" and reason in _REASONS:
            return _REASONS[reason]
    return None


def members_refusal(
    results: Sequence[Mapping[str, Any]], detail: dict[str, Any] | None
) -> str | None:
    """What a member re-hash refuses on, filling ``detail``: ``None`` when
    every row verified; :data:`~.signoff_unmet_reasons._REASON_STALE_EVIDENCE`
    when any is stale; else
    :data:`~.signoff_unmet_reasons._REASON_UNVERIFIABLE_PROVENANCE`.
    ``detail`` names the unverified rows as ``artifact_binding.members`` and,
    on the unverifiable refusal only, carries
    :func:`unverifiable_members_hint` unless a ``hint`` is already there --
    a glob refusal writes its own (issue #10732)."""
    bad = unverified_members(results)
    if not bad:
        return None
    if detail is not None:
        detail["artifact_binding"] = {"members": bad}
    if any(member["status"] == "stale" for member in bad):
        return _REASON_STALE_EVIDENCE
    if detail is not None and "hint" not in detail:
        hint = unverifiable_members_hint(bad)
        if hint is not None:
            detail["hint"] = hint
    return _REASON_UNVERIFIABLE_PROVENANCE


def verify_generic_input_set(
    members: list[tuple[Any, str]],
    spec: Mapping[str, Any],
    evidence_file: str | None,
    repo_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Re-hash local candidates and pinned Git blobs for the member report.

    A local member that could not be re-hashed carries the
    :func:`~.signoff_artifact.unverifiable_input_reason` cause (issue #11247)
    -- the #9471 vocabulary a single-path binding's one member already has --
    asked only of the ``unverifiable`` rows, so the happy path pays nothing.
    ``verified`` and ``stale`` rows keep their shape, and a Git member's row
    is left as it was: its blob is read from an object database, not a
    working tree, so none of that vocabulary describes it."""
    evidence_dir = (
        os.path.dirname(os.path.abspath(evidence_file)) if evidence_file else None
    )
    results: list[dict[str, Any]] = []
    for path_value, recorded in members:
        row: dict[str, Any] = {"path": path_value, "content_hash": recorded}
        if git_scoped(path_value):
            root = repo_root or find_repo_root(
                evidence_dir or spec.get("cwd") or os.getcwd()
            )
            location = GitPath.parse(path_value, "Git member")
            digest = location.sha256(root)
            row["status"] = (
                "unverifiable"
                if digest is None
                else ("verified" if recorded == f"sha256:{digest}" else "stale")
            )
        else:
            row["status"] = _local_status(
                path_value, recorded, spec, evidence_dir, repo_root
            )
            if row["status"] == "unverifiable":
                row["reason"] = unverifiable_input_reason(
                    path_value, recorded, spec, evidence_dir, repo_root
                )
        results.append(row)
    return results
