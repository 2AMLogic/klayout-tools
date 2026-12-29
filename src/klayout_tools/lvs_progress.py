"""Stage narration for a whole ``klt lvs`` run (issue #10074).

``klt lvs --progress`` used to narrate the inline layout extraction alone,
through that extraction's own ``klt extract`` timer. On a large gate-level
block the work around it runs long too -- the Verilog reference conversion
before the extraction, and the reference read, netlist preparation and compare
after it -- and wrote nothing, so a slow run and a hung one differed only by
the clock.

:func:`narrated` installs one :class:`~klayout_tools.extract_progress.StageTimer`
labelled ``klt lvs`` for the run, and :func:`staged` opens these stages on it,
in the order the run executes them:

``reference_conversion``
    A ``gate-level-verilog`` reference resolved and converted to SPICE. Runs
    *before* the extraction (issue #7822); no other reference form has it.
``reference_preparation``
    After the extraction: the reference read (reusing that conversion) and
    its pre-compare transforms -- alias joins, the power-connectivity check,
    the power-only prune, per-circuit combine, flatten.
``netlist_preparation``
    What both netlists go through together: stack normalisation, circuit
    selection, deck resolution and the whole-netlist device combine.
``compare``
    The engine's compare with its setup and the classification of its result.

The inline extraction keeps its own timer and its ``klt extract:`` lines
(:func:`extract_layout_progress`): no ``klt lvs`` stage is open while it runs,
so the two timers never report the same interval. Each timer's ``total``
counts from its own start -- the run's for ``klt lvs:`` lines, the
extraction's for ``klt extract:`` lines.

While the ``klayout`` engine's comparer runs, the compare writes its own
heartbeat (:mod:`klayout_tools.lvs_timeout`), which pauses this timer's, so
the ``compare`` stage gets one periodic line per interval rather than two.
The pause stops the timer's heartbeat thread, so the forked child of an
``options.compare_timeout_s`` compare is started without it.

The report carries the timer's ``timing`` object (issue #11432), the shape
``klt extract`` emits: ``stages`` (exclusive wall seconds per named stage),
``total_seconds`` and ``unattributed_seconds``. The extraction's own timer
is credited to the run as the ``extract_layout`` stage, and its ``timing``
object -- the extraction's sub-stages -- is published under that name.
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable, Iterator
from typing import Any, ParamSpec, TypeVar

from .extract_progress import StageTimer, active_timer, current_timer, stage

_P = ParamSpec("_P")
_R = TypeVar("_R")

#: Prefix of every line the run-level timer writes.
LABEL = "klt lvs"

EXTRACT_LAYOUT = "extract_layout"
REFERENCE_CONVERSION = "reference_conversion"
REFERENCE_PREPARATION = "reference_preparation"
NETLIST_PREPARATION = "netlist_preparation"
COMPARE = "compare"


def narrated(func: Callable[_P, _R]) -> Callable[_P, _R]:
    """Run ``func`` (:func:`~klayout_tools.lvs._run_loaded_lvs`) under the run-level
    timer, built from its own ``progress`` argument: ``True`` narrates stage
    starts and finishes plus the heartbeat, ``"heartbeat"`` the heartbeat
    alone, ``False`` nothing. The timer's ``timing`` object (with every timer
    credited inside the run, issue #11432) is added to the returned report."""

    @functools.wraps(func)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        progress: Any = kwargs.get("progress", False)
        timer = StageTimer(progress=progress, label=LABEL)
        with active_timer(timer):
            report: Any = func(*args, **kwargs)
        timing = timer.report()
        # Credited timers sit beside ``stages``/``total_seconds``/
        # ``unattributed_seconds``, so none may take one of those names.
        clash = timing.keys() & timer.credited.keys()
        assert not clash, f"credited stage shadows a timing field: {sorted(clash)}"
        report["timing"] = timing | timer.credited
        return report

    return wrapper


def staged(name: str) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Decorator: every call of the function is stage ``name`` on the active
    timer, and a plain call without one."""

    def decorate(func: Callable[_P, _R]) -> Callable[_P, _R]:
        @functools.wraps(func)
        def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            with stage(name):
                return func(*args, **kwargs)

        return wrapper

    return decorate


def extract_layout_progress(progress: bool | str) -> contextlib.ExitStack:
    """Enter the inline extraction's own timer and its ``extract_layout``
    stage (issue #4347); the caller closes the returned scope. Its seconds
    are credited to the run-level timer it runs inside, when there is one
    (issue #11432)."""
    scope = contextlib.ExitStack()
    scope.enter_context(_extract_layout_timer(progress))
    return scope


@contextlib.contextmanager
def _extract_layout_timer(progress: bool | str) -> Iterator[None]:
    run_timer = current_timer()
    timer = StageTimer(progress=progress)
    with active_timer(timer), stage(EXTRACT_LAYOUT):
        yield
    if run_timer is not None:
        timing = timer.report(stages_only=True)
        run_timer.credit(EXTRACT_LAYOUT, timing["total_seconds"], timing)
