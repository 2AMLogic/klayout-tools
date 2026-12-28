"""Parse, bind and verify the members of a generic signoff input set.

Two committed shapes bind a ``klt signoff --attest`` envelope's covered
files, and both are verified by :func:`verify_generic_input_set`: the
classic ``provenance.input.paths`` set (issue #3044) and, in record format,
the records file ``provenance.input.records`` names (issue #5945,
:func:`fold_records`)."""

from __future__ import annotations

import fnmatch
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ._digest import content_hash_bytes, sha256_file
from ._jsonnum import is_int
from .env_provenance import find_repo_root
from .signoff_artifact import (
    evidence_dir_of,
    evidence_file_of,
    resolve_input_artifact_value,
    unverifiable_input_reason,
)
from .signoff_attest_canonical_yaml import rehash_members
from .signoff_base import AttestationError, input_set_digest
from .signoff_git_source import GitPath, git_scoped
from .signoff_records import declared_records, parse_records, records_owner
from .signoff_records_index import grader_reason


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


def fold_input_set(
    resolution: dict[str, Any], repo_root: str | Path | None
) -> tuple[list[dict[str, Any]] | None, bool | None]:
    """Verify a generic envelope's ``provenance.input.paths`` (issue #3044)
    and fold it into ``input_verified``, replacing whatever the single-path
    check said -- a set envelope's ``input.content_hash`` is the combined
    digest, not any one file's.

    Returns ``(members, input_verified)``. A malformed set yields
    ``(None, None)``. ``False`` when any member is stale or the recorded
    combined digest is not the one its own members produce (member hashes
    rewritten without the digest); ``True`` only when every member re-hashes
    and the digest is consistent; else ``None``. An envelope that declares no
    set is bound through its records file instead (issue #5945,
    :func:`fold_records`); one that declares neither keeps both values. An
    incomplete or unsupported record format is unverifiable
    (:func:`~.signoff_records.declared_records`)."""
    try:
        records = declared_records(resolution["envelope"])
    except ValueError:
        named = resolution["envelope"].get("source")
        refused = _unverifiable(named, None, "record_format_unsupported")
        return [refused], _unverified(resolution["input_verified"])
    if records is not None:
        return fold_records(resolution, records, repo_root)
    declared, parsed = generic_input_set(resolution["envelope"])
    if not declared:
        return None, resolution["input_verified"]
    if parsed is None:
        return None, None
    members = verify_generic_input_set(
        parsed, resolution["spec"], evidence_file_of(resolution), repo_root
    )
    combined = member_set_digest(parsed)
    statuses = {member["status"] for member in members}
    if "stale" in statuses or resolution["content_hash"] != combined:
        return members, False
    return members, True if statuses == {"verified"} else None


# --------------------------------------------------------------------------- #
# The record format (issue #5945): per-file pins in a records file
# --------------------------------------------------------------------------- #


def uses_record_format(envelope: Mapping[str, Any]) -> bool:
    """Whether ``envelope`` opts into record format (issue #5945), a
    half-declared or unsupported one included -- :func:`fold_input_set` has
    already marked those unverifiable."""
    try:
        return declared_records(envelope) is not None
    except ValueError:
        return True


def file_uses_record_format(path: str | os.PathLike[str]) -> bool:
    """Whether ``path`` is an existing envelope that :func:`uses_record_format`
    holds to record format. ``False`` when nothing is there or it is no JSON
    object: a caller refusing to write a classic envelope over it never makes
    that an error, which is the write's own to report."""
    try:
        with open(path, "rb") as handle:
            envelope = json.loads(handle.read())
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(envelope, dict) and uses_record_format(envelope)


def declares_member_binding(input_block: Any) -> bool:
    """Whether a ``provenance.input`` block declares a per-member binding: a
    ``paths`` set (issue #3044) or a records file (issue #5945). Either is
    the binding an attested ``present`` member must be covered by."""
    return isinstance(input_block, Mapping) and bool(
        {"paths", "records"} & input_block.keys()
    )


def _records_candidates(
    records: str,
    spec: Mapping[str, Any],
    evidence_dir: str | None,
    repo_root: str | Path | None,
) -> list[str]:
    """Every filesystem path the repo-relative ``records`` names from this
    grading context."""
    return resolve_input_artifact_value(
        {"path": records, "scope": "repo"}, spec, evidence_dir, repo_root
    )


def _contained_in_checkout(candidate: str, records_rel: str) -> bool:
    """Whether ``candidate`` -- a checkout root joined with the canonical
    ``records_rel`` -- still lies inside that root once every symlink is
    resolved, so no verdict depends on records held outside the checkout."""
    root = os.path.realpath(candidate[: -len(records_rel)] or ".")
    return os.path.realpath(candidate).startswith(os.path.join(root, ""))


def _read_records(
    records: str,
    spec: Mapping[str, Any],
    evidence_dir: str | None,
    repo_root: str | Path | None,
) -> tuple[str | None, list[dict[str, Any]]] | None:
    """``(owner, member lines)`` of the records file ``records``, or ``None`` when it
    names nothing this context can read inside the checkout (symlinks
    resolved) or the file is malformed or empty --
    each is a records file that pins nothing, never a pass."""
    for candidate in _records_candidates(records, spec, evidence_dir, repo_root):
        if not _contained_in_checkout(candidate, records):
            continue
        try:
            with open(candidate, encoding="utf-8") as handle:
                text = handle.read()
            lines = parse_records(text)
        except (OSError, UnicodeDecodeError, ValueError):
            # ValueError: a name no filesystem call can represent (#7195).
            continue
        return (records_owner(text), lines) if lines else None
    return None


def _unverifiable(path: Any, recorded: str | None, reason: str) -> dict[str, Any]:
    return {
        "path": path,
        "content_hash": recorded,
        "status": "unverifiable",
        "reason": reason,
    }


def _record_members(
    lines: Sequence[Mapping[str, Any]], item: Any
) -> tuple[list[tuple[Any, str]], list[tuple[str, str, str | None]], list[Any]]:
    """Records lines as ``(raw-byte and Git members, yaml members, members
    refused here)``. A presence-only line pins nothing and is not graded --
    the classic grader re-hashes no presence-only check either."""
    raw: list[tuple[Any, str]] = []
    yaml_members: list[tuple[str, str, str | None]] = []
    refused: list[Any] = []
    for line in lines:
        if "sha256" not in line:
            continue
        path, recorded = line["path"], f"sha256:{line['sha256']}"
        if line.get("attest") == "yaml":
            yaml_members.append((path, recorded, line.get("select")))
        elif git_scoped(path) and (item != 1 or member_identity(path) is None):
            refused.append(_unverifiable(path, recorded, "git_member"))
        else:
            raw.append(
                (
                    dict(path) if git_scoped(path) else {"path": path, "scope": "repo"},
                    recorded,
                )
            )
    return raw, yaml_members, refused


def _folded(input_verified: bool | None, results: list[Any]) -> bool | None:
    """``input_verified`` with the records verdict folded in: a stale line is
    ``False``, an all-verified file keeps a verified inventory at ``True``,
    anything else stays unverified (``None``)."""
    if input_verified is False:
        return False
    if not results:
        return input_verified
    statuses = {member["status"] for member in results}
    if "stale" in statuses:
        return False
    return True if input_verified is True and statuses == {"verified"} else None


def _uncovered(envelope: Mapping[str, Any], lines: list[Any]) -> list[dict[str, Any]]:
    """The record format's coverage floor (issue #5945): one unverifiable
    member per :func:`member_identity` the envelope's ``attestation.covered``
    list and its records lines disagree on -- an attested member with no line,
    or a line for a member the attestation never covered. ``[]`` when they agree; an
    envelope whose coverage list is absent or malformed states none and is
    refused."""
    covered = envelope["attestation"].get("covered")
    stated: dict[Any, Any] = {}
    if isinstance(covered, list) and all(
        isinstance(path, str) or git_scoped(path) for path in covered
    ):
        stated = {member_identity(path): path for path in covered}
    if not stated or None in stated:
        source = envelope.get("source")
        return [_unverifiable(source, None, "records_coverage_unstated")]
    listed = {member_identity(line["path"]): line["path"] for line in lines}
    either = {**stated, **listed}
    return [
        _unverifiable(either[identity], None, "records_incomplete")
        for identity in sorted(stated.keys() ^ listed.keys(), key=repr)
    ]


def _item1_gaps(
    lines: list[dict[str, Any]], inventory: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The pinned item-1 inventory against the records lines, both ways: every
    declared member has a line, a declared Git digest is that line's, and no
    line names a member the inventory neither declares nor globs."""
    from .signoff_attest_input import declared_item1_members

    declared, patterns = declared_item1_members(inventory)
    required = {member_identity(path): (path, digest) for path, digest in declared}
    listed = {member_identity(line["path"]) for line in lines}
    gaps = [
        _unverifiable(path, None, "records_incomplete")
        for identity, (path, _digest) in required.items()
        if identity not in listed
    ]
    for line in lines:
        path = line["path"]
        declaration = required.get(member_identity(path))
        if declaration is None:
            if not isinstance(path, str) or not any(
                fnmatch.fnmatchcase(path, pattern) for pattern in patterns
            ):
                gaps.append(_unverifiable(path, None, "records_surplus"))
        elif declaration[1] is not None and line.get("sha256") != declaration[1]:
            gaps.append(_unverifiable(path, None, "record_pin_mismatch"))
    return gaps


def _inventory_gaps(
    lines: list[dict[str, Any]],
    resolution: Mapping[str, Any],
    repo_root: str | Path | None,
) -> list[dict[str, Any]]:
    """Validate records against the inventory bytes the manifest pins."""
    # These inventory helpers import this module for member identities and digests.
    from .signoff_attest_glob import pinned_inventory
    from .signoff_attest_presence import rule_mismatches

    envelope = resolution["envelope"]
    unreadable = [_unverifiable(envelope.get("source"), None, "inventory_unreadable")]
    inventory = pinned_inventory(resolution, repo_root, resolve_input_artifact_value)
    if inventory is None or inventory.get("t1_item") != envelope.get("t1_item"):
        return unreadable
    # Glob re-expansion reads the envelope's copy of this; it must be the pin's.
    stated = envelope["attestation"].get("inventory_schema_version")
    if not is_int(stated) or stated != inventory.get("schema_version"):
        source = envelope.get("source")
        return [_unverifiable(source, None, "inventory_schema_mismatch")]
    wrong_rules = rule_mismatches(lines, inventory)
    if wrong_rules is None:
        return unreadable
    try:
        member_gaps = _item1_gaps(lines, inventory) if inventory["t1_item"] == 1 else []
    except AttestationError:
        return unreadable
    return [
        *(_unverifiable(path, None, "record_rule_mismatch") for path in wrong_rules),
        *member_gaps,
    ]


def _unverified(input_verified: bool | None) -> bool | None:
    """``input_verified`` after a records file that could not be graded: an
    inventory already known stale stays ``False``, a verified one becomes
    unverifiable (``None``)."""
    return False if input_verified is False else None


def fold_records(
    resolution: dict[str, Any], records: str, repo_root: str | Path | None
) -> tuple[list[dict[str, Any]], bool | None]:
    """Grader side of record format (issue #5945): verify the records file a
    record-format envelope names and fold the per-line verdicts into
    ``input_verified``. ``records`` is the path
    :func:`~.signoff_records.declared_records` accepted.

    Every pinned line goes through the one member verification the classic
    envelope's own pins go through -- raw bytes and pinned Git blobs through
    :func:`verify_generic_input_set``, ``attest: "yaml"`` lines through the
    canonical-parse re-hash of :mod:`.signoff_attest_canonical_yaml` -- so
    ``verified`` / ``stale`` / ``unverifiable`` mean exactly what they mean
    for a ``paths`` set. A records file that is untracked (issue #11578),
    unreadable, malformed or empty is ``unverifiable``, never a pass, its
    reason saying which; a stale line is ``False``. The
    envelope states its own coverage: a records file that does not cover
    exactly ``attestation.covered`` is unverifiable, each disagreement named
    (:func:`_uncovered`). The records file's owner line must name the
    inventory the envelope binds, and that pinned inventory determines the
    schema version, each line's hashing rule and item 1's members and declared
    Git digests (:func:`_inventory_gaps`)."""
    envelope = resolution["envelope"]
    input_verified = resolution["input_verified"]
    spec = resolution["spec"]
    evidence_dir = evidence_dir_of(resolution)
    read = _read_records(records, spec, evidence_dir, repo_root)
    if read is None:
        reason = grader_reason(records, spec, evidence_dir, repo_root)
        return [_unverifiable(records, None, reason)], _unverified(input_verified)
    owner, lines = read
    bound = envelope["provenance"]["input"].get("path")
    if member_identity(bound) != ("path", owner):
        return [_unverifiable(records, None, "records_owner_mismatch")], _unverified(
            input_verified
        )
    gap = _uncovered(envelope, lines)
    if not gap and input_verified is True:
        gap = _inventory_gaps(lines, resolution, repo_root)
    if gap:
        return gap, _unverified(input_verified)
    if input_verified is True:
        # Re-expand only the pinned inventory, using roles from these same lines.
        resolution["record_lines"] = lines
    raw, yaml_members, refused = _record_members(lines, envelope.get("t1_item"))
    results: list[dict[str, Any]] = [
        *verify_generic_input_set(raw, spec, evidence_file_of(resolution), repo_root),
        *rehash_members(
            yaml_members, spec, evidence_dir, repo_root, resolve_input_artifact_value
        ),
        *refused,
    ]
    return results, _folded(input_verified, results)
