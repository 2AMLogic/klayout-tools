"""Select gallery layout streams from a pointed run or recorded evidence."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from klayout_tools._provenance import content_hash

_STREAM_SUFFIXES = (".gds", ".gds.gz", ".oas")

_CONTROL_STREAMS = {
    stem + suffix
    for stem in ("layout_smoke", "negative-control")
    for suffix in _STREAM_SUFFIXES
}

_ROUTED_GDS_RE = re.compile(r"_routed(?!.*_inner)", re.IGNORECASE)


def is_routed(path: Path) -> bool:
    return _ROUTED_GDS_RE.search(path.stem) is not None


def select_best_gds(candidates: list[Path], *, strict: bool = False) -> Path | None:
    """Among multiple GDS candidates in one directory, prefer a
    `*_routed*.gds` (excluding `*_inner*`) match -- the fully assembled,
    pad-ring/guard-ring-closed block -- over sub-block exports like
    `amp_input_pair.gds`/`pnp_ctat.gds` that a `compose`/`draw` step also
    writes into the same report directory.

    A single unambiguous candidate is used as-is, *unless* it is itself an
    `_inner` variant under `strict` mode -- a lone `*_inner.gds` with no
    sibling non-`_inner` file is a pre-pad-ring/guard-ring intermediate,
    not something safe to stage as "the" block layout. With multiple
    candidates and no `*_routed*` match: `strict=False` (the default, used
    for a plain `layout/*.gds`-style directory) falls back to alphabetical
    first, matching this function's original behavior. `strict=True` (used
    for a `reports/<run>/` directory, which is known to routinely hold
    heterogeneous sub-block exports alongside the assembled block) instead
    returns `None` -- silently staging a sub-block export as "the layout"
    would be worse than reporting `IN_DESIGN_STATUS` for that run and
    trying the next search location.
    """
    if not candidates:
        return None
    routed = [p for p in candidates if is_routed(p)]
    if routed:
        return sorted(routed)[0]
    if len(candidates) == 1:
        sole = candidates[0]
        if not (strict and "_inner" in sole.stem.lower()):
            return sole
    if strict:
        return None
    return sorted(candidates)[0]


def is_layout_name(name: str) -> bool:
    return name.endswith(_STREAM_SUFFIXES) and name not in _CONTROL_STREAMS


def file_within(path: Path, directory: Path, *, direct: bool = False) -> bool:
    """Check the resolved target while keeping the named path for source.path."""
    try:
        target = path.resolve(strict=True)
        root = directory.resolve()
        inside = target.parent == root if direct else target.is_relative_to(root)
        return inside and target.is_file()
    except (OSError, RuntimeError, ValueError):
        return False


def _read_layout_record(path: Path, directory: Path) -> Any:
    if file_within(path, directory):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            pass
    return None


def run_layout(run_dir: Path) -> Path | None:
    """Pick the stream of an already-resolved run directory, or None."""
    try:
        candidates = [
            path
            for path in run_dir.iterdir()
            if is_layout_name(path.name) and file_within(path, run_dir, direct=True)
        ]
    except (OSError, ValueError, RuntimeError):
        return None

    best = select_best_gds(candidates, strict=True)
    if best is not None or len(candidates) < 2:
        return best
    declared = build_top(run_dir)
    return declared if declared in candidates else None


def build_top(run_dir: Path) -> Path | None:
    """The stream a run's own `build.json` names as its top, if any."""
    match _read_layout_record(run_dir / "build.json", run_dir):
        case {"top": {"gds_path": str(name)}} if not Path(name).is_absolute():
            return run_dir / name
    return None


def evidence_top(repo_dir: Path) -> tuple[Path, str] | None:
    """The stream a passing layout check names and the content hash it
    records, whether or not the checkout holds the file."""
    record = _read_layout_record(
        repo_dir / "manifests/evidence/layout-gds.json", repo_dir
    )
    match record:
        case {
            "status": "pass",
            "provenance": {
                "input": {
                    "path": {"scope": "repo", "path": str(name)},
                    "content_hash": str(expected),
                }
            },
        }:
            path = repo_dir / name
            if not Path(name).is_absolute() and is_layout_name(path.name):
                return path, expected
    return None


def find_via_layout_evidence(repo_dir: Path) -> Path | None:
    top = evidence_top(repo_dir)
    if top is None or not file_within(top[0], repo_dir):
        return None
    path, expected = top
    try:
        if content_hash(str(path)) == expected:
            return path
    except OSError:
        pass
    return None
