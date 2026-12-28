"""The repo-root half of the provenance contract (issue #1254; #9454; #9460).

:func:`find_repo_root`, :func:`repo_root_for` and :func:`repo_relative_path`
are the one normalizer every verb emits its ``{path, scope}`` fields
through -- the "repo-relative paths" section of
:mod:`klayout_tools.env_provenance`, which re-exports all three, split out
so that module stays at its per-file size ceiling (the move issues #4746
and #5325 made for ``sim.py``). The disclosure rationale lives in
``env_provenance``'s own docstring; this module adds the producer's answer
to *which* repository, and which of its paths (issues #9454, #9460).

:func:`find_checkout_root` is :func:`find_repo_root` for a run's anchor (a
``klt sim`` request file's directory; through :func:`checkout_root_for`, the
input layout of ``klt drc``/`extract`/`lvs`/`erc`/`pex``/`array-check`,
issue #9457), returning a :class:`CheckoutRoot`: the
same root, plus git's own answer (``git check-ignore``) for each path
:func:`repo_relative_path` is asked about. A path the repository *excludes*
-- a scratch directory, or a ``.git``-less copy of a checkout staged under
an unrelated repository (a sandbox at ``<repo>/loom-nt/<id>/<run>/baseline/``)
-- names nothing in the checkout the report is committed into, so it reports
``external``; a ``sha256`` beside such a field still pins identity. The
decision is per path (#9460): a tracked file the same run includes from
outside the excluded directory keeps ``scope: "repo"``. Everything git
cannot answer for keeps :func:`find_repo_root`'s answer, so an ordinary
checkout's reports are byte-identical.

*Output* paths (a run's artifacts directory, a checkpoint) are the exception
:func:`output_root` draws: they follow the anchor, not their own ignore
status, because ``.klt/`` -- where they land by default -- is ignored by
convention and would otherwise lose its handle in every such checkout. When
the anchor itself is excluded the handles are withheld -- silently no longer:
:func:`output_root` says so on stderr, once per directory (issue #10993).

:func:`checkout_roots` is the one root choice a request-anchored verb makes
(the two roots above, from its request's directory; issue #9510),
:func:`input_envelope` the same rule for one input file anchored on its own
directory (``klt lef-abstract``'s layout), and :func:`plain_root` the root as
a plain string, for the consumers that only do path arithmetic with it (the
text of a generated script, a run's ``cwd``).
"""

from __future__ import annotations

import os
import subprocess
import threading
from collections.abc import Iterable
from typing import Any

from . import _warn

__all__ = [
    "NO_REPO_ROOT",
    "CheckoutRoot",
    "checkout_root_for",
    "find_checkout_root",
    "find_repo_root",
    "checkout_roots",
    "excluded_relative_path",
    "input_envelope",
    "output_root",
    "plain_root",
    "prime_exclusions",
    "repo_relative_path",
    "repo_root_for",
]

#: ``repo_root`` for :func:`repo_relative_path` meaning "no repository owns
#: these paths": every path is ``external``, where ``None`` would re-derive
#: a root from each path's own directory (issue #9454). Only
#: :func:`output_root` hands it out (issue #9460).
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

    The anchor is the input itself, not a request document or the process
    cwd. As a plain string this is for the callers that *use* the root as
    one (link containment, pin anchors: ``signoff_na``, ``signoff_store_pin``,
    ``pdk_osdi``); it names whatever repository sits above ``path``, an
    unrelated one included. A ``{path, scope}`` emitter anchors on
    :func:`checkout_root_for` instead, which reports such a layout
    ``external`` (issue #9457).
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
    the path -- and find an unrelated repository above a checkout copy. A
    :class:`CheckoutRoot` additionally reports ``external`` for a path inside
    it that the repository excludes (issue #9460).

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
    if isinstance(repo_root, CheckoutRoot) and repo_root.excludes(resolved):
        return {"path": None, "scope": "external"}

    relative = os.path.relpath(resolved, root_resolved)
    return {"path": relative.replace(os.sep, "/"), "scope": "repo"}


class _GitUnavailable(Exception):
    """git cannot answer at all (missing, failing, hung) -- fail open."""


def _check_ignore(root: str, relatives: list[str]) -> set[str] | None:
    """The subset of ``relatives`` (POSIX paths below ``root``) that
    ``git check-ignore`` reports as ignored, from one ``--stdin`` call.

    ``None`` when git refused the batch (exit 128: a path it cannot rule on,
    e.g. one inside a submodule, or ``root`` is no repository); raises
    :class:`_GitUnavailable` when git could not run or answered oddly. Never
    any other exception -- the never-raise contract ``_git_tracked`` and
    :func:`klayout_tools.build_identity._git` set for every git probe.
    Tracked files are never "ignored" (no ``--no-index``).
    """
    stdin = b"".join(os.fsencode(relative) + b"\0" for relative in relatives)
    try:
        completed = subprocess.run(
            ["git", "-C", root, "check-ignore", "-z", "--stdin"],
            input=stdin,
            capture_output=True,
            text=False,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _GitUnavailable from exc
    if completed.returncode == 128:
        return None
    if completed.returncode not in (0, 1):  # 1: nothing in the batch is ignored
        raise _GitUnavailable
    out = completed.stdout
    named = os.fsdecode(out) if isinstance(out, bytes) else str(out or "")
    return {name for name in named.split("\0") if name}


class CheckoutRoot(str):
    """:func:`find_repo_root`'s answer for a run's anchor, remembering git's
    per-path exclusion verdicts (issue #9460).

    A ``str`` -- the root itself, so every consumer that does path arithmetic
    with it is unchanged -- that :func:`repo_relative_path` additionally asks
    :meth:`excludes` about each path inside it. Verdicts are cached for the
    run; :meth:`prime` answers many paths with one ``git check-ignore
    --stdin`` call, so a report's include closure costs one subprocess, not
    one per entry. Everything git cannot answer for -- git absent, a ``.git``
    entry with no repository behind it, a timeout -- is *not excluded*: the
    root is kept, as :func:`find_repo_root` would.
    """

    _anchor: str
    _verdicts: dict[str, bool]
    _git_usable: bool
    _lock: threading.Lock

    def __new__(cls, root: str, anchor: str | None = None) -> CheckoutRoot:
        self = super().__new__(cls, root)
        self._anchor = anchor if anchor is not None else root
        self._verdicts = {}
        self._git_usable = _repository_behind(root)
        self._lock = threading.Lock()
        return self

    def __reduce__(self) -> tuple[Any, ...]:
        # A fresh object: the lock cannot travel, and neither can a verdict
        # about a filesystem the copy may not share.
        return (CheckoutRoot, (str(self), self._anchor))

    def _relative(self, path: str | os.PathLike[str]) -> str | None:
        """POSIX path of ``path`` strictly below this root, else ``None``."""
        resolved = os.path.realpath(os.fspath(path))
        root = str(self)
        if not resolved.startswith(root.rstrip(os.sep) + os.sep):
            return None
        return os.path.relpath(resolved, root).replace(os.sep, "/")

    def prime(self, paths: Iterable[str | os.PathLike[str] | None]) -> None:
        """Ask git about every not-yet-known path in ``paths`` at once
        (``None`` entries and paths outside the root are skipped)."""
        relatives = (self._relative(path) for path in paths if path is not None)
        with self._lock:
            self._ask([relative for relative in relatives if relative is not None])

    def excludes(self, path: str | os.PathLike[str]) -> bool:
        """Whether the repository excludes ``path`` (``git check-ignore``).

        ``False`` for the root itself, for a path outside it, for tracked
        content (git never names that "ignored", even force-added beneath an
        ignored directory) and for anything git cannot answer for.
        """
        relative = self._relative(path)
        if relative is None:
            return False
        with self._lock:
            self._ask([relative])
            return self._verdicts.get(relative, False)

    @property
    def anchor(self) -> str:
        """The resolved directory the run anchored on: the request's own, the
        base a withheld output handle is located against (issue #11483)."""
        return self._anchor

    def anchor_excluded(self) -> bool:
        """Whether the repository excludes the run's anchor directory --
        the question issue #9454 asked of the whole run."""
        return self.excludes(self._anchor)

    def _ask(self, relatives: list[str]) -> None:
        """Fill ``_verdicts`` for ``relatives`` (caller holds the lock)."""
        todo = list(dict.fromkeys(r for r in relatives if r not in self._verdicts))
        if not todo or not self._git_usable:
            return
        try:
            self._resolve(todo, repo_checked=False)
        except _GitUnavailable:
            self._git_usable = False  # never pay a hung git's timeout twice

    def _resolve(self, batch: list[str], *, repo_checked: bool) -> None:
        ignored = _check_ignore(str(self), batch)
        if ignored is not None:
            for relative in batch:
                self._verdicts[relative] = relative in ignored
            return
        # Refused. If the repository itself is unusable, say so once instead
        # of bisecting every path into the same refusal; otherwise one path
        # git cannot rule on (a submodule's) must not cost the rest of the
        # batch its answer.
        if not repo_checked and not _repo_answers(str(self)):
            raise _GitUnavailable
        if len(batch) == 1:
            self._verdicts[batch[0]] = False
            return
        middle = len(batch) // 2
        self._resolve(batch[:middle], repo_checked=True)
        self._resolve(batch[middle:], repo_checked=True)


def _repository_behind(root: str) -> bool:
    """Whether the ``.git`` entry at ``root`` can be a repository: a file (a
    linked worktree's or submodule's pointer) or a directory holding ``HEAD``.
    A bare ``.git`` marker -- the fixture shape many suites use -- has no
    repository behind it, so git is never asked about it."""
    marker = os.path.join(root, ".git")
    return os.path.isfile(marker) or os.path.isfile(os.path.join(marker, "HEAD"))


def _repo_answers(root: str) -> bool:
    """Whether ``git -C root`` finds a repository at all."""
    try:
        completed = subprocess.run(
            ["git", "-C", root, "rev-parse", "--git-dir"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


def find_checkout_root(
    start: str | os.PathLike[str] | None = None,
) -> CheckoutRoot | None:
    """:func:`find_repo_root`'s answer for ``start`` as a
    :class:`CheckoutRoot` -- passable straight into
    ``repo_relative_path(repo_root=...)`` -- or ``None`` when there is none.

    No subprocess is spawned here: git is consulted per path, when
    :func:`repo_relative_path` (or :func:`prime_exclusions`) asks.
    """
    root = find_repo_root(start)
    if root is None:
        return None
    anchor = os.path.realpath(str(start) if start is not None else os.getcwd())
    return CheckoutRoot(root, anchor)


def checkout_root_for(
    path: str | os.PathLike[str] | None,
) -> CheckoutRoot | None:
    """:func:`find_checkout_root` for a run anchored on the input *file*
    ``path``: :func:`repo_root_for`'s anchor -- ``path``'s own directory
    (``None`` for ``None``) -- with git's per-path exclusion verdicts
    attached (issue #9457).

    The ``repo_root`` for every ``{path, scope}`` field a layout-anchored
    verb emits (``klt drc``/`extract`/`lvs`/`erc`/`pex``/`array-check``). A
    layout the repository excludes -- above all a ``.git``-less copy of a
    checkout staged under an unrelated repository, a sandbox at
    ``<repo>/loom-nt/<id>/<run>/baseline/`` -- reports ``external`` instead
    of carrying the sandbox prefix under ``scope: "repo"``, naming nothing
    in the checkout the report is committed into. Every other layout keeps
    :func:`repo_root_for`'s answer byte for byte.
    """
    if path is None:
        return None
    return find_checkout_root(os.path.dirname(os.path.abspath(path)))


def prime_exclusions(
    repo_root: str | os.PathLike[str] | None,
    paths: Iterable[str | os.PathLike[str] | None],
) -> None:
    """Have a :class:`CheckoutRoot` answer for all of ``paths`` in one git
    call (a no-op for any other ``repo_root``). Call before a loop of
    :func:`repo_relative_path` over an include closure."""
    if isinstance(repo_root, CheckoutRoot):
        repo_root.prime(paths)


def excluded_relative_path(
    path: str | os.PathLike[str] | None, repo_root: Any
) -> str | None:
    """The POSIX path of ``path`` below ``repo_root`` when that is a
    :class:`CheckoutRoot` whose repository excludes it -- exactly the case
    :func:`repo_relative_path` reports ``external`` for *because* git ignores
    the path -- else ``None`` (issue #10246).

    :func:`repo_relative_path` never emits this path: the shared ``{path,
    scope}`` contract keeps an excluded path out of committed evidence
    (issues #9454, #9460). It exists for the one field a caller may ask to
    name such a file in, ``klt sim``'s ``environment.netlist_closure[]``
    (:mod:`klayout_tools.sim_closure_paths`), which records it under its own
    scope, never ``"repo"``. A path outside the root, the root itself, a
    tracked or merely un-ignored path and anything git cannot answer for are
    all ``None``.
    """
    if path is None or not isinstance(repo_root, CheckoutRoot):
        return None
    return repo_root._relative(path) if repo_root.excludes(path) else None


#: Anchors :func:`output_root` has announced as excluded in this process.
_announced: set[str] = set()
_announce_lock = threading.Lock()

#: Where a run whose output handles are withheld still writes them, as the
#: warning names it: the layout every verb shares by default. A verb that
#: writes elsewhere passes its own (issue #11483).
DEFAULT_OUTPUT_LAYOUT = ".klt/<verb>/<run_id>/ or the named outputs.dir"


def _announce_excluded(repo_root: CheckoutRoot, layout: str) -> None:
    """Warn, once per anchor directory, that the run's output handles are
    withheld: the redaction is otherwise silent while the files are still
    written (issue #10993). A run scopes several output paths, each through a
    fresh :class:`CheckoutRoot`, so the memory is the module's, not the
    root's; the first announcement names its caller's ``layout``."""
    with _announce_lock:
        first = repo_root._anchor not in _announced
        _announced.add(repo_root._anchor)
    if first:
        _warn.warn(
            "klt: warning: this run's anchor directory is git-ignored "
            f"({repo_root._relative(repo_root._anchor)}/), so its output paths "
            'are reported as {"path": null, "scope": "external"}; the files '
            f"are still written there, under {layout}"
        )


def output_root(repo_root: Any, *, layout: str = DEFAULT_OUTPUT_LAYOUT) -> Any:
    """The ``repo_root`` to normalise a run's *output* paths against: the
    plain root, or :data:`NO_REPO_ROOT` when the repository excludes the run's
    anchor (issue #9454's ``.git``-less copy under an unrelated repository).

    An output (``outdir``, a checkpoint) is not judged by its own ignore
    status as an input is: it lands in ``.klt/`` by default, which a
    repository ignores by convention, and ``external`` there would take away
    the caller's only machine-readable handle on a file it asked ``klt`` to
    write (``docs/json-contract.md``, "Which checkout ..."). Any other
    ``repo_root`` is returned unchanged. Withholding the handle is announced
    on stderr, once per anchor directory (:func:`_announce_excluded`), naming
    ``layout`` -- where this verb writes, when it is not the default.
    """
    if not isinstance(repo_root, CheckoutRoot):
        return repo_root
    if not repo_root.anchor_excluded():
        return str(repo_root)
    _announce_excluded(repo_root, layout)
    return NO_REPO_ROOT


def plain_root(repo_root: Any) -> Any:
    """``repo_root`` as :func:`find_repo_root` answers it: a plain string
    (``None`` and every other root are returned unchanged).

    For the consumers that use a root as a *string* -- the paths a generated
    script embeds, a run's ``cwd`` -- where the only question is whether a
    path resolves inside it. :func:`repo_relative_path` asks a
    :class:`CheckoutRoot` one question more (does the repository exclude the
    path), and a script's text must not turn on that answer: an RTL source
    under an ignored ``build/`` still embeds repo-relative, as before.
    """
    return str(repo_root) if isinstance(repo_root, CheckoutRoot) else repo_root


def checkout_roots(
    start: str | os.PathLike[str] | None = None,
    *,
    layout: str = DEFAULT_OUTPUT_LAYOUT,
) -> tuple[CheckoutRoot | None, Any]:
    """The two roots a request-anchored verb normalises against, from its one
    anchor (the request file's directory): ``(inputs, outputs)`` --
    :func:`find_checkout_root` of the anchor, and :func:`output_root` of
    that -- so a verb makes its one root choice in a single line (issue
    #9510). An input asks git whether the repository excludes it; an output
    follows the anchor. ``layout`` is where the verb writes, for the warning
    ``output_root`` may print."""
    inputs = find_checkout_root(start)
    return inputs, output_root(inputs, layout=layout)


def input_envelope(path: str | os.PathLike[str] | None) -> dict[str, Any]:
    """:func:`repo_relative_path` for an input *file* anchored on its own
    directory -- the layout verbs' anchor (#9457) -- in one call, with git's
    verdict for the path: a file the repository above it excludes, above all
    one in a copy of a checkout staged under an unrelated repository, is
    ``external`` instead of carrying that repository's sandbox prefix (issue
    #9510). ``None`` stays ``absent``.
    """
    if path is None:
        return {"path": None, "scope": "absent"}
    directory = os.path.dirname(os.path.abspath(path))
    return repo_relative_path(path, repo_root=find_checkout_root(directory))
