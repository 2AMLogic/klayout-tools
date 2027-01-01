"""What a unit slice settles before it reads its checkpoint (issue #12425).

An unsliced run picks its thread pin from the units it is about to dispatch and
observes its model libraries only when no saved row is reused. Both would make
a slice's numbers depend on how the request was cut or interrupted. The pin is
written to a run-directory ``.spiceinit``, which *replaces* ``~/.spiceinit``:
a one-unit slice without it reads the home file's settings where the unsplit
run does not. And a model include edited between two attempts would leave rows
of both versions in one report.

:func:`settle` decides both for a slice, from the request's whole expansion and
the slice's whole range, and :func:`klayout_tools.sim_slice.checkpoint_key`
keys the saved rows on the result. Without a slice, :func:`threads_per_worker`
and :func:`model_library_closure` are what a run did before slices existed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import sim_memory_cap, sim_model_closure, sim_slice, sim_spiceinit
from .sim_echo_checks import OFFHOST_BACKENDS

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim import _ResolvedSimRequest
    from .sim_corner_point import CornerPoint

_Closure = list[list[dict[str, Any]]]


@dataclass(frozen=True)
class Launch:
    """One slice's thread pin, and the files its units read because of it."""

    threads: int | None
    ambient_init: str | None
    closure: _Closure | None


def _pin(resolved: _ResolvedSimRequest, backend: str, units: int) -> int | None:
    """Resolve the pin once on the executing host, before probing or dispatch."""
    if backend in OFFHOST_BACKENDS:
        return None
    if resolved.threads_per_worker is not None:
        return resolved.threads_per_worker
    workers = (
        sim_memory_cap.resolve_max_workers(resolved.max_workers)
        if backend == "local-parallel"
        else 1
    )
    return sim_spiceinit.default_threads_per_worker(
        min(workers, units), resolved.engine
    )


def settle(
    slice_env: dict[str, Any],
    resolved: _ResolvedSimRequest,
    points: Sequence[CornerPoint],
) -> Launch | None:
    """The slice's :class:`Launch`; ``None`` for an unsliced run. ``points`` are
    the units the slice selected. A slice only runs locally, so
    ``resolved.backend`` is final here."""
    if not slice_env:
        return None
    # The pin of the unsplit run: this slice's own size does not enter it.
    threads = _pin(resolved, resolved.backend, len(resolved.corner_points))
    declared = resolved.ngspice_init_lines
    init = sim_spiceinit.effective_init(
        declared,
        sim_spiceinit.with_thread_pin(declared, threads, resolved.engine),
        engine=resolved.engine,
        offhost=False,
    )
    closure = sim_model_closure.capture(
        resolved, resolved.backend, points, init, fresh=True
    )
    return Launch(threads, sim_slice.ambient_init(init), closure)


def threads_per_worker(
    launch: Launch | None, resolved: _ResolvedSimRequest, backend: str, units: int
) -> int | None:
    """The thread pin of a run that dispatches ``units`` units on ``backend``."""
    return _pin(resolved, backend, units) if launch is None else launch.threads


def model_library_closure(
    launch: Launch | None,
    resolved: _ResolvedSimRequest,
    backend: str,
    points: Sequence[CornerPoint],
    init: dict[str, Any] | None,
    *,
    fresh: bool,
) -> _Closure | None:
    """``environment.model_library_closure``. A slice reports what it observed
    even when it reused rows: its checkpoint matched on the same observation."""
    if launch is not None:
        return launch.closure
    return sim_model_closure.capture(resolved, backend, points, init, fresh=fresh)
