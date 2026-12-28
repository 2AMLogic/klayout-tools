"""The ``"yosys-sequential"`` engine of :mod:`klayout_tools.equiv` (Phase 2, #1313).

Register-correspondence sequential equivalence via ``equiv_make`` /
``equiv_simple`` / ``equiv_induct`` / ``equiv_status``, with a bounded-SAT
fallback (stage 2) to extract a confirmable counterexample when stage 1 leaves
cells unproven, and -- before that fallback -- the register-transition
correspondence proof of :mod:`klayout_tools.equiv_transition` (#8185), which
decides a pair whose registers the name-based pairing cannot match. See
:mod:`klayout_tools.equiv`'s own docstring, "Engine: yosys-sequential", for
the full rationale. This module re-exports the replay, report, stage, trace,
and Yosys helpers at their historical import paths.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from ._provenance import yosys_version
from .equiv_artifacts import ProofWorkspace
from .equiv_aux import ProofInputs
from .equiv_counterexample import (  # noqa: F401  (re-exported)
    _write_sequential_stage2_script,
    run_stage2,
)
from .equiv_elaboration import (
    ELABORATION_HASH,
    prepare_mapped_inputs,
    record_checked_elaboration,
)
from .equiv_errors import EquivError
from .equiv_fsm_encoding import FsmEncodingInput
from .equiv_opaque_check import OpaqueStop, opaque_check
from .equiv_opaque_sources import PlanningInputs
from .equiv_pdk import _PdkLiberty
from .equiv_replay import DEFAULT_SIM_BACKEND
from .equiv_replay import diverging_names as diverging_names
from .equiv_replay import (
    run_counterexample_confirmation as run_counterexample_confirmation,
)
from .equiv_report import _build_report as _build_report
from .equiv_reset_start import validate_reset_input
from .equiv_seq_stage1 import (  # noqa: F401  (re-exported)
    _EQUIV_NONE_FOUND_RE,
    _finish_stage1,
    _parse_unproven_equiv_signals,
    _resume_report_from_committed_stage1,
    _run_transition_stage,
    _SequentialReportContext,
    _transition_artifacts,
    _write_equiv_blacklist,
    _write_sequential_stage1_script,
)
from .equiv_seq_trace import (  # noqa: F401  (re-exported)
    _MODULE_END_RE,
    _MODULE_START_RE,
    _PORT_DECL_RE,
    _SEQ_SIM_DISPLAY_RE,
    _SEQ_TIME_HEADER_RE,
    _SIMPLE_IDENT_RE,
    _build_sequential_counterexample,
    _build_sequential_testbench,
    _confirm_sequential_counterexample,
    _parse_module_ports,
    _parse_multicycle_signal_table,
    _parse_sequential_replay_outputs,
    _verilog_ident,
)
from .equiv_stage import (
    EQUIV_ALL_PROVEN_RE,
    load_stage1_for_resume,
    stage1_refinement_diagnostics,
    stage_fingerprint,
    stage_record_path,
    write_partial_stage_record,
)
from .equiv_stage import UNPROVEN_EQUIV_RE as UNPROVEN_EQUIV_RE
from .equiv_yosys import _decode_bin as _decode_bin
from .equiv_yosys import _run_yosys_subprocess, _write_yosys_log
from .equiv_yosys import _side_prep_lines as _side_prep_lines

#: How many times stage 1 may re-run `equiv_make` with a widened
#: `-blacklist` before giving up and falling through to stage 2 (issue
#: #1353's cut-point refinement loop -- see this module's docstring). The
#: real post-route netlists this engine targets converge in a single
#: refinement pass; the cap exists so a pathological design cannot spin, and
#: every pass shares the one `timeout_s` budget regardless.
_MAX_STAGE1_REFINEMENTS = 3


def _new_blacklist_candidates(
    stdout: str,
    netlist_path: str,
    blacklisted: set[str],
    protected: frozenset[str] = frozenset(),
) -> set[str] | None:
    """The next ``equiv_make -blacklist`` widening for stage 1's cut-point
    refinement loop (issue #1353): the names ``equiv_status`` reported
    unproven that are *not* top-level ports and not already blacklisted --
    or ``None`` when the loop must stop: an unparsable netlist (no new
    candidates can be derived) or nothing new to drop (either every
    unproven obligation is a top-level port -- a real output difference,
    stage 2's job -- or refinement has reached its fixpoint).

    ``protected`` (issue #10176) names the mapped state registers of an
    FSM encoding map: dropping one would drop the very correspondence the
    map supplies, so a retry never blacklists them."""

    try:
        ports = _parse_module_ports(netlist_path, "gold")
    except EquivError:
        return None
    candidates = {
        name
        for name in _parse_unproven_equiv_signals(stdout)
        if name.removeprefix("\\") not in ports and name not in protected
    }
    if candidates <= blacklisted:
        return None
    return candidates - blacklisted


def _run_stage1_refinement(
    *,
    script1_path: str,
    log1_path: str,
    blacklist_path: str,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    netlist_path: str,
    induction_depth: int,
    effective_timeout_s: float,
    yosys_binary: str,
    encfile: str | None = None,
    elaborated_path: str | None = None,
    protected: frozenset[str] = frozenset(),
    run_yosys: Callable[..., Any],
) -> tuple[Any, set[str], int, str | None, float]:
    """Stage 1's bounded cut-point refinement loop (issue #1353): each pass
    drops the wrongly-paired *internal* wires the previous pass could not
    prove (never a top-level port) from ``equiv_make``'s matching. Returns
    ``(last_stage1_result, blacklisted, refinements, active_blacklist_path,
    total_elapsed_s)``. Every pass reads the same ``encfile`` and keeps the
    mapped signals in ``protected`` paired (issue #10176)."""
    blacklisted: set[str] = set()
    refinements = 0
    total_elapsed_s = 0.0
    active_blacklist_path: str | None = None
    while True:
        _write_sequential_stage1_script(
            script_path=script1_path,
            gold=gold,
            gate=gate,
            port_map=port_map,
            netlist_path=netlist_path,
            induction_depth=induction_depth,
            blacklist_path=active_blacklist_path,
            encfile=encfile,
            elaborated_path=elaborated_path,
        )

        # Every refinement pass shares the single `timeout_s` budget (the
        # first pass gets all of it, since `total_elapsed_s` is still 0), so
        # the loop can never push stage 1 past the one-stage budget the JSON
        # contract documents.
        stage1 = run_yosys(
            script1_path, effective_timeout_s - total_elapsed_s, yosys_binary
        )
        total_elapsed_s = round(total_elapsed_s + stage1.elapsed_s, 3)
        _write_yosys_log(log1_path, stage1)

        if (
            stage1.timed_out
            or stage1.returncode != 0
            or _EQUIV_NONE_FOUND_RE.search(stage1.stdout)
            or EQUIV_ALL_PROVEN_RE.search(stage1.stdout)
            or refinements >= _MAX_STAGE1_REFINEMENTS
            or effective_timeout_s - total_elapsed_s <= 0
        ):
            break

        candidates = _new_blacklist_candidates(
            stage1.stdout, netlist_path, blacklisted, protected
        )
        if candidates is None:
            break
        blacklisted |= candidates
        _write_equiv_blacklist(blacklist_path, blacklisted)
        active_blacklist_path = blacklist_path
        refinements += 1
    return stage1, blacklisted, refinements, active_blacklist_path, total_elapsed_s


def _run_sequential(
    *,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    workspace: ProofWorkspace,
    effective_timeout_s: float,
    induction_depth: int,
    engine: str,
    sim_backend: str = DEFAULT_SIM_BACKEND,
    resume_block: dict[str, Any] | None = None,
    yosys_binary: str,
    pdk_liberty: _PdkLiberty | None,
    request_doc: dict[str, Any],
    request_dir: str,
    planning_inputs: PlanningInputs | None = None,
    fsm_encoding: FsmEncodingInput | None = None,
    reset: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run or resume the sequential proof with one report context for all stages.

    ``fsm_encoding`` (issue #10176) is the request's resolved FSM encoding
    map, or ``None``: it reaches stage 1 (every refinement pass), stage 2,
    the stage fingerprint and, through the report context, the reset base
    case every ``"equivalent"`` verdict of a map-based run passes.
    ``reset`` (issue #11563) is the request's ``request.reset``: it reaches
    stage 2, the stage fingerprint and the report's echo, and its port is
    checked against the flattened netlist once stage 1 has written it,
    live or resumed."""
    output_dir = str(workspace.path)
    script1_path = os.path.join(output_dir, "equiv_seq_stage1.ys")
    netlist_path = os.path.join(output_dir, "equiv_seq_netlist.v")
    log1_path = os.path.join(output_dir, "equiv_seq_stage1.log")
    blacklist_path = os.path.join(output_dir, "equiv_seq_blacklist.txt")
    record_path = stage_record_path(str(workspace.root), 1)
    encfile = fsm_encoding.stage(output_dir) if fsm_encoding is not None else None

    int_timeout = max(1, round(effective_timeout_s))
    engine_version = yosys_version(yosys_binary)
    started = time.monotonic()
    encoding_digest = fsm_encoding.digest if fsm_encoding else None
    stop: OpaqueStop | None
    if planning_inputs is None:
        inputs = ProofInputs.capture(
            gold, gate, encoding_digest, scratch_dir=output_dir
        )
        run_yosys = inputs.snapshot.runner(_run_yosys_subprocess)
        # The check has a separate budget from mapped elaboration.
        check_started = time.monotonic()
        stop = opaque_check(
            inputs.gold,
            inputs.gate,
            output_dir,
            effective_timeout_s,
            yosys_binary,
            sequential=True,
            private_root=inputs.snapshot.root,
            run_yosys=run_yosys,
        )
        started += time.monotonic() - check_started
        read_gold, read_gate = stop.proof_sides(inputs.gold, inputs.gate)
        inputs = replace(inputs, gold=read_gold, gate=read_gate)
    else:
        inputs = planning_inputs.inputs
        hashes = {**inputs.hashes, **planning_inputs.provenance(request_dir)}
        planning_inputs.check_revision()
        # All cut proof stages consume the private, validated RTLIL.
        inputs = replace(inputs, hashes=hashes, file_states={})
        run_yosys = _run_yosys_subprocess
        stop = planning_inputs.opaque_stop
    report_ctx = _SequentialReportContext(
        inputs=inputs,
        engine=engine,
        engine_version=engine_version,
        yosys_binary=yosys_binary,
        sim_backend=sim_backend,
        gold=gold,
        gate=gate,
        port_map=port_map or None,
        timeout_s=effective_timeout_s,
        induction_depth=induction_depth,
        stage1_script_path=script1_path,
        stage1_log_path=log1_path,
        netlist_path=netlist_path,
        resume=resume_block,
        fsm_encoding=fsm_encoding,
        encfile=encfile,
        output_dir=output_dir,
        run_yosys=run_yosys,
        pdk_liberty=pdk_liberty,
        reset=reset,
    )
    checked_s = stop.elapsed_s if stop else 0.0
    if stop and stop.diagnostics:
        return replace(
            record_checked_elaboration(report_ctx, stop),
            stage1_script_path=stop.script_path,
            stage1_log_path=stop.log_path,
            netlist_path="",
            stage1_completed=False,
        ).build(
            status="inconclusive",
            elapsed_s=stop.elapsed_s,
            counterexample=None,
            diagnostics=stop.diagnostics,
        )
    report_ctx, preparation_elapsed, stopped = prepare_mapped_inputs(
        report_ctx, output_dir, started
    )
    if stopped is not None:
        stopped["elapsed_s"] = round(stopped["elapsed_s"] + checked_s, 3)
        return stopped
    elaboration_hash = report_ctx.inputs.hashes.get(ELABORATION_HASH)
    fingerprint = stage_fingerprint(
        gold=inputs.gold,
        gate=inputs.gate,
        port_map=port_map,
        effective_timeout_s=effective_timeout_s,
        engine=engine,
        engine_version=engine_version,
        induction_depth=induction_depth,
        sim_backend=sim_backend,
        fsm_encoding_digest=fsm_encoding.digest if fsm_encoding else None,
        elaboration_hash=elaboration_hash,
        reset=reset,
        source_hashes=report_ctx.inputs.hashes["source_hashes"],
    )
    stage1_record, resume_diagnostics = load_stage1_for_resume(
        resume_block,
        record_path,
        fingerprint,
        log_path=str(workspace.checkpoint / "equiv_seq_stage1.log"),
        netlist_path=str(workspace.checkpoint / "equiv_seq_netlist.v"),
        # The elaboration hash covers files the sources read themselves.
        sides={"gold": inputs.gold, "gate": inputs.gate}
        if elaboration_hash is None
        else {},
    )

    # Stage 1 refines only internal cut points (#1353).
    blacklisted: set[str] = set()
    refinements = 0
    total_elapsed_s = round(preparation_elapsed + checked_s, 3)
    active_blacklist_path: str | None = None

    if stage1_record is not None:
        # Resume reuse path (issue #2280): reconstruct stage 1 from the
        # committed record. `all_proven` yields the final envelope directly;
        # `unproven_cells` falls through to stage 2 with the restored state.
        workspace.adopt(stage1_record)
        validate_reset_input(netlist_path, reset)
        (
            resumed_report,
            blacklisted,
            refinements,
            active_blacklist_path,
        ) = _resume_report_from_committed_stage1(
            stage1_record,
            report_ctx=report_ctx,
            blacklist_path=blacklist_path,
            resume_diagnostics=resume_diagnostics,
            elapsed_s=total_elapsed_s,
        )
        if resumed_report is not None:
            return resumed_report
    else:
        (
            stage1,
            blacklisted,
            refinements,
            active_blacklist_path,
            total_elapsed_s,
        ) = _run_stage1_refinement(
            script1_path=script1_path,
            log1_path=log1_path,
            blacklist_path=blacklist_path,
            gold=inputs.gold,
            gate=inputs.gate,
            port_map=port_map,
            netlist_path=netlist_path,
            induction_depth=induction_depth,
            effective_timeout_s=effective_timeout_s - preparation_elapsed,
            yosys_binary=yosys_binary,
            encfile=encfile,
            elaborated_path=report_ctx.elaborated_path,
            protected=frozenset(fsm_encoding.encoding.signals if fsm_encoding else ()),
            run_yosys=run_yosys,
        )
        total_elapsed_s = round(total_elapsed_s + preparation_elapsed + checked_s, 3)

        refinement_diagnostics = resume_diagnostics + stage1_refinement_diagnostics(
            refinements, blacklisted
        )

        if stage1.timed_out:
            # Stage 1 never reached a classified outcome, so nothing is
            # committed for a later resume (issue #2280): the on-disk record is
            # (re)written as a `partial: true` marker documenting the failed
            # attempt -- which `load_committed_stage1` can never adopt.
            write_partial_stage_record(
                record_path, fingerprint, reason="process_timeout"
            )
            report_ctx = replace(report_ctx, stage1_completed=False)
            # A timed-out stage supplies no evidence either way, so the pair
            # is exactly where a completed stage 1 with unproven cells left
            # it: the transition proof gets its own full budget (#8204). The
            # marker above is written first and no transition record is
            # committed, so a resumed run still re-runs stage 1.
            diagnostics = refinement_diagnostics + [
                {
                    "severity": "error",
                    "code": "process_timeout",
                    "message": (
                        f"yosys (stage 1: equiv_make/equiv_induct) did not "
                        f"complete within {effective_timeout_s}s (process "
                        "killed) -- stage 1 supplies no evidence of equivalence"
                    ),
                }
            ]
            transition, total_elapsed_s, proven = _run_transition_stage(
                report_ctx=report_ctx,
                diagnostics=diagnostics,
                total_elapsed_s=total_elapsed_s,
                stage1_blacklist_path=active_blacklist_path,
            )
            if proven is not None:
                return proven
            # A bounded stage-2 search requires a completed stage 1.
            return report_ctx.build(
                status="inconclusive",
                elapsed_s=total_elapsed_s,
                counterexample=None,
                diagnostics=diagnostics + [transition.terminal_diagnostic()],
                stage1_blacklist_path=active_blacklist_path,
                transition=transition,
            )

        if stage1.returncode == 0:
            validate_reset_input(netlist_path, reset)
        finished = _finish_stage1(
            stage1,
            report_ctx,
            record_path,
            fingerprint,
            blacklisted,
            refinements,
            active_blacklist_path,
            total_elapsed_s,
            refinement_diagnostics,
            evidence_dir=workspace.reference,
        )
        if finished is not None:
            return finished

    # `refinement_diagnostics` is (re)built here for whichever fall-through
    # path reached this point: a live stage-1 run that left cells unproven,
    # or a resumed run whose committed record said `unproven_cells` (in
    # which case the reconstruction comes from the record's committed
    # blacklist/refinement count, not a Yosys run).
    refinement_diagnostics = resume_diagnostics + stage1_refinement_diagnostics(
        refinements, blacklisted
    )

    # Stage 1 left one or more $equiv cells unproven. Before the bounded
    # search, the register-transition correspondence proof (issue #8185, see
    # `equiv_transition`) tries to decide the pair from its transition
    # relation instead of from wire names: it runs on a resumed `unproven_cells`
    # record exactly as on a live stage-1 outcome, so the resumed envelope
    # re-proves the same netlists and matches the uninterrupted one. Only
    # `proven` ends the run; anything else (unsupported, a found model, a
    # timeout) falls through to stage 2 unchanged.
    transition, total_elapsed_s, proven = _run_transition_stage(
        report_ctx=report_ctx,
        diagnostics=refinement_diagnostics,
        total_elapsed_s=total_elapsed_s,
        stage1_blacklist_path=active_blacklist_path,
    )
    if proven is not None:
        return proven
    refinement_diagnostics = refinement_diagnostics + [transition.diagnostic]

    # Stage 2: a genuinely bounded SAT search for an actual demonstrated
    # counterexample (`equiv_counterexample.run_stage2`). `parse_module_ports`
    # and `confirm_counterexample` are threaded through (like `run_yosys`) so a
    # patch of this module's names is honored there too.
    return run_stage2(
        report_ctx=report_ctx,
        gold=inputs.gold,
        gate=inputs.gate,
        port_map=port_map,
        output_dir=output_dir,
        effective_timeout_s=effective_timeout_s,
        induction_depth=induction_depth,
        int_timeout=int_timeout,
        yosys_binary=yosys_binary,
        sim_backend=sim_backend,
        request_doc=request_doc,
        request_dir=request_dir,
        netlist_path=netlist_path,
        refinement_diagnostics=refinement_diagnostics,
        active_blacklist_path=active_blacklist_path,
        transition=transition,
        total_elapsed_s=total_elapsed_s,
        run_yosys=run_yosys,
        parse_module_ports=_parse_module_ports,
        confirm_counterexample=_confirm_sequential_counterexample,
        encfile=encfile,
        reset=reset,
    )
