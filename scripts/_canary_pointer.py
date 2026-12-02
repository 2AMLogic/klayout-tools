"""Read the component and current run used by a gallery card (issue #8586)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path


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


def components_under(root: Path) -> Iterator[Path]:
    """Check the root pointer, then direct child pointers in sorted order."""
    yield root
    for pointer in sorted(root.glob("*/reports/LATEST")):
        yield pointer.parent.parent


def current_run(component: Path) -> Path | None:
    """Read the component's LATEST pointer if it names an existing run."""
    pointer = component / "reports" / "LATEST"
    if pointer.is_file():
        name = pointer.read_text().strip()
        if name and (run := pointer.parent / name).is_dir():
            return run
    return None
