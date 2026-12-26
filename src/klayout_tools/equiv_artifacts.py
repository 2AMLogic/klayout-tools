"""Ownership of the ``.klt/equiv/`` artifact directory of
:mod:`klayout_tools.equiv` (issue #11349).

Every artifact a ``klt equiv`` run writes has a fixed name under
``<request_dir>/.klt/equiv/`` -- the stage scripts, the flattened
netlists, the Yosys logs, the counterexample replay testbenches and the
sequential engine's resume record -- and the request directory is the only
thing that tells one run's artifacts from another's. Two invocations whose
request files share a directory therefore used to overwrite one another's
files: a run could report ``"equivalent"`` for a non-equivalent pair,
because Yosys executed whichever script was on disk when it opened it.

A run now owns the directory for its whole lifetime through the shared
output-directory lock (:mod:`klayout_tools.output_lock`, issue #2770),
taken before anything under it is created or read, so concurrent
invocations serialize: a second run waits for the first to finish and then
finds the directory exactly as an isolated run would. Unlike ``klt sta`` /
``klt sim`` / ``klt pex``, which refuse a competing run at once, the wait
here is deliberate -- several requests launched in one directory each get
their own verdict instead of an error to retry. The wait is bounded: past
:data:`LOCK_WAIT_S` the run fails with the shared ``outdir_locked`` code.

Leaf module: it imports nothing from the ``equiv`` group except
``equiv_errors``.
"""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Iterator

from .equiv_errors import EquivError
from .output_lock import CODE_LOCKED, OutputLockError, hold_output_dir

#: How long a run waits for a concurrent run to release the artifact
#: directory before failing with ``outdir_locked``. Generous enough to cover
#: a default-budget ``"yosys-sequential"`` run at its worst -- three
#: ``timeout_s`` stage budgets (60 s each) plus a Verilator replay compile --
#: so requests launched together still each get their verdict, and no caller
#: is blocked for longer than that. Read at call time, so a test can shrink
#: it.
LOCK_WAIT_S = 600.0

#: How often a waiting run retries the shared lock, which never blocks.
LOCK_POLL_S = 0.05


def artifact_dir(request_dir: str) -> str:
    """``<request_dir>/.klt/equiv``, where every generated artifact of a run
    is written and kept -- the directory :func:`hold_artifact_dir` owns."""

    return os.path.join(request_dir, ".klt", "equiv")


def make_artifact_dir(path: str) -> None:
    """Create ``path`` (if needed); :class:`EquivError` when that fails."""

    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        raise EquivError(f"could not create output directory '{path}': {exc}") from exc


@contextlib.contextmanager
def hold_artifact_dir(path: str) -> Iterator[str]:
    """Own the artifact directory ``path`` for the duration of the ``with``
    block, waiting for a concurrent run to release it first.

    Yields the canonical directory. A run that still cannot take ownership
    after :data:`LOCK_WAIT_S` fails with :class:`EquivError` carrying the
    shared ``outdir_locked`` code (transient: retry once the owner
    finished); a host that cannot provide the lock at all fails at once
    with ``outdir_lock_unavailable``, since waiting cannot change that.
    The messages are the shared lock's own, as ``klt sta`` reports them,
    with the wait that already happened noted. Nothing under ``path`` is
    created or modified until ownership is held.
    """

    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        held = contextlib.ExitStack()
        try:
            canonical = held.enter_context(hold_output_dir(path))
        except OutputLockError as exc:
            held.close()
            if exc.code != CODE_LOCKED:
                raise EquivError(str(exc), code=exc.code) from exc
            if time.monotonic() >= deadline:
                raise EquivError(
                    f"{exc} (klt equiv already waited {LOCK_WAIT_S:g} s for it)",
                    code=exc.code,
                ) from exc
            time.sleep(LOCK_POLL_S)
            continue
        with held:
            yield canonical
        return
