"""Dispatch of ``request.monte_carlo.instances`` for ``klt sim``: the gated
netlist copy every backend runs (issue #2995), and the report-level refusal a
``--dry-run`` carries when the resolved backend would refuse it (issue
#11404).

Split out of :mod:`klayout_tools.sim` deliberately, like
:mod:`klayout_tools.sim_save_diagnostic`: that file sits at its
``file-size-baseline.json`` ceiling, so it keeps only the call site and
re-exports :func:`maybe_gate_instances` as ``sim._maybe_gate_instances``.
:mod:`klayout_tools.sim_mismatch_gate` owns the gating itself.
"""

from __future__ import annotations

import os
from typing import Any

from . import sim_mismatch_closure, sim_mismatch_declarations, sim_mismatch_gate
from .sim_echo_checks import OFFHOST_BACKENDS
from .sim_errors import SimError
from .sim_netlist_includes import IncludeRelocationError
from .sim_subckt_override import scratch_dir


def maybe_gate_instances(
    netlist_path: str,
    mc_spec: dict[str, Any] | None,
    monte_carlo_info: dict[str, Any] | None,
    pdk: str | None,
    *,
    backend: str,
    explicit_points: bool,
    gate_context: tuple[Any, ...] = (),
    roots: tuple[str, ...] = (),
    host_probe: bool = False,
    dry_run: bool = False,
    pdk_root: str | None = None,
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """Apply ``request.monte_carlo.instances`` when present (issue #2995):
    dispatch a gated copy of the netlist in which every instance not selected
    has its local mismatch switched off, by whichever mechanism the PDK family
    uses -- a shadowed model-level ``.param`` inside a generated wrapper
    subcircuit, or ``<param>=0`` on the instance line itself (#5487; see
    :mod:`klayout_tools.sim_mismatch_gate`). Returns ``(netlist_to_dispatch,
    monte_carlo_info, offhost_refusal)`` with the gating report attached as
    ``instance_mismatch``, unchanged when absent; raises :class:`SimError` for
    anything unsupported before dispatch. Flat design includes are spliced
    into the gate input. Retained dependencies follow ngspice's search order
    using the corner's resolved ``pdk_root`` for local includes.

    ``dry_run`` (issue #11404): instance-parameter mode on an off-host
    backend is gated here as a local run gates it -- nothing is forwarded, so
    the limitation does not bite -- and the third element is the report-level
    refusal a real run raises instead (``None`` in every other case)."""
    if mc_spec is None or "instances" not in mc_spec:
        return netlist_path, monte_carlo_info, None
    vary = (monte_carlo_info or {}).get("vary")
    if vary not in ("mismatch", "both"):
        raise SimError(
            "request.monte_carlo.instances requires monte_carlo.vary "
            f"'mismatch' or 'both' (got {vary!r})"
        )
    offhost = backend in OFFHOST_BACKENDS
    try:
        switch, instance_param = sim_mismatch_gate.resolve_gate(
            pdk,
            backend=backend,
            offhost=offhost,
            explicit_points=explicit_points,
            dry_run=dry_run,
        )
        refusal = sim_mismatch_gate.deferred_refusal(
            instance_param, backend=backend, offhost=offhost
        )
        include, exclude = sim_mismatch_gate.validate_instances_spec(
            mc_spec["instances"]
        )
        gated_path = os.path.join(scratch_dir(), "netlist.mismatch-gated.cir")
        text, _files = sim_mismatch_closure.flatten(
            netlist_path,
            deck_files=sim_mismatch_declarations.deck_files(*gate_context),
            roots=roots,
            offhost=offhost and not host_probe and refusal is None,
            destination=gated_path,
            pdk_root=pdk_root,
        )
        declared = sim_mismatch_declarations.collect(
            netlist_path, instance_param, *gate_context
        )
        gated, rows = sim_mismatch_gate.gate_netlist(
            text, include, exclude, switch, instance_param, declared
        )
        with open(gated_path, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write(gated)
    except IncludeRelocationError as exc:
        raise SimError(f"request.monte_carlo.instances: {exc}") from exc
    except (sim_mismatch_gate.GateError, OSError) as exc:
        raise SimError(str(exc)) from exc
    report = {
        # Whichever gate this run used: the `.param`, or the instance parameter.
        "switch": switch or instance_param,
        "include": include,
        "exclude": exclude,
        "instances": rows,
        # All excluded: the run must equal the mismatch-off run (negative control).
        "negative_control": not any(r["randomised"] for r in rows),
    }
    if monte_carlo_info is not None:
        monte_carlo_info = {**monte_carlo_info, "instance_mismatch": report}
    return gated_path, monte_carlo_info, refusal
