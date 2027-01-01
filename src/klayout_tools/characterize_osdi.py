"""``options.osdi_preload`` resolution for ``klt characterize`` (issues #2513, #4911).

Split out of :mod:`klayout_tools.characterize` to keep that module under its
size ceiling.
"""

from __future__ import annotations

from typing import Any

from . import sim, sim_staging
from .sim_osdi_pin import resolve_request_osdi


def resolve_osdi_preload(
    request: dict[str, Any],
    spec: dict[str, Any],
    request_dir: str,
    backend: str | None = None,
) -> tuple[str | dict[str, str], ...]:
    """Resolve ``options.osdi_preload``: OSDI shared libraries the simulation
    must ``pre_osdi`` before the circuit is parsed.

    ngspice can only instantiate a Verilog-A compact model through an OSDI
    shared library, and several open PDKs ship their core devices that way --
    IHP's ``sg13g2`` MOSFETs are PSP103 Verilog-A, compiled to
    ``libs.tech/ngspice/osdi/*.osdi`` by
    ``scripts/fetch-sg13g2-sim-toolchain.sh`` (see ``pdks/README.md``).
    Without the preload every device in the cell's netlist fails with
    ``Unable to find definition of model ...``.

    Delegates to ``klt sim``'s own ``options.osdi_preload`` resolver (issue
    #2513): same shape, same resolution rule, same up-front existence check,
    run before any testbench is written so a bad path is named against *this*
    request. Request-relative paths become absolute so they still resolve
    from the generated ``klt sim`` request's directory.

    Issue #4911: on an off-host backend (``remote``/``batch``) an entry the
    executing host resolves itself -- a literal ``$PDK_ROOT/<rel>`` or a path
    under ``models.pdk_root`` (see :func:`sim_staging.runner_resolved_osdi`)
    -- is neither expanded nor existence-checked here. For ``pdk_relative``
    objects we check file existence here only when staging is enabled.
    Both forms are forwarded unchanged in preload order.
    """
    from .characterize import CharacterizeError

    offhost = (backend or request.get("backend")) in sim.OFFHOST_BACKENDS
    sim_request = {"models": request.get("models"), "options": spec}
    skip: dict[int, str] = {}
    try:
        # Inside the `try`: for a `pdk_relative` entry this reads
        # `options.stage_model_inputs`, and refuses a non-boolean (#12538).
        if offhost:
            skip = sim_staging.runner_resolved_osdi(sim_request, request_dir)
        resolved = resolve_request_osdi(sim_request, request_dir, frozenset(skip))
    except sim.SimError as exc:
        raise CharacterizeError(str(exc)) from exc
    if not offhost:
        return resolved

    # Only rebase strings. Turning a validated pdk_relative object into a
    # path under models.pdk_root tells the stager to use the runner's copy.
    forwarded = list(spec.get("osdi_preload") or ())
    resolved_indices = (i for i in range(len(forwarded)) if i not in skip)
    for index, path in zip(resolved_indices, resolved, strict=True):
        if isinstance(forwarded[index], str):
            forwarded[index] = path
    return tuple(forwarded)
