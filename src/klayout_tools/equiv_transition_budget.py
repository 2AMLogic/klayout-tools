"""The stage budget of the ``"yosys-sequential"`` engine's
register-transition check (issue #10996).

``timeout_s`` is documented as applying to each stage of the engine's run,
and the check is one stage: its Yosys runs (the analysis, any duplicate
proofs and the proof, issue #11227) with Python post-processing between
them -- loading the analysis design JSON, mapping the registers, building
and writing the duplicate-proof and comparison circuits. On a large design
that work took longer than the runs, and none of it was budgeted: the
check ran past its ``timeout_s`` until something outside killed it, and the
run ended with no report at all. :class:`Budget` keeps the whole stage inside the one
budget: a Yosys run is charged the time it reports and each post-processing
phase the wall-clock time it takes, checked as the phase ends -- a running
``json.load`` cannot be interrupted, so a single phase can overshoot the
budget by at most its own length -- and the proof run gets only what is
left.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from .equiv_yosys import _write_yosys_log, _YosysRunResult

#: The wall clock the post-processing is measured on (a Yosys run reports
#: its own time): the seam a controlled clock replaces.
_clock: Callable[[], float] = time.monotonic


class Budget:
    """The check's one ``timeout_s``, in seconds of its own elapsed time:
    what its Yosys runs reported plus what the post-processing between
    them took."""

    def __init__(self, timeout_s: float) -> None:
        self.timeout_s = timeout_s
        self.elapsed = 0.0
        self._mark = _clock()

    def ran(self, run: _YosysRunResult) -> None:
        """Charge a finished Yosys run; the post-processing clock restarts."""
        self.elapsed += run.elapsed_s
        self._mark = _clock()

    def record_run(self, run: _YosysRunResult, log_path: str) -> None:
        """Charge the solver's reported duration and the wall time to save its log."""
        self.ran(run)
        _write_yosys_log(log_path, run)
        self._charge_wall_time()

    def _charge_wall_time(self) -> None:
        now = _clock()
        self.elapsed += now - self._mark
        self._mark = now

    def spent(self, phase: str) -> str | None:
        """Charge the post-processing ``phase`` just finished: why the check
        is out of budget -- naming the phase that spent the last of it -- or
        ``None`` while time is left."""
        self._charge_wall_time()
        if self.elapsed < self.timeout_s:
            return None
        return (
            f"the check's {self.timeout_s}s budget ran out while {phase} "
            f"({round(self.elapsed, 3)}s spent); the proof did not start"
        )

    @property
    def remaining(self) -> float:
        """What is left of the budget: nothing (``0`` or less) once spent."""

        return self.timeout_s - self.elapsed
