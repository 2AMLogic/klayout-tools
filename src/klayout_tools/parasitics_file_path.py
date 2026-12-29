"""The ``parasitics.coefficient_file.path`` field of a coefficient file
(issue #11236), split out of :mod:`klayout_tools.parasitics_file` when that
module had to grow (issue #11529). The function is unchanged."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .env_provenance import find_repo_root, repo_relative_path
from .env_provenance_repo import CheckoutRoot


def selected_path_field(selected: str, repo_root: str | None) -> dict[str, Any]:
    """:func:`repo_relative_path` for the file the caller selected. A link
    below the repository root is recorded as itself, not as its target, so
    ``name``, ``path`` and a ``--check --rerun`` all mean one input, and
    ``--check`` sees a retargeted link. Scope is still judged on the target: a
    link that leaves the repository, or sits outside it, is ``external``."""
    target = repo_relative_path(selected, repo_root=repo_root)
    if target["scope"] != "repo":
        return target
    external = {"path": None, "scope": "external"}
    # A ``repo`` scope means a root was found: `str` never sees ``None``.
    root = os.path.realpath(
        repo_root or str(find_repo_root(os.path.dirname(os.path.realpath(selected))))
    )
    path = Path(selected)
    anchor = None
    for parent in reversed(path.parents):
        resolved = os.path.realpath(parent)
        if anchor is None:
            if resolved == root:
                anchor = parent
        elif not Path(resolved).is_relative_to(root) or (
            isinstance(repo_root, CheckoutRoot) and repo_root.excludes(resolved)
        ):
            return external
    if anchor is None:
        return external
    return {"path": path.relative_to(anchor).as_posix(), "scope": "repo"}
