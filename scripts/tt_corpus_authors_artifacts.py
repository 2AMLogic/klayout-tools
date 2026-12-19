"""The authors' side of the tt06 comparison: one design's submitted artifacts.

Used by ``tt_corpus_authors.py``, which documents the whole comparison. This
module reads the two artifacts the shuttle repository publishes per project,
through the Phase 1 cache: ``projects/<macro>/stats/synthesis-stats.txt`` (a
Yosys ``stat`` of the synthesis stage) and ``projects/<macro>/commit_id.json``
(the source commit and flow pins the authors' run recorded). Every figure it
returns is parsed from fetched bytes; a design that cannot be read becomes an
``Excluded`` carrying the reason token the headline counts.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from tt_corpus_fetch import BlobCache, FetchError, safe_macro

RAW_URL = "https://raw.githubusercontent.com/{repository}/{commit}/{path}"
GITHUB = "https://github.com/"
STAGE = "synthesis"
_HTTP_STATUS = re.compile(r"HTTP Error (\d+)")
_SECTION = re.compile(r"^=== (.+) ===$")
_CELLS = re.compile(r"^\s+Number of cells:\s*(\d+)\s*$")
_TYPE = re.compile(r"^\s+(\S+)\s+(\d+)\s*$")
_AREA = re.compile(r"^\s+Chip area for module '\\(.+?)':\s*(\S+)\s*$")


class Excluded(ValueError):
    """A design leaves the comparison; ``exclusion`` is its reason token."""

    def __init__(self, exclusion: str, reason: str) -> None:
        super().__init__(reason)
        self.exclusion = exclusion


def fetch(cache: BlobCache, url: str) -> tuple[bytes, str]:
    """One artifact through the cache; a transport failure is an exclusion."""
    try:
        data, digest, _ = cache.fetch(url)
    except FetchError as exc:
        status = _HTTP_STATUS.search(str(exc))
        exclusion = {404: "absent", 410: "expired"}.get(
            int(status.group(1)) if status else 0, "unavailable"
        )
        raise Excluded(exclusion, str(exc)) from exc
    return data, digest


def section_lines(text: str, macro: str) -> list[str]:
    """The lines of the macro's own ``=== <macro> ===`` section, up to the
    next section header."""
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line == f"=== {macro} ==="), None
    )
    if start is None:
        raise Excluded("unparseable", f"no stat section for module {macro!r}")
    body: list[str] = []
    for line in lines[start + 1 :]:
        if _SECTION.match(line):
            break
        body.append(line)
    return body


def scan_section(
    body: list[str], macro: str
) -> tuple[int | None, str | None, dict[str, int]]:
    """The printed cell count, the printed chip-area text and the per-type
    histogram of one section; a figure the section does not print is ``None``."""
    cells: int | None = None
    area: str | None = None
    histogram: dict[str, int] = {}
    for line in body:
        if found := _CELLS.match(line):
            cells = int(found.group(1))
        elif found := _AREA.match(line):
            if found.group(1) != macro:
                raise Excluded(
                    "unparseable",
                    f"chip area is printed for module {found.group(1)!r}",
                )
            area = found.group(2)
        elif cells is not None and (found := _TYPE.match(line)):
            histogram[found.group(1)] = int(found.group(2))
    return cells, area, histogram


def printed_area(area: str) -> Decimal:
    """The printed chip area as a finite, non-negative number."""
    try:
        printed = Decimal(area)
    except InvalidOperation as exc:
        raise Excluded("unparseable", f"Chip area {area!r} is not a number") from exc
    if not printed.is_finite() or printed < 0:
        raise Excluded("unparseable", f"Chip area {area!r} is not a non-negative area")
    return printed


def parse_stats(text: str, macro: str) -> dict[str, Any]:
    """The macro's section of a Yosys ``stat``: printed cells, chip area and
    the per-type histogram, which must sum to the printed cell count."""
    cells, area, histogram = scan_section(section_lines(text, macro), macro)
    if cells is None:
        raise Excluded("unparseable", "no Number of cells line")
    if area is None:
        raise Excluded("unparseable", f"no Chip area printed for module {macro!r}")
    printed = printed_area(area)
    counted = sum(histogram.values())
    if counted != cells:
        raise Excluded(
            "unparseable",
            f"the cell types sum to {counted}; the printed Number of cells is {cells}",
        )
    return {
        "cells": cells,
        "area": printed,
        "cells_by_type": dict(sorted(histogram.items())),
    }


def read_commit_id(data: bytes, design: dict[str, Any]) -> dict[str, Any]:
    """The flow pins ``commit_id.json`` records, once its commit is the pinned
    source; an artifact of another commit describes other source."""
    try:
        doc = json.loads(data)
    except ValueError as exc:
        raise Excluded("unparseable", f"commit_id.json is not JSON: {exc}") from exc
    commit = doc.get("commit") if isinstance(doc, dict) else None
    if not isinstance(commit, str) or not commit:
        raise Excluded("unparseable", "commit_id.json names no commit")
    if commit != design["commit"]:
        raise Excluded(
            "commit_mismatch",
            f"commit_id.json hardened commit {commit}; the pinned source is "
            f"{design['commit']}",
        )
    return {key: doc.get(key) for key in ("openlane_version", "pdk_version")}


def authors_side(
    design: dict[str, Any], cache: BlobCache, source: dict[str, Any]
) -> dict[str, Any]:
    """The authors' figures of one design, read from its artifacts only."""
    macro = design["macro"]
    if safe_macro(macro) is None:
        raise Excluded("unavailable", f"unsafe macro name: {macro!r}")
    prefix = f"projects/{macro}/"
    repository = source["repository"].removeprefix(GITHUB)

    def artifact(path: str) -> tuple[bytes, dict[str, str]]:
        url = RAW_URL.format(repository=repository, commit=source["commit"], path=path)
        data, digest = fetch(cache, url)
        return data, {"path": path, "url": url, "sha256": digest}

    data, stats_artifact = artifact(prefix + "stats/synthesis-stats.txt")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Excluded(
            "unparseable", f"synthesis-stats.txt is not UTF-8: {exc}"
        ) from exc
    parsed = parse_stats(text, macro)
    data, commit_id = artifact(prefix + "commit_id.json")
    flow = read_commit_id(data, design)
    return {
        "artifact": {"stage": STAGE, **stats_artifact},
        "flow": {"commit_id": commit_id, **flow},
        "cells": parsed["cells"],
        "area_um2": float(parsed["area"]),
        "cells_by_type": parsed["cells_by_type"],
    }
