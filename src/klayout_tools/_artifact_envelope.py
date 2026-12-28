"""Committable artifact envelope with a content digest (issue #4931)."""

from __future__ import annotations

import enum
import os
from typing import Any, Final

from ._provenance import content_hash
from .env_provenance import find_repo_root, repo_relative_path
from .env_provenance_repo import CheckoutRoot, output_root


class _Anchor(enum.Enum):
    CWD = "cwd"


#: ``repo_root`` default: the repo containing the process's cwd, the historical
#: anchor. A sentinel because ``None`` is already taken -- it means "no repo".
ANCHOR_CWD: Final = _Anchor.CWD

RepoRoot = str | os.PathLike[str] | None | _Anchor


def path_envelope(
    path: str | os.PathLike[str] | None, *, repo_root: RepoRoot = ANCHOR_CWD
) -> dict[str, Any]:
    """``path`` as the committable ``{path, scope}`` envelope (relative to
    ``repo_root``, never the absolute host path) -- the digest-free
    counterpart :func:`hashed_path_envelope` adds ``sha256`` to, and the
    shape the OpenROAD log recorder's fields use (issue #6764).

    ``repo_root`` is the repo the ``"repo"`` scope is relative to; ``None``
    means there is none (every present path ``external`` -- not
    :func:`repo_relative_path`'s own ``None`` default, which rediscovers a
    repo from the path). The default is
    the invoking cwd's repo, which varies per invocation: a verb that reads
    a request document passes the request's own repo root instead, so one
    run yields one committed report from any directory (issue #6762)."""
    root = find_repo_root() if repo_root is ANCHOR_CWD else repo_root
    if path is not None and root is None:
        return {"path": None, "scope": "external"}
    return repo_relative_path(path, repo_root=root)


def hashed_path_envelope(
    path: str | None, *, repo_root: RepoRoot = ANCHOR_CWD
) -> dict[str, Any]:
    """``path`` as the committable ``{path, scope}`` envelope (relative to
    ``repo_root``, never the absolute host path) plus ``sha256``: the
    ``sha256:``-prefixed digest of the file as it stands now, or ``None`` when
    it was not produced. Call after the producing process closed the file.

    ``repo_root`` is the repo the ``"repo"`` scope is relative to; ``None``
    means there is none (everything is ``external``). The default is the
    invoking cwd's repo, which varies per invocation: a verb that reads a
    request document passes the request's own repo root instead, so one run
    yields one committed report from any directory (issue #6762)."""
    envelope = path_envelope(path, repo_root=repo_root)
    envelope["sha256"] = content_hash(path)
    return envelope


def request_dir_locator(path: str | None, *, request_dir: str) -> str | None:
    """``path`` as a POSIX path relative to ``request_dir`` -- the directory
    the request's own relative paths resolve against -- when it lies at or
    below that directory; ``None`` when it does not, or ``path`` is ``None``.

    Never absolute, and never naming a component above ``request_dir``
    (issue #11483): a ``..``-climbing relative path would be a guess at how
    two directories sit beside each other, not a locator. Both sides are
    resolved first, so an anchor reached through a symlink still locates a
    file written through the real path, and the other way round.
    """
    if path is None:
        return None
    resolved = os.path.realpath(path)
    anchor = os.path.realpath(request_dir)
    try:
        relative = os.path.relpath(resolved, anchor)
    except ValueError:  # different drives or shares on Windows
        return None
    if relative in (os.curdir, os.pardir) or relative.startswith(os.pardir + os.sep):
        return None
    return relative.replace(os.sep, "/")


def output_path_envelope(path: str | None, *, checkout: RepoRoot) -> dict[str, Any]:
    """:func:`path_envelope` for one *output* of a request-anchored verb,
    with the additive ``request_dir_path`` locator when the handle is withheld
    (:func:`_withheld_locator`)."""
    return _withheld_locator(
        path, path_envelope(path, repo_root=_output_root(checkout)), checkout
    )


def hashed_output_envelope(path: str | None, *, checkout: RepoRoot) -> dict[str, Any]:
    """:func:`output_path_envelope` with the ``sha256`` that
    :func:`hashed_path_envelope` adds."""
    return _withheld_locator(
        path, hashed_path_envelope(path, repo_root=_output_root(checkout)), checkout
    )


def _output_root(checkout: RepoRoot) -> RepoRoot:
    """The root a request's *outputs* normalise against
    (:func:`klayout_tools.env_provenance_repo.output_root`); any other root
    is the caller's own choice and is passed on unchanged."""
    return output_root(checkout) if isinstance(checkout, CheckoutRoot) else checkout


def _withheld_locator(
    path: str | None, envelope: dict[str, Any], checkout: RepoRoot
) -> dict[str, Any]:
    """``envelope`` with ``request_dir_path`` when the repository excludes the
    request's directory (issue #11483).

    Then :func:`_output_root` is :data:`NO_REPO_ROOT` and the ``{path,
    scope}`` envelope reads ``{"path": null, "scope": "external"}`` (issues
    #9454, #9460) -- that redaction stays byte for byte. Beside it, the
    locator names the file relative to the request's directory
    (:func:`request_dir_locator`), so a caller that knows where it put the
    request can still open what ``klt`` wrote for it and check it against the
    ``sha256``. ``null`` where no such locator exists (an output directory
    outside the request's): the envelope says so rather than guessing. The key
    is absent whenever the handle is kept -- an ordinary checkout's report is
    unchanged -- and for an ``absent`` envelope.
    """
    if isinstance(checkout, CheckoutRoot) and checkout.anchor_excluded():
        if path is not None:
            envelope["request_dir_path"] = request_dir_locator(
                path, request_dir=checkout.anchor
            )
    return envelope


def source_defines_envelope(
    source_defines: dict[str, Any], repo_root: RepoRoot = ANCHOR_CWD
) -> list[dict[str, Any]]:
    """A **path-keyed** mapping as the committable list form (issue #5784): an
    envelope cannot be a JSON object key, and a source outside the repo has no
    path to key on at all. Each resolved absolute key becomes its own
    :func:`hashed_path_envelope` (same ``repo_root``, #6762) under ``source``;
    ``[]`` when empty."""
    return [
        {"source": hashed_path_envelope(path, repo_root=repo_root), "defines": defines}
        for path, defines in source_defines.items()
    ]
