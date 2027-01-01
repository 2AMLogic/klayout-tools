"""Read the component and current run used by a gallery card (issue #8586)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from _canary_layout_streams import file_within, is_layout_name


def recorded_component(repo_dir: Path, block_dir: Path, repo: str) -> Path | None:
    """Recover a component from a staged stream or an empty-run card."""
    card = block_dir / "output" / "layout.json"
    try:
        source = json.loads(card.read_text())["source"]
        if source["repo"] != repo:
            return None
        path = Path(source["path"])
        if path == Path("."):
            component = Path(source["component"])
        elif "reports" in path.parts:
            component = Path(*path.parts[: path.parts.index("reports")])
        else:
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if component.is_absolute() or ".." in component.parts:
        return None
    return repo_dir / component


def layout_source(
    repo: str, ref: str, repo_dir: Path, stream: Path | None, component: Path | None
) -> dict[str, str]:
    """Keep the selected component when there is no stream path to identify it."""
    source = {"repo": repo, "ref": ref, "path": "."}
    if stream is not None:
        source["path"] = str(stream.relative_to(repo_dir))
    elif component is not None:
        source["component"] = str(component.relative_to(repo_dir))
    return source


def _recorded_source(block_dir: Path, repo: str) -> dict[str, Any]:
    """The `source` of `block_dir`'s card when the same repo recorded it."""
    card = block_dir / "output" / "layout.json"
    try:
        source = json.loads(card.read_text())["source"]
        return source if source["repo"] == repo else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def recorded_stream_name(block_dir: Path, repo: str) -> str | None:
    """The stream `block_dir`'s card names in `source.path`, when the same
    repo recorded it and the name is a repo-relative layout stream."""
    name = _recorded_source(block_dir, repo).get("path")
    if not isinstance(name, str):
        return None
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or not is_layout_name(path.name):
        return None
    return path.as_posix()


def recorded_release_url(block_dir: Path, repo: str) -> str | None:
    """The release asset `block_dir`'s card took its layout from, if any."""
    return _recorded_source(block_dir, repo).get("url") or None


def recorded_release_digest(block_dir: Path, repo: str) -> str | None:
    """The sha256 `block_dir`'s card verified that asset against, if any."""
    digest = _recorded_source(block_dir, repo).get("sha256")
    return digest if isinstance(digest, str) else None


def components_under(root: Path) -> Iterator[Path]:
    """Check the root pointer, then direct child pointers in sorted order."""
    yield root
    for pointer in sorted(root.glob("*/reports/LATEST")):
        yield pointer.parent.parent


def current_run(component: Path, repo_dir: Path) -> Path | None:
    """Read the component's LATEST pointer if it names an existing run.

    The pointer file and the run directory must both resolve inside the
    checkout, and the name must be a relative path without `..`. Anything
    else (empty, missing, escaping) is unresolvable, so the search goes on.
    """
    pointer = component / "reports" / "LATEST"
    if not file_within(pointer, repo_dir):
        return None
    try:
        name = Path(pointer.read_text(encoding="utf-8").strip())
        if not name.parts or name.is_absolute() or ".." in name.parts:
            return None
        run = pointer.parent / name
        if run.is_dir() and run.resolve().is_relative_to(repo_dir.resolve()):
            return run
    except (OSError, ValueError, RuntimeError):
        pass
    return None
