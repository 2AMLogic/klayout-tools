"""Where a ``klt sim`` netlist-closure entry lives (issues #5821, #10246).

``environment.netlist_closure[]`` pins every file of a run's ``.include``
closure by ``sha256`` and places it with the shared ``{path, scope}`` shape.
By default a file inside the checkout that Git ignores is ``{"path": null,
"scope": "external"}`` -- the committable-evidence rule of issues #9454 and
#9460 -- so two ignored includes of one deck can be told apart by digest
only, and a reader cannot say which file an entry was.

**The opt-in (issue #10246).** ``klt sim --closure-ignored-paths`` records
such an entry as ``{"path": "<repo-relative POSIX path>", "scope":
"repo-ignored"}`` instead (:data:`SCOPE_REPO_IGNORED`). It is never
``"repo"``: a ``repo`` path resolves in any clone of the committed checkout,
a ``repo-ignored`` one names a file Git does not carry, so a clone may not
have it. Nothing else moves -- closure order, every ``sha256``, a file
outside the checkout (still ``external``), every other field of the report,
and every other verb. One rule covers every hashed entry, the top deck
(entry 0) included.

The opt-in is the caller's, per invocation, and off unless asked for. From a
``.git``-less copy of a checkout staged under an unrelated repository (the
#9454 sandbox) the path is relative to that *enclosing* repository, so it
carries the sandbox prefix: that disclosure is what the default exists to
prevent, and what a caller opting in from a sandbox asks for.

:func:`recording_ignored_paths` binds the opt-in for the duration of one run
in a :class:`~contextvars.ContextVar` (the pattern ``synthesize_timeout.py``
uses), so the closure writers under :func:`klayout_tools.sim.run_sim` honour
it without a parameter on every function between them, and it never leaks
into a later run. It is bound to the calling thread's context: a
``--batch-set`` runs its members on worker threads, so the CLI refuses the
flag there rather than drop it silently.

**Readers.** :func:`entry_path` is the one place a closure entry is turned
back into a file, for ``klt sim --check`` and ``klt signoff`` alike (and
``klt lvs --check`` for its own closures). A ``repo-ignored`` entry is
*located* exactly like a ``repo`` one -- against ``--root`` or the report's
own checkout, with ``--netlist-at`` still winning -- so ``--check`` re-hashes
it by name where the file exists and reports it missing, by name, where it
does not. ``klt signoff`` never reads it at all
(:mod:`klayout_tools.signoff_sim_closure`): a grade is a function of the
commit, and these bytes are not in it.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from typing import Any

from . import env_provenance_repo
from ._report_verify import resolve_committed_path
from .sim_errors import SimError

__all__ = [
    "FLAG",
    "SCOPE_REPO_IGNORED",
    "default_shape",
    "entry_fields",
    "entry_path",
    "ignored_paths_requested",
    "is_ignored_entry",
    "missing_file_error",
    "recording_ignored_paths",
]

#: ``scope`` of a hashed closure entry whose file is inside the checkout root
#: but excluded by Git (``git check-ignore``), recorded only on request. Its
#: ``path`` is relative to that root, like a ``"repo"`` entry's; unlike one,
#: it may be missing from a clone of the committed checkout.
SCOPE_REPO_IGNORED = "repo-ignored"

#: The CLI spelling of the opt-in, for the errors that name it.
FLAG = "--closure-ignored-paths"

_RECORDING: ContextVar[bool] = ContextVar(
    "klt_sim_closure_ignored_paths", default=False
)


def recording_ignored_paths(enabled: Any = True) -> AbstractContextManager[None]:
    """Bind the opt-in for every ``klt sim`` closure captured inside the
    block: ``with recording_ignored_paths(True): run_sim(request)``.

    ``enabled`` must be a ``bool``. Anything else -- ``"yes"``, ``1``,
    ``None`` -- is a :class:`~klayout_tools.sim_errors.SimError`, raised by
    this call (before the block is entered) rather than a truthiness guess:
    a disclosure opt-in must not be switched on, or quietly left off, by a
    mistyped value. The previous binding is restored on exit, an exception
    included.
    """
    if not isinstance(enabled, bool):
        raise SimError(
            f"closure_ignored_paths ({FLAG}) must be a boolean (got {enabled!r})"
        )
    return _bound(enabled)


@contextmanager
def _bound(enabled: bool) -> Iterator[None]:
    token = _RECORDING.set(enabled)
    try:
        yield
    finally:
        _RECORDING.reset(token)


def ignored_paths_requested() -> bool:
    """Whether the running ``klt sim`` invocation opted in."""
    return _RECORDING.get()


def entry_fields(
    source: str | os.PathLike[str] | None, repo_root: Any
) -> dict[str, Any]:
    """The ``{path, scope}`` of one hashed closure entry.

    The shared normalizer's answer
    (:func:`~klayout_tools.env_provenance_repo.repo_relative_path`), except
    that under the opt-in a file it reports ``external`` *because the
    repository excludes it* keeps its root-relative path under
    :data:`SCOPE_REPO_IGNORED`. A file outside the root stays ``external``
    with no path, and a ``repo`` entry is never touched.
    """
    fields = dict(env_provenance_repo.repo_relative_path(source, repo_root=repo_root))
    if not _RECORDING.get() or fields.get("scope") != "external":
        return fields
    relative = env_provenance_repo.excluded_relative_path(source, repo_root)
    if relative is None:
        return fields
    return {"path": relative, "scope": SCOPE_REPO_IGNORED}


def is_ignored_entry(entry: Any) -> bool:
    """Whether ``entry`` is a closure entry recorded under the opt-in."""
    return isinstance(entry, Mapping) and entry.get("scope") == SCOPE_REPO_IGNORED


def default_shape(closure: Sequence[Any]) -> list[Any]:
    """``closure`` as a run without the opt-in records it: each
    ``repo-ignored`` entry back to ``{"path": null, "scope": "external"}``,
    its ``sha256`` and everything else untouched.

    For a consumer that fingerprints the closure entries themselves (a batch
    completion record's netlist identity): whether a run named its ignored
    includes must not decide whether a later ``--resume`` recognises it.
    """
    return [
        {**entry, "path": None, "scope": "external"}
        if is_ignored_entry(entry)
        else entry
        for entry in closure
    ]


def entry_path(
    entry: dict[str, Any],
    *,
    report_path: str,
    root: str | None,
    override: str | None = None,
) -> str | None:
    """The on-disk path of one closure entry, or ``None`` when unresolvable.

    Public so ``klt signoff`` re-resolves a cited report's closure the same
    way ``--check`` does (issue #7860), not with a second implementation;
    :mod:`klayout_tools.sim_report_check` re-exports it under its original
    name.

    ``override`` (issue #8865) is a caller-named file for this entry (``klt
    sim --check --netlist-at INDEX=PATH``). Like ``resolve_committed_path``'s
    own ``override`` it always wins over the recorded value and is returned
    verbatim, so a relative path anchors to the cwd.

    A ``repo-ignored`` entry (issue #10246) is located as a ``repo`` one:
    its ``path`` is relative to the same root, so ``root`` re-anchors it and
    the report's own checkout places it otherwise. Whether the file is
    *there* is the caller's finding -- a clone does not carry it.
    """
    if override:
        return override
    if is_ignored_entry(entry):
        entry = {**entry, "scope": "repo"}
    if root and entry.get("scope") == "repo":
        relative = entry.get("path")
        return (
            os.path.join(root, relative)
            if isinstance(relative, str) and relative
            else None
        )
    return resolve_committed_path(entry, report_path=report_path)


def missing_file_error(entry: Any, path: str) -> str:
    """The ``checks[].error`` of a hashed closure entry whose file is not at
    ``path``. For a ``repo-ignored`` entry the absence is the expected state
    of a clone, so the message says so, names the recorded path and the
    ways to supply the file -- it is still a non-match, never a pass."""
    message = f"closure file not found: {path}"
    if not is_ignored_entry(entry):
        return message
    return (
        f"{message} (recorded as Git-ignored {entry.get('path')!r}: a clone of "
        "the committed checkout does not carry it; check where the file "
        "exists, or name it with --netlist-at INDEX=PATH)"
    )
