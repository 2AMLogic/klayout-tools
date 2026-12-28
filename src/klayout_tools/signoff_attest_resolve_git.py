"""Git facts ``klt signoff --attest --records --resolve`` reads (issue #5946).

The merge in progress -- which two commits git is merging, and which paths
its index still holds at a conflict stage -- and the committed bytes of a
path at a revision. Everything here is read from the object database and the
index, never from the working tree, so what the two branches attested is
what is compared. The reconciliation built on it is
:mod:`.signoff_attest_resolve_merge`; the entry point is
:mod:`.signoff_attest_resolve`.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass

from .env_provenance import find_repo_root
from .signoff_base import AttestationError, checkout_env

#: Seconds each git call gets, matching the glob expansion's ``ls-files`` budget.
_GIT_TIMEOUT_S = 30

_NOTHING = "Nothing was written"


@dataclass(frozen=True)
class MergeSides:
    """The commits ``--resolve`` reconciles: ``ours`` is ``HEAD``, ``theirs``
    the one ``MERGE_HEAD`` names, ``base`` their merge base (``None`` for
    unrelated histories)."""

    ours: str
    theirs: str
    base: str | None


def git(root: str, *args: str) -> subprocess.CompletedProcess[bytes]:
    """One ``git -C root ...`` query. A git that cannot be run is an
    :class:`AttestationError`: ``--resolve`` fails closed rather than
    attest a tree it cannot ask about the merge of. It asks ``root``'s own
    repository and index, whatever the caller's environment names."""
    env = checkout_env()
    env.pop("GIT_INDEX_FILE", None)  # The merge is in the checkout's own index.
    try:
        return subprocess.run(
            ["git", "-C", root, *args],
            capture_output=True,
            timeout=_GIT_TIMEOUT_S,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AttestationError(
            f"--resolve could not run git in '{root}': {exc}"
        ) from exc


def git_text(root: str, *args: str) -> str | None:
    """Stdout of one git query, or ``None`` when git answers with a failure."""
    done = git(root, *args)
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8", "surrogateescape").strip()


def repo_root(inventory: str) -> str | None:
    """The repository ``inventory`` is in -- the root ``build_attestation``
    resolves inventory paths against."""
    return find_repo_root(os.path.dirname(os.path.realpath(os.path.abspath(inventory))))


def relative(path: str, root: str) -> str:
    """A filesystem path under ``root`` as a ``/``-separated relative one,
    the form the index lists paths in."""
    return os.path.relpath(os.path.realpath(os.path.abspath(path)), root).replace(
        os.sep, "/"
    )


def merge_sides(root: str) -> MergeSides | None:
    """The two branches git is merging in ``root``, or ``None`` outside a
    merge. :class:`AttestationError` for an octopus merge (several
    ``MERGE_HEAD`` parents): there is no one "theirs" to reconcile with."""
    located = git_text(root, "rev-parse", "--git-path", "MERGE_HEAD")
    if located is None:
        raise AttestationError(
            f"--resolve could not locate MERGE_HEAD in '{root}': {_NOTHING}"
        )
    heads = located if os.path.isabs(located) else os.path.join(root, located)
    if not os.path.isfile(heads):
        return None
    with open(heads, encoding="utf-8") as handle:
        parents = handle.read().split()
    if not parents:
        return None
    if len(parents) > 1:
        raise AttestationError(
            f"--resolve reads one merge, and MERGE_HEAD names {len(parents)} "
            "parents (an octopus merge) -- write the pair with the ordinary "
            f"--records write. {_NOTHING}"
        )
    ours = git_text(root, "rev-parse", "--verify", "HEAD")
    if ours is None:
        raise AttestationError(f"--resolve could not resolve HEAD in '{root}'")
    return MergeSides(
        ours=ours,
        theirs=parents[0],
        base=git_text(root, "merge-base", "HEAD", parents[0]),
    )


def unmerged_paths(root: str) -> list[str]:
    """Every path the index holds at a conflict stage (1, 2 or 3), once and
    sorted. ``git ls-files -u`` lists an unmerged path once per stage."""
    listed = git(root, "ls-files", "-u", "-z")
    if listed.returncode != 0:
        detail = listed.stderr.decode("utf-8", "replace").strip()
        raise AttestationError(
            f"--resolve could not list the unmerged paths in '{root}'"
            f"{': ' + detail if detail else ''}"
        )
    return sorted(
        {
            entry.split(b"\t", 1)[1].decode("utf-8", "surrogateescape")
            for entry in listed.stdout.split(b"\0")
            if entry
        }
    )


def renamed_from(root: str, base: str | None, rev: str, rel: str) -> set[str]:
    """The other names git's rename detection gives ``rel`` between ``base``
    and ``rev``, in either direction."""
    if base is None:
        return set()
    listed = _read(
        root,
        rev,
        rel,
        "diff",
        "--no-ext-diff",
        "--name-status",
        "-z",
        "--find-renames",
        "--diff-filter=R",
        base,
        rev,
        "--",
    ).split(b"\0")
    names: set[str] = set()
    for old, new in zip(listed[1::3], listed[2::3], strict=True):
        pair = {
            old.decode("utf-8", "surrogateescape"),
            new.decode("utf-8", "surrogateescape"),
        }
        if rel in pair:
            names |= pair - {rel}
    return names


def paths_mentioning(root: str, rev: str, needle: str) -> list[str]:
    """Every path at ``rev`` whose committed content contains ``needle``."""
    done = git(root, "grep", "-l", "-z", "--full-name", "-F", "-e", needle, rev, "--")
    if done.returncode not in (0, 1):  # 1: no match
        detail = done.stderr.decode("utf-8", "replace").strip()
        raise AttestationError(
            f"--resolve could not search {rev}"
            f"{': ' + detail if detail else ''}. {_NOTHING}"
        )
    prefix = f"{rev}:".encode("ascii")
    return [
        entry.removeprefix(prefix).decode("utf-8", "surrogateescape")
        for entry in done.stdout.split(b"\0")
        if entry
    ]


def blob(root: str, rev: str | None, rel: str) -> bytes | None:
    """The committed bytes of ``rel`` at ``rev``, or ``None`` when no file is
    there (nor, with ``rev`` ``None``, at a merge base at all).

    Absent is what ``ls-tree`` answers by listing no file -- or ``rel`` lying
    outside the repository, where nothing is committed. A tree or blob git
    cannot read is an :class:`AttestationError`: taken for an absent side it
    would change what the three-way reconciliation concludes."""
    if rev is None or rel == ".." or rel.startswith("../"):
        return None
    listed = _read(
        root, rev, rel, "--literal-pathspecs", "ls-tree", "-z", rev, "--", rel
    )
    if not listed:
        return None
    _mode, kind, oid = listed.split(b"\t", 1)[0].decode("ascii").split()
    if kind != "blob":
        return None
    return _read(root, rev, rel, "cat-file", "blob", oid)


def _read(root: str, rev: str, rel: str, *args: str) -> bytes:
    """Stdout of one object-database query for ``rel`` at ``rev``, which git
    must be able to answer."""
    done = git(root, *args)
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip()
        raise AttestationError(
            f"--resolve could not read '{rel}' at {rev}"
            f"{': ' + detail if detail else ''}. {_NOTHING}"
        )
    return done.stdout
