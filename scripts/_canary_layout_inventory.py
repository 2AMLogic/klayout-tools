"""Canary gallery source exclusions and offline manifest layout counts."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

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
    }
)


def is_excluded_search_dir(name: str) -> bool:
    """Treat an aspect such as lvs-device-coverage as an LVS check directory."""
    return name.partition("-")[0] in _EXCLUDED_SEARCH_DIR_NAMES


def _has_layout(metadata: Path) -> bool:
    try:
        layout = json.loads(metadata.read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(layout, dict) or not layout.get("layout_file"):
        return False
    source = layout.get("source")
    source_path = source.get("path", ".") if isinstance(source, dict) else "."
    return all(
        part == POINTER_RUN_DIR_NAME or not is_excluded_search_dir(part)
        for part in PurePosixPath(str(source_path)).parent.parts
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
