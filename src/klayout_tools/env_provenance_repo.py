"""The repo-root half of the provenance contract (issue #1254; #9454).

:func:`find_repo_root`, :func:`repo_root_for` and :func:`repo_relative_path`
are the one normalizer every verb emits its ``{path, scope}`` fields
through -- the "repo-relative paths" section of
:mod:`klayout_tools.env_provenance`, which re-exports all three, split out
so that module stays at its per-file size ceiling (the move issues #4746
and #5325 made for ``sim.py``). The disclosure rationale lives in
``env_provenance``'s own docstring; this module adds the producer's answer
to *which* repository (issue #9454).

:func:`find_checkout_root` is :func:`find_repo_root` for a run's anchor (a
``klt sim`` request file's directory): the nearest ``.git`` is that run's
checkout only while its repository does not *exclude* the anchor. A
``.git``-less copy of a checkout staged under an unrelated repository -- a
sandbox at ``<repo>/loom-nt/<id>/<run>/baseline/`` -- otherwise makes every
``scope: "repo"`` path the report echoes carry the sandbox prefix, naming
nothing in the checkout the report is committed into. Git's own answer
(``git check-ignore``) withdraws the root as :data:`NO_REPO_ROOT`, and
:func:`repo_relative_path` reports ``external`` for it -- a ``sha256``
beside such a field still pins identity. Everything git cannot answer for
keeps :func:`find_repo_root`'s answer, so an ordinary checkout's reports
are byte-identical.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

__all__ = [
    "NO_REPO_ROOT",
    "find_checkout_root",
    "find_repo_root",
    "repo_relative_path",
    "repo_root_for",
]

#: ``repo_root`` for :func:`repo_relative_path` meaning "no repository owns
#: these paths": every path is ``external``, where ``None`` would re-derive
#: a root from each path's own directory (issue #9454).
NO_REPO_ROOT: Any = object()


def find_repo_root(start: str | os.PathLike[str] | None = None) -> str | None:
    """The nearest ancestor of ``start`` (default: the process's cwd) holding
    a ``.git`` entry, or ``None`` if there is none.

    A ``.git`` *file* counts as well as a directory, so this resolves
    correctly from inside a linked git worktree. No subprocess is spawned --
    a record writer runs this per record, and shelling out to git would be
    both slower and dependent on git being installed.
    """
    current = os.path.realpath(str(start) if start is not None else os.getcwd())
    while True:
        if os.path.exists(os.path.join(current, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def repo_root_for(path: str | os.PathLike[str] | None) -> str | None:
    """The repo root a run over ``path`` normalises its input-path fields
    against -- :func:`find_repo_root` from ``path``'s own directory (``None``
    for ``None``).

    Anchoring on the input itself, not on a request document or the process
    cwd, keeps ``scope: "repo"`` meaning the same thing for every verb that
    emits a :func:`repo_relative_path` field (`klt drc`/`extract`/`lvs`/
    `erc`/`pex`).
    """
    if path is None:
        return None
    return find_repo_root(os.path.dirname(os.path.abspath(path)))


def repo_relative_path(
    path: str | os.PathLike[str] | None,
    *,
    repo_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Normalise one path into the committable ``{path, scope}`` shape.

    - ``{"path": "<repo-relative POSIX path>", "scope": "repo"}`` when ``path``
      is inside ``repo_root`` (the repo root itself is ``"."``).
    - ``{"path": null, "scope": "external"}`` when it is outside -- the
      absolute path is *never* emitted. This is the case that used to leak:
      a PDK under the author's home directory. Pin such an input by identity
      (name/version/content hash), not by location.
    - ``{"path": null, "scope": "absent"}`` when ``path`` is ``None``, so
      "not resolved" stays distinguishable from "outside the repo".

    ``repo_root`` defaults to :func:`find_repo_root`'s answer for ``path``'s
    own directory. With no repo root at all, every path is ``external``: the
    failure mode is losing detail, never leaking it. :data:`NO_REPO_ROOT`
    says there is none (issue #9454) where ``None`` would derive one from
    the path -- and find an unrelated repository above a checkout copy.

    Every verb emits its input/output path fields through this one
    normalizer (no module-local wrappers) so they agree on exactly one
    ``{path, scope}`` shape. Resolve ``path`` first (e.g. against the request
    file's own directory); a bare relative string resolves against the
    process cwd. The reader counterpart is
    :func:`~klayout_tools._report_verify.resolve_committed_path`.
    """
    if path is None:
        return {"path": None, "scope": "absent"}
    if repo_root is NO_REPO_ROOT:
        return {"path": None, "scope": "external"}

    resolved = os.path.realpath(str(path))
    root = (
        repo_root
        if repo_root is not None
        else find_repo_root(os.path.dirname(resolved))
    )
    if root is None:
        return {"path": None, "scope": "external"}

    root_resolved = os.path.realpath(str(root))
    if resolved == root_resolved:
        return {"path": ".", "scope": "repo"}
    # `startswith` on the root *plus a separator* -- `/x/canary-secrets` must
    # not be read as living inside `/x/canary`.
    if not resolved.startswith(root_resolved.rstrip(os.sep) + os.sep):
        return {"path": None, "scope": "external"}

    relative = os.path.relpath(resolved, root_resolved)
    return {"path": relative.replace(os.sep, "/"), "scope": "repo"}


def _git_stdout(cwd: str, *args: str) -> str | None:
    """Stdout of ``git -C <cwd> <args>``, or ``None`` when git is missing
    from ``$PATH``, the command fails, or it does not finish promptly. Never
    raises -- the never-raise contract ``_git_tracked._git_stdout`` and
    :func:`klayout_tools.build_identity._git` set for every git probe."""
    try:
        completed = subprocess.run(
            ["git", "-C", cwd, *args], capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout if completed.returncode == 0 else None


def find_checkout_root(start: str | os.PathLike[str] | None = None) -> str | Any:
    """:func:`find_repo_root`'s answer for ``start``, or :data:`NO_REPO_ROOT`
    when that repository *excludes* ``start`` (issue #9454) -- passable
    straight into ``repo_relative_path(repo_root=...)``.

    Tracked content is never "ignored", so an ordinary checkout -- committed
    or merely not yet -- keeps its root; so does everything git cannot
    answer for (git absent, a ``.git`` entry with no repository behind it,
    a failure). Only an unambiguous "excluded" changes anything: callers get
    :func:`find_repo_root`'s answer in every other case, ``None`` included.
    """
    root = find_repo_root(start)
    if root is None:
        return None
    resolved = os.path.realpath(str(start) if start is not None else os.getcwd())
    relative = os.path.relpath(resolved, root)
    if relative == ".":
        return root
    named = _git_stdout(root, "check-ignore", "--", relative)
    return NO_REPO_ROOT if named and named.strip() else root
