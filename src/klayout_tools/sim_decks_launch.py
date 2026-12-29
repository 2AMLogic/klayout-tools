"""The ngspice thread pin of a deck run and the init klt generates for it
(issue #9908).

The corner path pins each ngspice worker's OpenMP team (issue #3619):
``OMP_NUM_THREADS`` alone did not stop the oversubscription on the batch
fleet, ``set num_threads=1`` in the run directory's ``.spiceinit`` did. The
deck path wrote no pin unless the caller supplied one in
``options.ngspice_init``, so a deck list on the fleet ran one default OpenMP
team per worker -- measured at a 300 s per-unit budget against 64-147 s
pinned, on the same decks and instance type.

:func:`resolve` settles the pin where the units run: an explicit
``options.threads_per_worker`` always wins, a single deck included;
otherwise units that would share the host -- the pool resolved on it, host
and memory caps included, runs more than one of this job's or shard's
pending units at once -- run single-threaded. A lone worker also gets a pin
when the executing host's one-minute load exceeds its logical CPU count.
The pin is the first generated line, so anything the
caller supplies overrides it later: ``options.ngspice_init`` lines next, a
``.spiceinit`` the unit stages itself after those
(:func:`sim_spiceinit.write_deck_spiceinit`), the netlist's ``.control``
last. Two caller-supplied inits are the one combination refused
(:func:`refuse_staged_spiceinit`).

The launch record (:attr:`Launch.environment`) has a corner report's
shapes: ``threads_per_worker`` and ``ngspice_init`` describe the launch
configuration, never what a later command left in effect. A batch job's
worker also writes it into its pool record before its first unit
(:func:`sim_decks_pool_width.record_pool`, issue #11552), so a job killed
before it publishes a report still says how it pinned its units. A generated
init replaces the executing host's ``~/.spiceinit`` as a corner's does. The
same stderr warning (:func:`sim_spiceinit.warn`) is emitted when there
are pending decks and an ambient file to displace (issue #9950).
``ngspice_init`` is ``None`` when there are no generated init lines.

Imports :mod:`sim_spiceinit` and :mod:`sim_errors` at load time;
:mod:`sim_decks` imports this module at load time.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from .sim_errors import SimError
from .sim_spiceinit import (
    default_threads_per_worker,
    effective_init,
    warn,
    with_thread_pin,
)


class Launch(NamedTuple):
    """What a deck run executing here launches every pending unit with:
    ``init``, the lines of the ``.spiceinit`` klt generates (empty when it
    generates none), and ``environment``, the launch record to merge into
    the executing report's ``environment``."""

    init: tuple[str, ...]
    environment: dict[str, Any]


def resolve(
    explicit: int | None, workers: int, units: int, declared: tuple[str, ...]
) -> Launch:
    """The launch of a deck run on this host (issue #9908). ``explicit`` is
    the request's validated ``options.threads_per_worker``, ``workers`` the
    pool the deck path resolved here (:func:`sim_memory_cap
    .resolve_deck_pool`) and ``units`` the pending units it has to run;
    ``declared`` is the validated ``options.ngspice_init``. See the module
    docstring for the rule."""
    threads_per_worker = explicit
    if threads_per_worker is None:
        threads_per_worker = default_threads_per_worker(min(workers, units), "ngspice")
    init = with_thread_pin(declared, threads_per_worker, "ngspice")
    environment: dict[str, Any] = {}
    if threads_per_worker is not None:
        environment["threads_per_worker"] = threads_per_worker
    # ``None`` when klt generated no init: what ngspice then read -- a unit's
    # own staged file, the host's ``~/.spiceinit`` -- is not observed.
    environment["ngspice_init"] = (
        effective_init(declared, init, engine="ngspice", offhost=False)
        if init
        else None
    )
    # Only pending units write an init file that can displace this host's
    # ambient file.
    if units > 0:
        warn(environment["ngspice_init"])
    return Launch(init, environment)


def refuse_staged_spiceinit(units: list[dict[str, Any]]) -> None:
    """Refuse a unit that stages its own ``.spiceinit`` while
    ``options.ngspice_init`` is set (issue #5738): the runner materializes
    the option at exactly ``<unit_dir>/.spiceinit``, and a staged deck,
    input, or include landing on that same name would be silently
    overwritten -- letting either side win silently is that issue's own
    defect class, so the combination is rejected by name instead (the
    ``sim_decks._reject_corner_only_fields`` reasoning). Two caller-supplied
    inits are ambiguous; klt's own thread pin is not one of them: a staged
    ``.spiceinit`` meets the pin composed, never refused (issue #9908)."""
    for unit in units:
        staged = (
            unit["deck"]["name"],
            *(item["name"] for item in unit["inputs"]),
            *(item["name"] for item in unit["includes"]),
        )
        if ".spiceinit" in staged:
            raise SimError(
                f"deck unit {unit['id']!r} stages a file named '.spiceinit' "
                "while options.ngspice_init is set -- both write the same "
                "file in the unit's directory; remove the staged file or "
                "the option"
            )
