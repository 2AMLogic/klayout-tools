"""Broker-free local half of ``klt artifact verify --local`` (issue #5591),
a sibling of :mod:`artifact_verify` kept separate so neither module grows
past its per-file size ratchet ceiling (issue #5464). The broker-backed
``verify_manifest`` and :func:`load_manifest` stay in :mod:`artifact_verify`;
the manifest-entry plumbing (:func:`select_entry`, :func:`hash_file`,
:func:`_git`) lives in :mod:`artifact_objects`.

Re-hashes manifest entries against files under a root -- no broker call, no
network, no credential; the semantics and exit codes are documented in
``docs/cli/artifact.md`` (§ Local verification). :func:`entry_path_under_root`,
the check that keeps a manifest ``name`` inside that root, is shared with the
whole-manifest restore of ``klt artifact get --all``
(:mod:`artifact_restore`, issue #9017).
"""

from __future__ import annotations

import os
from typing import Any

from .artifact_objects import _git, hash_file, select_entry
from .artifact_verify import ArtifactError, load_manifest


def _local_root_for(path: str) -> str:
    """The ``--root`` default for a local verify of the manifest at
    ``path``: its git checkout root, else the process cwd."""
    return (
        _git(os.path.dirname(os.path.abspath(path)), "rev-parse", "--show-toplevel")
        or os.getcwd()
    )


def entry_path_under_root(
    name: str, root: str, root_real: str, *, what: str = "verify root"
) -> str:
    """The file a manifest entry ``name`` names under ``root``: ``root/name``
    normalized. A ``name`` that would resolve outside the root (an absolute
    path, a ``..`` climb, a symlink escape) is refused with
    ``name_escapes_root`` before anything is read or written there; ``what``
    names the root in the refusal. ``klt artifact get --all`` shares the
    check for its output directory (:mod:`artifact_restore`, issue #9017)."""
    candidate = os.path.normpath(os.path.join(root, name))
    resolved = os.path.realpath(candidate)
    if os.path.isabs(name) or (
        resolved != root_real and not resolved.startswith(root_real + os.sep)
    ):
        raise ArtifactError(
            f"manifest entry name {name!r} resolves outside the {what}",
            "name_escapes_root",
            {"name": name, "root": root_real, "resolved": resolved},
        )
    return candidate


def _verify_entry_local(
    entry: dict[str, Any], root: str, root_real: str
) -> dict[str, Any]:
    """Re-hash one entry in place under ``root``. An entry with no ``name``
    cannot resolve to a file and is reported as ``no_name``; a ``name`` that
    would resolve outside the root refuses the run before anything is read."""
    result: dict[str, Any] = {
        "sha256": entry["sha256"],
        "name": entry.get("name"),
        "size": entry["size"],
    }
    name = entry.get("name")
    if not name:
        return {**result, "status": "no_name"}
    candidate = entry_path_under_root(name, root, root_real)
    result["path"] = candidate
    if not os.path.isfile(candidate):
        return {**result, "status": "absent"}
    observed_sha, observed_size = hash_file(candidate)
    if observed_size < entry["size"]:
        # Missing bytes: the size label carries more information than the
        # hash label here, so a truncated file is reported as a size failure
        # even though its hash deviates too.
        return {**result, "status": "size_mismatch", "observed_size": observed_size}
    if observed_sha != entry["sha256"]:
        return {
            **result,
            "status": "hash_mismatch",
            "observed_sha256": observed_sha,
            "observed_size": observed_size,
        }
    if observed_size != entry["size"]:
        return {**result, "status": "size_mismatch", "observed_size": observed_size}
    return {**result, "status": "ok"}


def verify_manifest_local(
    path: str, selector: str | None = None, root: str | None = None
) -> dict[str, Any]:
    """Verify manifest entries against files under ``root`` instead of the
    store: no broker call, no network, no credential. Each selected entry
    whose ``name`` resolves to a file under ``root`` (default: the
    manifest's git checkout root, else the process cwd) is re-hashed and its
    sha256 and size compared to the manifest entry.

    With a ``selector`` exactly one entry is checked and an ``absent`` one is
    a failure: the caller named an entry it needs. Without a selector every
    entry is checked, ``absent`` ones are reported but expected (the large
    objects live in the store, not in git), and a run in which **no** entry
    is present is refused as ``nothing_verified`` so an empty checkout can
    never look like a pass. An entry with no ``name`` is reported as
    ``no_name`` and is not locally checkable.
    """
    manifest = load_manifest(path)
    if root is None:
        root = _local_root_for(path)
    root_real = os.path.realpath(root)
    entries: list[dict[str, Any]] = manifest["entries"]
    if selector is not None:
        entries = [select_entry(manifest, selector, path)]
    results = [_verify_entry_local(entry, root, root_real) for entry in entries]
    checked = [r for r in results if r["status"] not in ("absent", "no_name")]
    if selector is None and not checked:
        raise ArtifactError(
            f"no entry of {path} resolves to a file under {root_real}",
            "nothing_verified",
            {"entries": results, "root": root_real},
        )
    # Without a selector an absent or unnamed entry is reported, not a
    # failure; with one, the caller named an entry it needs, so it is.
    not_ok = set() if selector is not None else {"absent", "no_name"}
    failed = [r for r in results if r["status"] != "ok" and r["status"] not in not_ok]
    return {
        "status": "ok" if not failed else "failed",
        "mode": "local",
        "root": root_real,
        "entry_count": len(results),
        "failed_count": len(failed),
        "entries": results,
    }
