"""The resume fingerprint of a prepared ``klt sim`` request. A run and
``--find-completed`` (issue #12097) both take it from here, so a job's content
identity is computed one way only."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from . import sim_batch_pdk, sim_derive, sim_provenance
from .sim_batch_content_identity import unkeyed_legacy_models
from .sim_batch_netlist import BatchNetlist, capture_digests
from .sim_checkpoint import resume_fingerprint
from .sim_echo_checks import OFFHOST_BACKENDS

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim import _ResolvedSimRequest
    from .sim_corner_point import CornerPoint
    from .sim_environment_report import NetlistDigests


def run_fingerprint(
    resolved: _ResolvedSimRequest,
    corner_points: list[CornerPoint],
    slice_key: dict[str, Any] | None = None,
) -> tuple[Callable[[], str], NetlistDigests, NetlistDigests, str | None]:
    """``(resume fingerprint, dispatch netlist digests, report netlist digests,
    deck PDK-root pin)`` of a prepared request over ``corner_points``.
    ``slice_key`` pins a unit slice to its full request (issue #12425)."""
    request = resolved.request
    fingerprint_inputs: dict[str, Any] = {
        "pdk_requirement": sim_batch_pdk.checkpoint_requirement(request),
        "netlist_path": resolved.dispatch_netlist_path,
        "models_lib": resolved.models_lib,
        "analysis": resolved.analysis,
        "measurements_spec": sim_derive.per_corner_measurements(
            resolved.measurements_spec
        ),
        "corner_points": corner_points,
        "timeout_s": resolved.timeout_s,
        "engine": resolved.engine,
        "osdi_preload": resolved.osdi_preload,
        "corner_section_libs": resolved.corner_section_libs,
        "save_mode": resolved.save_mode,
        "save_vectors": resolved.save_vectors,
        "complex_vectors": resolved.complex_vectors,
        "ngspice_options": resolved.ngspice_options,
        "ngspice_init": resolved.ngspice_init_lines,
        "transient_noise_seed": resolved.transient_noise_seed,
        "stimulus_lines": resolved.stimulus_lines,
        "terminal_voltage": resolved.terminal_voltage,
        "report_terminals": resolved.report_terminals,
        "unit_slice": slice_key,
    }
    # Ship the gated closure and cite the original request (#10175).
    netlist_digests, report_netlist_digests = capture_digests(
        request,
        resolved.netlist_path,
        resolved.dispatch_netlist_path,
        backend=resolved.backend,
        repo_root=resolved.repo_root,
    )
    pdk_pin = sim_provenance.deck_pdk_root(resolved.provenance_pdk, resolved.engine)
    snapshot = netlist_digests if isinstance(netlist_digests, BatchNetlist) else None
    fingerprint = resume_fingerprint(
        request,
        fingerprint_inputs,
        local=resolved.backend not in OFFHOST_BACKENDS,
        snapshot=snapshot,
        legacy_model_inputs=partial(unkeyed_legacy_models, resolved, snapshot),
        pdk_root=pdk_pin,
    )
    return fingerprint, netlist_digests, report_netlist_digests, pdk_pin
