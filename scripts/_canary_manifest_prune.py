"""Remove the block directory of every canary `--sync-manifest` drops.

The site publishes whatever it finds under `blocks/`: both discovery paths
(`site/scripts/copy-renders.mjs`, `site/src/data/loadLayouts.ts`) list the
directory tree and neither reads `canaries.json`. A repo that went private
therefore left the manifest but stayed served until `blocks/<slug>/` went
(issue #7883), so the sync removes it in the same diff a reviewer sees.

Only slugs the previous manifest listed are candidates. Eight directories
under `blocks/` (the `sky130-ota-5t` worked example, the corpus standard
cells) are not canary repos and have never been in a manifest.
"""

from __future__ import annotations

import re
import shutil
import stat
from pathlib import Path
from typing import Any

# One plain path component, as GitHub names a repo: no separator and nothing
# absolute, and no leading dot, which also rules out `.`, `..` and hidden
# names.
_SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# The block root's own files, which a hand-edited manifest could name as a
# slug.
RESERVED_NAMES = frozenset({"README.md", "canaries.json"})


class PruneError(Exception):
    """An unsafe removal target, or a removal that failed. Either way the
    manifest must be left as it was."""


def dropped_slugs(
    previous: list[dict[str, Any]], proposed: list[dict[str, Any]]
) -> list[str]:
    """Slugs listed in `previous` but absent from `proposed` (sorted)."""
    kept = {entry["slug"] for entry in proposed}
    return sorted({entry["slug"] for entry in previous} - kept)


def _problem(slug: str, path: Path) -> str | None:
    """Why `path` may not be removed, or None when it may be (or is absent)."""
    if not _SLUG_RE.fullmatch(slug):
        return f"slug {slug!r} is not a plain directory name"
    if slug in RESERVED_NAMES:
        return f"slug {slug!r} is reserved by the block root"
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"cannot inspect {path}: {exc}"
    if stat.S_ISLNK(mode):
        return f"{path} is a symlink"
    if not stat.S_ISDIR(mode):
        return f"{path} is not a directory"
    return None


def prune_dropped_blocks(
    blocks_dir: Path,
    previous: list[dict[str, Any]],
    proposed: list[dict[str, Any]],
    *,
    dry_run: bool = False,
) -> list[Path]:
    """Remove `blocks_dir/<slug>/` for every slug dropped from `previous`
    to `proposed`, and say so for each; returns the directories removed (under
    `dry_run`, the ones that would be). A dropped slug with no directory is
    harmless.

    Every target is checked before anything is removed, and nothing is
    removed under `dry_run`. An unsafe target, or a removal that fails,
    raises `PruneError`. Callers rewrite the manifest only once this
    returns, so after a failure the manifest still names every dropped slug
    for the retry."""
    slugs = dropped_slugs(previous, proposed)
    problems = [p for p in (_problem(slug, blocks_dir / slug) for slug in slugs) if p]
    if problems:
        raise PruneError(
            "refusing to remove dropped canary directories: " + "; ".join(problems)
        )
    existing = [blocks_dir / slug for slug in slugs if (blocks_dir / slug).is_dir()]
    if dry_run:
        for path in existing:
            print(f"ingest-canary: would remove {path}")
        return existing
    for path in existing:
        try:
            shutil.rmtree(path)
        except OSError as exc:
            raise PruneError(
                f"could not remove {path}: {exc}; the manifest was not rewritten"
            ) from exc
        print(f"ingest-canary: removed {path}")
    return existing
