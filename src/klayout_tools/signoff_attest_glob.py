"""Inventory path-list member expansion for ``klt signoff --attest``
(issue #5614).

Split out of :mod:`klayout_tools.signoff_attest` (file-size ratchet), whose
:func:`~klayout_tools.signoff_attest._path_list` hands every raw member to
:func:`expand_entry`. One path-list entry (``sources`` for item 1,
``testbenches`` for item 9 since #10712, ``hygiene`` for item 10) is either a
literal repo-relative path string -- the only form before #5614 -- or, from
inventory ``schema_version`` 2 on, a ``{"glob": "<pattern>"}`` object expanded
at attest time to the **git-tracked** files matching it.

Git-tracked-only is load-bearing, not a preference: a filesystem glob would
sweep up a developer's untracked local files, so a local ``--attest`` and
CI's ``--attest --check`` would expand to different member sets and the
envelope would stop being byte-deterministic. ``git ls-files`` failing is
therefore an error naming the glob entry -- never a fallback to the
filesystem.

The schema gate lives here too: a glob entry in a ``schema_version: 1``
inventory is refused with a message naming the required version, so an older
``klt`` never silently reinterprets an entry (a bare string must keep meaning
"literal path" forever, which is why the glob form is a mapping, not a
string).

Grading re-expands too (issue #10732). ``klt signoff --manifest`` re-hashes
the files an envelope's ``present`` checks *recorded* (issue #4197), which
cannot see a match that was never recorded: a tracked file a glob gained
after the attest left the row ``met``, and only ``--attest --check`` noticed.
:func:`unattested_members` closes that from the grading side, on the same
basis -- the git index, never the filesystem -- so the two commands agree
about what a glob covers.

This module does not import :mod:`signoff_attest` at module level (which
imports us): the path validator, the inventory reader and the path-list table
are imported lazily. The error class comes from the leaf :mod:`signoff_base`.
"""

from __future__ import annotations

import fnmatch
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ._git_tracked import tracked_files
from ._jsonnum import is_int
from .env_provenance import find_repo_root
from .signoff_artifact import evidence_dir_of, input_artifact_value
from .signoff_base import AttestationError, checkout_env
from .signoff_input_set import member_identity
from .signoff_records import line_roles

#: The inventory ``schema_version`` that introduced ``{"glob": ...}``
#: members. A schema-1 inventory is refused, not silently reinterpreted;
#: later versions accept the key too.
GLOB_SCHEMA_VERSION = 2

#: The only key a glob mapping entry may carry.
_GLOB_KEYS = frozenset({"glob"})

#: Upper bound (seconds) on the ``git ls-files`` call, matching
#: ``build_identity``'s probe budget.
_LS_FILES_TIMEOUT_S = 30


def _normalize(raw: Any, field: str, root: str) -> str:
    from klayout_tools.signoff_attest import _normalize_repo_path

    return _normalize_repo_path(raw, field, root)


def _claim(path: str, field: str, seen: dict[str, str]) -> str:
    """One member's acceptance: the duplicate rule every path obeys.

    Shared by literal and expanded members alike, so a glob naming an
    already-listed file raises the ordinary duplicate error instead of
    silently double-binding it."""
    if path in seen:
        raise AttestationError(
            f"path '{path}' is listed more than once (in '{seen[path]}' and "
            f"'{field}') -- each inventoried file must appear exactly once"
        )
    seen[path] = field
    return path


def is_glob_entry(entry: Any) -> bool:
    """Whether a raw path-list member is a ``{"glob": ...}`` object.

    The entry-form classification this module's :func:`expand_entry`,
    :func:`signoff_attest_presence.split_entries` and
    :func:`signoff_attest_item9.split_testbenches` all dispatch on -- one
    predicate, so the dispatch sites cannot drift (a glob member is never a
    presence candidate nor an object-form bench; a mapping without ``glob`` is
    a malformed path-form entry each site refuses in its own validator)."""
    return isinstance(entry, Mapping) and "glob" in entry


def expand_entry(
    raw: Any,
    field: str,
    root: str,
    seen: dict[str, str],
    schema_version: Any,
) -> list[str]:
    """The normalised repo-relative paths one raw ``field`` entry stands for.

    A string entry is the literal path it always was. A mapping entry is a
    ``{"glob": ...}`` object (schema version 2 and up): the pattern is
    validated, expanded from the git index, and every member claimed through
    the same ``seen`` bookkeeping a literal path goes through. Anything else
    falls through to the literal validator, which refuses it with its usual
    message.
    """
    if isinstance(raw, Mapping):
        return _expand_glob(raw, field, root, seen, schema_version)
    return [_claim(_normalize(raw, field, root), field, seen)]


def _expand_glob(
    raw: Mapping[str, Any],
    field: str,
    root: str,
    seen: dict[str, str],
    schema_version: Any,
) -> list[str]:
    """The git-tracked files a ``{"glob": ...}`` entry binds.

    Zero matches are refused (a glob that attests nothing reintroduces the
    silent-coverage gap in a new shape), and each member walks the same
    normalisation a literal entry does -- so a symlink under a globbed
    directory is refused exactly as a literal symlink path would be.
    """
    if not is_int(schema_version) or schema_version < GLOB_SCHEMA_VERSION:
        raise AttestationError(
            f"'{field}' glob entries need inventory schema_version "
            f"{GLOB_SCHEMA_VERSION} (this inventory declares "
            f'{schema_version!r}) -- set "schema_version": '
            f"{GLOB_SCHEMA_VERSION} or list the paths literally"
        )
    unknown = sorted(key for key in raw if key not in _GLOB_KEYS)
    if unknown or "glob" not in raw:
        raise AttestationError(
            f"'{field}' entries accept a literal path string or an object "
            f"with exactly a 'glob' key (got {unknown or 'no glob key'})"
        )
    pattern = _validated_pattern(raw["glob"], field)
    matches = sorted(
        path
        for path in _tracked_files(root, field, pattern)
        if fnmatch.fnmatchcase(path, pattern)
    )
    if not matches:
        raise AttestationError(
            f"'{field}' glob '{pattern}' matched no git-tracked file -- a "
            "glob that attests nothing is refused, like an empty path list"
        )
    return [_claim(_normalize(path, field, root), field, seen) for path in matches]


def _validated_pattern(raw: Any, field: str) -> str:
    """A glob entry's pattern, in canonical ``/``-separated repo-relative
    form.

    Refused: a non-string or empty value, an absolute path, and any ``..``
    escape -- the same repository-relative contract a literal entry has.
    Empty ``.`` and ``/`` segments are dropped, so ``records//*.md`` and
    ``./records/*.md`` mean ``records/*.md``."""
    if not isinstance(raw, str) or not raw.strip():
        raise AttestationError(f"'{field}' glob patterns must be non-empty strings")
    if os.path.isabs(raw) or raw.startswith(("/", "\\")):
        raise AttestationError(
            f"'{field}' glob pattern '{raw}' is absolute -- inventory paths "
            "are repository-relative"
        )
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise AttestationError(
            f"'{field}' glob pattern '{raw}' is outside the repository "
            "-- a glob may not escape it with '..'"
        )
    return "/".join(parts)


def _tracked_files(root: str, field: str, pattern: str) -> list[str]:
    """Every path the repository's git index tracks, repo-relative.

    ``git ls-files`` is the expansion source, never a filesystem walk: only
    tracked files can be members, or a local ``--attest`` and CI's
    re-attest would bind different sets and the envelope would stop being
    byte-deterministic. git being unusable is an error naming the entry --
    there is no fallback."""
    try:
        completed = subprocess.run(
            ["git", "-C", root, "ls-files", "-z"],
            env=checkout_env(),
            capture_output=True,
            text=True,
            timeout=_LS_FILES_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        completed = None
    if completed is None or completed.returncode != 0:
        detail = "" if completed is None else f": {completed.stderr.strip()}"
        raise AttestationError(
            f"'{field}' glob '{pattern}' could not list git-tracked files in "
            f"'{root}'{detail} -- a glob expands from the git index "
            "(git-tracked files only), never from the filesystem"
        )
    return [path for path in completed.stdout.split("\0") if path]


# --------------------------------------------------------------------------- #
# Grading: re-expand the cited inventory's globs (issue #10732)
# --------------------------------------------------------------------------- #

#: ``detail.artifact_binding.members[].reason`` of the rows
#: :func:`unattested_members` reports. ``unattested_glob_match`` rides a
#: ``stale`` row naming a tracked file a glob covers and no ``present`` check
#: records; the other two ride one ``unverifiable`` row naming the inventory.
REASON_UNATTESTED_MATCH = "unattested_glob_match"
REASON_GLOB_UNLISTABLE = "glob_unlistable"
REASON_INVENTORY_UNREADABLE = "inventory_unreadable"

#: ``detail.hint`` for each reason above -- the remedy it implies.
_HINTS: dict[str, str] = {
    REASON_UNATTESTED_MATCH: (
        "git-tracked files match a glob member of the attested inventory and "
        "have no `present` check in the envelope -- the glob's coverage grew "
        "after it was attested; re-run `klt signoff --attest` on the "
        "inventory and cite the new envelope"
    ),
    REASON_GLOB_UNLISTABLE: (
        "the attested inventory has glob members, which expand from the git "
        "index (`git ls-files`) and never from the filesystem, and git cannot "
        "list the files of the repo root being graded -- it is not a git "
        "checkout of its own, or git is unavailable; grade the manifest "
        "inside its checkout"
    ),
    REASON_INVENTORY_UNREADABLE: (
        "the envelope records an inventory schema_version that allows glob "
        "members, and the inventory it binds could not be read back as the "
        "attested JSON document, so its globs cannot be re-expanded; re-run "
        "`klt signoff --attest` and cite the new envelope"
    ),
}


def _path_lists(envelope: Mapping[str, Any]) -> Sequence[tuple[str, str]]:
    """The ``(field, role)`` path lists whose globs ``envelope``'s inventory
    may hold, or ``()`` when it cannot hold any: the envelope records no
    ``inventory_schema_version`` of :data:`GLOB_SCHEMA_VERSION` or later (a
    hand-written one has no ``attestation`` block, and binds an arbitrary
    file rather than an inventory), or its item has no path list.

    The lists are the producer's own table, so an item that gains glob
    members is covered here without being named."""
    attestation = envelope.get("attestation")
    version = (
        attestation.get("inventory_schema_version")
        if isinstance(attestation, Mapping)
        else None
    )
    item = envelope.get("t1_item")
    if not is_int(item) or not is_int(version) or version < GLOB_SCHEMA_VERSION:
        return ()
    from klayout_tools.signoff_attest import _PATH_LISTS

    return _PATH_LISTS.get(item, ())


def _inventory_binding(resolution: Mapping[str, Any]) -> tuple[Any, Any]:
    """``(path value, recorded hash)`` of the inventory the envelope binds.

    A single-path binding *is* the inventory, including when the covered
    files are bound separately in a records file. A classic set binding
    (item 1, issue #4764) lists it among the members, and the envelope's
    ``source`` says which one; a ``source`` naming no bound member returns
    it with no hash, which nothing can re-hash to."""
    envelope = resolution["envelope"]
    members = resolution.get("input_members")
    if not members or "record_lines" in resolution:
        return input_artifact_value("generic", envelope), resolution["content_hash"]
    named = {"path": envelope.get("source"), "scope": "repo"}
    identity = member_identity(named)
    for member in members:
        if identity is not None and member_identity(member["path"]) == identity:
            return member["path"], member["content_hash"]
    return named, None


def _bound_inventory(
    value: Any,
    recorded: Any,
    resolution: Mapping[str, Any],
    repo_root: str | Path | None,
    resolve: Callable[..., list[str]],
) -> dict[str, Any] | None:
    """The inventory, parsed from the very bytes that re-hash to its pin --
    so the globs read here are the ones that were attested -- or ``None``
    when no candidate is that document. Only the repo-scoped form
    ``--attest`` writes is an inventory binding: any other shape names no
    root its patterns could be relative to."""
    if not (isinstance(value, Mapping) and value.get("scope") == "repo"):
        return None
    from klayout_tools.signoff_attest import _read_inventory

    for candidate in resolve(
        value, resolution["spec"], evidence_dir_of(resolution), repo_root
    ):
        try:
            inventory, digest = _read_inventory(candidate)
        except AttestationError:
            continue
        if digest == recorded:
            return inventory
    return None


def pinned_inventory(
    resolution: Mapping[str, Any],
    repo_root: str | Path | None,
    resolve: Callable[..., list[str]],
) -> dict[str, Any] | None:
    """The inventory an envelope binds, read back from bytes that re-hash to
    its pin (:func:`_bound_inventory`), or ``None``."""
    value, recorded = _inventory_binding(resolution)
    return _bound_inventory(value, recorded, resolution, repo_root, resolve)


def _inventory_globs(
    inventory: Mapping[str, Any] | None, fields: Sequence[tuple[str, str]]
) -> list[tuple[str, str]] | None:
    """``(role, canonical pattern)`` for every glob member of ``inventory``'s
    path lists; ``None`` when there is no inventory, or a pattern is one
    ``--attest`` would have refused (so it cannot be expanded here either)."""
    if inventory is None:
        return None
    globs: list[tuple[str, str]] = []
    for field, role in fields:
        entries = inventory.get(field)
        for entry in entries if isinstance(entries, list) else ():
            if not is_glob_entry(entry):
                continue
            try:
                globs.append((role, _validated_pattern(entry["glob"], field)))
            except AttestationError:
                return None
    return globs


def _recorded_members(resolution: Mapping[str, Any]) -> set[tuple[str, str]]:
    """Local (role, path) pairs from the records file or inline present checks.
    A path attested under a different role does not satisfy this glob."""
    if "record_lines" in resolution:
        return {
            (role, line["path"])
            for line in resolution["record_lines"]
            if isinstance(line["path"], str)
            for role in line_roles(line)
        }
    checks = resolution["envelope"]["attestation"].get("checks")
    return {
        (check["role"], check["path"])
        for check in (checks if isinstance(checks, list) else ())
        if isinstance(check, Mapping)
        and check.get("check") == "present"
        and isinstance(check.get("role"), str)
        and isinstance(check.get("path"), str)
    }


def _unattested_matches(
    globs: Sequence[tuple[str, str]],
    resolution: Mapping[str, Any],
    repo_root: str | Path | None,
) -> list[str] | None:
    """The git-tracked files matching one of ``globs`` that the envelope
    records no ``present`` check for, sorted; ``None`` when the root has no
    git index of its own to expand them from.

    The root is the one a repo-scoped path resolves against
    (:func:`~._git_tracked.repo_scoped_candidates`): the explicit
    ``--repo-root``, else the checkout the evidence file lives in."""
    root = (
        repo_root
        if repo_root is not None
        else find_repo_root(
            evidence_dir_of(resolution) or resolution["spec"].get("cwd") or os.getcwd()
        )
    )
    tracked = tracked_files(root) if root is not None else None
    if tracked is None:
        return None
    recorded = _recorded_members(resolution)
    return sorted(
        {
            path
            for role, pattern in globs
            for path in tracked
            if fnmatch.fnmatchcase(path, pattern) and (role, path) not in recorded
        }
    )


def _member(path: Any, recorded: Any, status: str, reason: str) -> dict[str, Any]:
    """One row in the shape the ``present`` re-hash reports its members in."""
    return {
        "path": {"path": path, "scope": "repo"},
        "content_hash": recorded,
        "status": status,
        "reason": reason,
    }


def unattested_members(
    resolution: Mapping[str, Any],
    repo_root: str | Path | None,
    resolve: Callable[..., list[str]],
    detail: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Re-expand the cited inventory's glob members against the git index and
    report what the envelope does not account for (issue #10732).

    The grading-time counterpart of :func:`_expand_glob`, called beside the
    ``present`` re-hash of issue #4197 and reporting in its member shape
    (plus a ``reason``); ``resolve`` is the grader's own candidate resolver
    (:func:`klayout_tools.signoff._resolve_input_artifact_value`), passed in
    so this module never imports it. Each returned row refuses the citation,
    and ``detail`` (when given) gains the ``hint`` its reason implies:

    - a git-tracked file matching a glob with no ``present`` check of that
      glob's role: one ``stale`` row per file, ``unattested_glob_match`` --
      what ``--attest --check`` reports as drift;
    - the inventory has globs and the repo root being graded has no git index
      of its own to expand them from: one ``unverifiable`` row naming the
      inventory, ``glob_unlistable``. Never a filesystem walk, and never
      another repository's index;
    - the envelope records a glob-capable inventory and binds nothing that
      reads back as it: the same row with ``inventory_unreadable``.

    ``[]`` when there is nothing to re-expand, which is decided without
    asking git: an envelope whose inventory cannot hold a glob
    (:func:`_path_lists`), or an inventory whose path lists hold none. Those
    grade exactly as before, with or without a checkout.
    """
    fields = _path_lists(resolution["envelope"])
    if not fields:
        return []
    value, recorded = _inventory_binding(resolution)
    globs = _inventory_globs(
        _bound_inventory(value, recorded, resolution, repo_root, resolve), fields
    )
    if globs == []:
        return []
    matches = (
        None if globs is None else _unattested_matches(globs, resolution, repo_root)
    )
    if matches is not None:
        reason = REASON_UNATTESTED_MATCH
        rows = [_member(path, None, "stale", reason) for path in matches]
    else:
        reason = (
            REASON_INVENTORY_UNREADABLE if globs is None else REASON_GLOB_UNLISTABLE
        )
        label = value.get("path") if isinstance(value, Mapping) else value
        rows = [_member(label, recorded, "unverifiable", reason)]
    if rows and detail is not None:
        detail["hint"] = _HINTS[reason]
    return rows
