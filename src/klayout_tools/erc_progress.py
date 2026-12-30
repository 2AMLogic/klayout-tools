"""``klt erc``'s stderr progress: the stage timer wrapped around ``run_erc``.

``klt erc`` used to print nothing between start and the final report, so a
long run on a dense routed layout was indistinguishable from a hang (issue
#10717). The verb now takes ``klt extract``'s own ``progress`` knob
(:mod:`~klayout_tools.extract_progress`): the stages a run opens are
narrated to **stderr**, stdout stays the pure report, and nothing is added
to the report itself -- unlike ``klt extract`` there is no ``timing``
object. :func:`narrated` installs the timer around
:func:`~klayout_tools.erc.run_erc`; :func:`staged` times a phase as one
named stage. Both are inert without a timer, so library callers that never
pass ``progress`` pay nothing.

Stages, in the order a narrated run prints them:

- ``run`` -- the whole run, enclosing every other stage, so the heartbeat
  also covers the work no other stage names (reading the layout, assembling
  the report).
- ``connectivity_extraction`` -- the net graph, from the conductor regions
  up to the extracted circuit. Inside it ``l2n_extract_netlist`` is KLayout's
  own ``LayoutToNetlist.extract_netlist()``, announced by a ``started`` line
  saying that no further output comes until it returns: the call holds the
  interpreter lock for most or all of its run, so the heartbeat may print
  nothing meanwhile (as for ``klt extract``, issue #8469).
- ``gate_loop`` -- the per-gate loop, whose heartbeat and ``finished`` lines
  carry ``-- n/total nets``. The count is of extracted nets, not gates: the
  total is every net the loop visits, including one it skips for having no
  gate-role area.
- ``net_findings`` -- the ``nets[]``-driven connectivity rules.
- ``tie_extraction`` -- the separate tie graph, with its own
  ``l2n_extract_netlist`` call, and ``substrate_pass`` -- the substrate pass
  over that graph. Both appear only when the spec declares ``ties``.

An ``--antenna-only`` run (issue #12120) opens none of ``net_findings``,
``tie_extraction`` or ``substrate_pass``.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any, TypeVar

from .extract_progress import StageTimer, active_timer, stage

_T = TypeVar("_T")


def narrated(func: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Run ``func`` inside the stage timer that ``progress`` controls.

    ``progress`` is consumed here and is not part of the wrapped function's
    signature: ``True`` writes each stage's ``started`` and ``finished`` lines
    plus the heartbeat, ``"heartbeat"`` the heartbeat alone, and the default
    (``False``) nothing. The result is returned untouched.
    """

    @functools.wraps(func)
    def wrapper(
        *args: Any, progress: bool | str = False, **kwargs: Any
    ) -> dict[str, Any]:
        with active_timer(StageTimer(progress=progress, label="klt erc")):
            with stage("run"):
                return func(*args, **kwargs)

    return wrapper


def staged(name: str) -> Callable[[Callable[..., _T]], Callable[..., _T]]:
    """Decorate a phase to run as stage ``name``; a no-op without a timer."""

    def decorator(func: Callable[..., _T]) -> Callable[..., _T]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> _T:
            with stage(name):
                return func(*args, **kwargs)

        return wrapper

    return decorator
