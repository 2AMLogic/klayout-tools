"""The scratch directory a batch run collects its job's outputs into (issues
#10402 and #10566) -- beside ``sim_errors``, whose install keeps those
outputs, because ``sim_commands`` is at its file-size ceiling.

The directory outlives the run whenever the job's outputs are in it and
nothing else has them: when a refusal at the install could move them nowhere
(:class:`~klayout_tools.sim_errors.OutputsLeftInPlace`), and when the run is
interrupted once they are collected."""

from __future__ import annotations

import os
import shutil
import tempfile

from . import sim_batch
from ._broken_pipe import print_best_effort
from .sim_errors import OutputsLeftInPlace, _keep_beside


class ScratchDirectory:
    """A new temporary directory, removed when the run leaves it -- unless
    :class:`~klayout_tools.sim_errors.OutputsLeftInPlace` is what leaves it,
    or an interrupt finds a job's outputs collected into it
    (:meth:`collect_outputs`).

    That error is :func:`~klayout_tools.sim_errors.ensure_fresh_dir` saying
    the job's collected outputs are still in here, because it could move them
    nowhere else. The directory then outlives the run, and the error's
    message names where the outputs are. ``tempfile.TemporaryDirectory``
    cannot be told to stand down before Python 3.12, hence ``mkdtemp`` and a
    removal made here.

    The directory is its own path to ``os.path`` and ``pathlib``.
    """

    def __init__(self, prefix: str) -> None:
        self.path = tempfile.mkdtemp(prefix=prefix)
        self._outputs: tuple[str, str] | None = None

    def __fspath__(self) -> str:
        return self.path

    def collect_outputs(
        self, config: sim_batch.BatchConfig, job_id: str, *, outdir: str
    ) -> str:
        """Collect job ``job_id``'s outputs into this directory, as
        ``.klt-collected-<job-id>``, and return that tree.

        From the moment the collection returns, an interrupt keeps them
        (issue #10566): moved beside ``outdir`` under their own name, the way
        a refusal keeps them, or left here when ``outdir`` cannot take them
        -- and then this directory is not removed either. The interrupt is
        re-raised, after one line on stderr names where the outputs are.

        The tree is the run's to keep before anything is collected, and not
        once the collection has stopped -- a failed download, an interrupt
        -- so that no interrupt lands between the outputs being complete and
        being kept, and none keeps half a tree."""
        tree = os.path.join(self.path, f".klt-collected-{job_id}")
        self._outputs = (tree, outdir)
        try:
            sim_batch.collect_outputs(config, job_id, tree)
        except BaseException:
            self._outputs = None
            raise
        return tree

    def __enter__(self) -> ScratchDirectory:
        return self

    def __exit__(self, *exc_info: object) -> None:
        value = exc_info[1]
        if isinstance(value, OutputsLeftInPlace):
            return
        if isinstance(value, KeyboardInterrupt) and self._outputs is not None:
            where, left = self._keep_on_interrupt(*self._outputs)
            print_best_effort(
                "klt sim: interrupted; the batch job had already run, and its "
                f"collected outputs were kept in {where}"
            )
            if left:
                shutil.rmtree(self.path, ignore_errors=True)
            return
        shutil.rmtree(self.path, ignore_errors=True)

    def _keep_on_interrupt(self, tree: str, outdir: str) -> tuple[str, bool]:
        """Keep the outputs collected into ``tree``; return how a message
        names where they are, and whether they have left this directory --
        which then goes, as on any other way out.

        A tree a refusal had already moved beside ``outdir`` is neither moved
        again nor removed. A second interrupt while the tree is being moved
        loses nothing: the tree is wherever the move left it, and that is
        what is named."""
        beside = os.path.join(outdir, os.path.basename(tree))
        if not os.path.isdir(tree):
            return repr(beside), True
        try:
            where, in_place = _keep_beside(tree, outdir)
        except KeyboardInterrupt:
            left = not os.path.isdir(tree)
            return repr(beside if left else tree), left
        return where, not in_place
