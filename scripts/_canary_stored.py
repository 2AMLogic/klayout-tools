"""The layouts a canary's committed `klt artifact` manifests store (#12446).

An entry records where a stream would have been in the tree (`name`) and the
sha256 of its uncompressed bytes. `scripts/_canary_release.py` looks the
streams up among the canary's release assets.

The manifests are read from the pinned commit, never from the working copy:
a cached clone keeps local edits and untracked files across checkouts, and a
digest from one of those is not the pin `source.ref` claims.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from _canary_errors import IngestError
from _canary_layout_inventory import POINTER_RUN_DIR_NAME, is_excluded_search_dir
from _canary_layout_streams import (
    build_top,
    evidence_top,
    is_layout_name,
    is_routed,
)

_MANIFEST_SUFFIX = ".manifest.json"
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _git(repo_dir: Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True)
    if result.returncode != 0:
        stderr = result.stderr.decode(errors="replace").strip()
        raise IngestError(
            f"could not read the pinned commit of {repo_dir.name} "
            f"(git {args[0]}, exit {result.returncode}): {stderr}"
        )
    return result.stdout


def committed_files(repo_dir: Path, ref: str) -> dict[str, str]:
    """The blob id of every regular file in commit `ref`, by path. A
    directory that is no git checkout has no commit, hence no files."""
    if not (repo_dir / ".git").exists():
        return {}
    files = {}
    listing = _git(repo_dir, "ls-tree", "-r", "-z", "--full-tree", ref)
    for record in listing.split(b"\0")[:-1]:
        meta, _, name = record.partition(b"\t")
        mode, _, blob = meta.decode().split()
        if mode.startswith("100"):  # not a symlink or a submodule
            files[os.fsdecode(name)] = blob
    return files


def _is_manifest(name: str) -> bool:
    """A `*.manifest.json` outside hidden trees."""
    parents = PurePosixPath(name).parent.parts
    return name.endswith(_MANIFEST_SUFFIX) and not any(
        part.startswith(".") for part in parents
    )


def _stored_entries(blob: bytes) -> Iterator[tuple[Path, str | None]]:
    """`(name, sha256)` of every named entry of a `klt artifact` manifest,
    the digest None when the entry has no valid one. Deliberately lenient:
    canaries keep other tools' `*.manifest.json` files and `klt` test
    fixtures beside their own, so a file that is not `{entries: [...]}` is
    not theirs to read. The download's digest check is what the refresh
    trusts, not this read."""
    try:
        data = json.loads(blob)
    except (ValueError, RecursionError):
        return
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return
    for entry in data["entries"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        sha256 = entry.get("sha256")
        valid = isinstance(sha256, str) and _SHA256_RE.fullmatch(sha256)
        # `klt artifact put --name-prefix .` writes "./layout/...".
        # Collapse dots and repeated separators before comparing streams.
        yield Path(entry["name"]), sha256 if valid else None


def _is_stored_name(path: Path, repo_dir: Path, files: dict[str, str]) -> bool:
    """A repo-relative stream the tree search would accept, with no committed
    copy in the checkout (a copy is the tree search's to find)."""
    if path.is_absolute() or ".." in path.parts or not is_layout_name(path.name):
        return False
    if path.as_posix() in files:  # even when the cached clone lost the file
        return False
    if any(
        p != POINTER_RUN_DIR_NAME and is_excluded_search_dir(p)
        for p in path.parent.parts
    ):
        return False
    try:
        # A missing parent can hide an overlong basename from stat().
        limit = os.pathconf(repo_dir, "PC_NAME_MAX") if hasattr(os, "pathconf") else 255
        if limit > 0 and any(len(part.encode("utf-8")) > limit for part in path.parts):
            return False
        (repo_dir / path).stat()
        held = (repo_dir / path).resolve()
    except FileNotFoundError:
        return True
    except (OSError, RuntimeError, ValueError):
        # Invalid paths (including embedded NULs) are not missing streams.
        return False
    root = repo_dir.resolve()
    # A local leftover at the path does not make the commit hold the stream.
    return not (
        held.is_relative_to(root) and held.relative_to(root).as_posix() in files
    )


def stored_layouts(
    repo_dir: Path, ref: str, run_dir: Path | None
) -> dict[str, set[str]]:
    """The streams the manifests of commit `ref` store, each with its digests.

    An entry counts when its `name` is a stream the tree search accepts and
    the checkout holds no such file. One without a valid sha256 still counts,
    so that it cannot pass for a layout nobody stored; a stream with no valid
    digest at all has an empty set. When a pointer resolved to a run with no
    usable stream (`run_dir`), only a path inside that run counts: the
    pointer stays authoritative, and a stored export of an older run is not
    the layout.
    """
    stored: dict[str, set[str]] = {}
    files = committed_files(repo_dir, ref)
    for blob in sorted({files[name] for name in files if _is_manifest(name)}):
        for name, sha256 in _stored_entries(_git(repo_dir, "cat-file", "blob", blob)):
            inside = run_dir is None or (repo_dir / name).is_relative_to(run_dir)
            if inside and _is_stored_name(name, repo_dir, files):
                digests = stored.setdefault(name.as_posix(), set())
                if sha256 is not None:
                    digests.add(sha256)
    return stored


def named_top(
    stored: dict[str, set[str]],
    repo_dir: Path,
    run_dir: Path | None,
    tree: str | None,
    recorded: str | None,
    verified: str | None,
) -> tuple[str, str] | None:
    """The stored stream an explicit record names as the layout, and that
    record.

    The card's `recorded` stream comes first. The others yield to a routed
    `tree` stream: the current run's `build.json`, the layout evidence when it
    checked the stored bytes, then the digest the card `verified`, which finds
    a release's stream again under a new name unless the checkout now holds
    the recorded one.
    """
    if recorded in stored:
        return recorded, "the card"
    if tree is not None and is_routed(Path(tree)):
        return None
    top = build_top(run_dir) if run_dir is not None else None
    if top is not None:
        name = top.relative_to(repo_dir).as_posix()
        if name in stored:
            return name, "the current run's build.json"
        if name == tree:
            return None
    evidence = evidence_top(repo_dir)
    if evidence is not None:
        name = evidence[0].relative_to(repo_dir).as_posix()
        if evidence[1].removeprefix("sha256:") in stored.get(name, ()):
            return name, "the layout evidence"
    if tree is not None and tree == recorded:
        return None
    renamed = [name for name, digests in stored.items() if verified in digests]
    return (renamed[0], "the digest on the card") if len(renamed) == 1 else None
