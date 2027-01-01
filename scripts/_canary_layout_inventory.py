"""Canary gallery source exclusions and offline manifest layout counts."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

from _canary_layout_streams import is_layout_name

# Explicit reports/LATEST lookups may select a run under reports/. The
# recursive search skips reports, check fixtures and the gallery's own output.
POINTER_RUN_DIR_NAME = "reports"
_EXCLUDED_SEARCH_DIR_NAMES = frozenset(
    {
        POINTER_RUN_DIR_NAME,
        "fixtures",
        "drc",
        "lvs",
        "renders",
        "output",
        "erc",
        "controls",
        "lvs-device-coverage",
        "lvs-recheck",
        "lvs-records",
        "erc-reports",
        "erc-records",
    }
)


def is_excluded_search_dir(name: str) -> bool:
    """Match whole directory names so layout trees like output-stage stay eligible."""
    return name in _EXCLUDED_SEARCH_DIR_NAMES


def _has_layout(metadata: Path) -> bool:
    try:
        layout = json.loads(metadata.read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(layout, dict):
        return False
    source = layout.get("source")
    source_path = source.get("path") if isinstance(source, dict) else None
    # A card whose layout came from a release asset (issue #12446) stages no
    # copy; its recorded stream stands in for `layout_file`.
    from_release = isinstance(source, dict) and bool(source.get("url")) and source_path
    if not (layout.get("layout_file") or from_release):
        return False
    # Older metadata can name only the staged file.
    path = PurePosixPath(str(source_path or layout["layout_file"]))
    return is_layout_name(path.name) and all(
        part == POINTER_RUN_DIR_NAME or not is_excluded_search_dir(part)
        for part in path.parent.parts
    )


def layout_counts(blocks_dir: Path, entries: list[dict[str, Any]]) -> tuple[int, int]:
    """Count every manifest slug once, including those awaiting their first ingest."""
    slugs = {entry["slug"] for entry in entries}
    with_layout = sum(
        _has_layout(metadata)
        for metadata in blocks_dir.glob("*/output/layout.json")
        if metadata.parent.parent.name in slugs
    )
    return with_layout, len(slugs) - with_layout
