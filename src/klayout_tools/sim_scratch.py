"""The scratch directory a batch run collects its job's outputs into
(issue #10402) -- beside ``sim_errors``, whose install keeps those outputs,
because ``sim_commands`` is at its file-size ceiling."""

from __future__ import annotations

import contextlib
import shutil
import tempfile
from collections.abc import Iterator

from .sim_errors import OutputsLeftInPlace


@contextlib.contextmanager
def scratch_directory(prefix: str) -> Iterator[str]:
    """A new temporary directory, removed on the way out -- unless an
    :class:`~klayout_tools.sim_errors.OutputsLeftInPlace` is what leaves it.

    That error is :func:`~klayout_tools.sim_errors.ensure_fresh_dir` saying
    the job's collected outputs are still in here, because it could move them
    nowhere else. The directory then outlives the run, and the error's
    message names where the outputs are. ``tempfile.TemporaryDirectory``
    cannot be told to stand down before Python 3.12, hence ``mkdtemp`` and a
    removal made here.
    """
    scratch = tempfile.mkdtemp(prefix=prefix)
    left = False
    try:
        yield scratch
    except OutputsLeftInPlace:
        left = True
        raise
    finally:
        if not left:
            shutil.rmtree(scratch, ignore_errors=True)
