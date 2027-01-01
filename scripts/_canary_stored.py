"""The layouts a canary checkout's `klt artifact` manifests store (#12446).

An entry records where a stream would have been in the tree (`name`) and the
sha256 of its uncompressed bytes. `scripts/_canary_release.py` looks the
streams up among the canary's release assets.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path

from _canary_layout_inventory import POINTER_RUN_DIR_NAME, is_excluded_search_dir
from _canary_layout_streams import file_within, is_layout_name

_MANIFEST_SUFFIX = ".manifest.json"
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def artifact_manifests(repo_dir: Path) -> list[Path]:
    """Every `*.manifest.json` under the checkout, sorted, hidden trees skipped."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(repo_dir):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        found.extend(
            Path(dirpath) / name
            for name in filenames
            if name.endswith(_MANIFEST_SUFFIX)
        )
    return sorted(found)


def _stored_entries(path: Path, repo_dir: Path) -> Iterator[tuple[Path, str]]:
    """`(name, sha256)` of every layout-bearing entry of a `klt artifact`
    manifest at `path`. Deliberately lenient: canaries keep other tools'
    `*.manifest.json` files and `klt` test fixtures beside their own, so a
    file that is not `{entries: [...]}` is not theirs to read, and only an
    entry carrying a `name` and a sha256 is taken. The download's digest
    check is what the refresh trusts, not this read."""
    if not file_within(path, repo_dir):
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return
    for entry in data["entries"]:
        if not isinstance(entry, dict):
            continue
        name, sha256 = entry.get("name"), entry.get("sha256")
        if (
            isinstance(name, str)
            and isinstance(sha256, str)
            and _SHA256_RE.fullmatch(sha256)
        ):
            # `klt artifact put --name-prefix .` writes "./layout/...".
            # Collapse dots and repeated separators before comparing streams.
            yield Path(name), sha256


def _is_stored_name(path: Path, repo_dir: Path) -> bool:
    """A repo-relative stream the tree search would accept, with no copy in
    the checkout (a copy is the tree search's to find)."""
    if path.is_absolute() or ".." in path.parts or not is_layout_name(path.name):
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
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        # Invalid paths (including embedded NULs) are not missing streams.
        return False
    return False


def stored_layouts(repo_dir: Path, run_dir: Path | None) -> dict[str, set[str]]:
    """The streams the checkout's manifests store, each with its digests.

    An entry counts when its `name` is a stream the tree search accepts and
    the checkout holds no such file. When a pointer resolved to a run with
    no usable stream (`run_dir`), only a path inside that run counts: the
    pointer stays authoritative, and a stored export of an older run is not
    the layout.
    """
    stored: dict[str, set[str]] = {}
    for path in artifact_manifests(repo_dir):
        for name, sha256 in _stored_entries(path, repo_dir):
            inside = run_dir is None or (repo_dir / name).is_relative_to(run_dir)
            if inside and _is_stored_name(name, repo_dir):
                stored.setdefault(name.as_posix(), set()).add(sha256)
    return stored
