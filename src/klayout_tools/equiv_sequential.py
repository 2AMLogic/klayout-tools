"""The ``"yosys-sequential"`` engine of :mod:`klayout_tools.equiv` (Phase 2, #1313).

Register-correspondence sequential equivalence via ``equiv_make`` /
``equiv_simple`` / ``equiv_induct`` / ``equiv_status``, with a bounded-SAT
fallback (stage 2) to extract a confirmable counterexample when stage 1 leaves
cells unproven, and -- before that fallback -- the register-transition
correspondence proof of :mod:`klayout_tools.equiv_transition` (#8185), which
decides a pair whose registers the name-based pairing cannot match. See
:mod:`klayout_tools.equiv`'s own docstring, "Engine: yosys-sequential", for
the full rationale. Split out of ``equiv.py`` (#3694);
behaviour and JSON output are unchanged. The replay and stage-record helpers
live in ``equiv_replay.py`` / ``equiv_stage.py`` (#4032); the shared Yosys
runner and report helpers live in the leaf modules ``equiv_yosys.py`` /
``equiv_report.py`` (#8630), so this module never imports ``equiv.py``. The
stage-1 and stage-2 trace helpers live in the leaf modules
``equiv_seq_stage1.py`` / ``equiv_seq_trace.py`` (#8734) and are re-exported
here, so ``equiv_counterexample.py`` no longer imports this module.
"""

from __future__ import annotations

import os
import re
from typing import Any

from ._provenance import yosys_version
from ._yosys_error_messages import yosys_error_message
from .equiv_counterexample import (  # noqa: F401  (re-exported)
    _write_sequential_stage2_script,
    run_stage2,
)
from .equiv_errors import EquivError
from .equiv_replay import DEFAULT_SIM_BACKEND
from .equiv_seq_stage1 import (  # noqa: F401  (re-exported)
    _parse_unproven_equiv_signals,
    _resume_report_from_committed_stage1,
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
    STAGE1_ALL_PROVEN,
    STAGE1_UNPROVEN_CELLS,
    load_stage1_for_resume,
    stage1_refinement_diagnostics,
    stage_fingerprint,
    stage_record_path,
    write_partial_stage_record,
    write_stage_record,
)
from .equiv_transition import TransitionOutcome, run_transition_check
from .equiv_yosys import _run_yosys_subprocess, _write_yosys_log

#: `equiv_make`'s own degenerate-case line: zero `$equiv` cells were even
#: created (no matching gold/gate wire names found at all) -- a request-
#: shape problem (missing/wrong `port_map`, or gold/gate share no register
#: names), not a real proof outcome. Reported as an `EquivError`, not a
#: (misleading) `"inconclusive"` verdict.
_EQUIV_NONE_FOUND_RE = re.compile(r"No \$equiv cells found in")

#: How many times stage 1 may re-run `equiv_make` with a widened
#: `-blacklist` before giving up and falling through to stage 2 (issue
#: #1353's cut-point refinement loop -- see this module's docstring). The
#: real post-route netlists this engine targets converge in a single
#: refinement pass; the cap exists so a pathological design cannot spin, and
#: every pass shares the one `timeout_s` budget regardless.
_MAX_STAGE1_REFINEMENTS = 3


def _new_blacklist_candidates(
    stdout: str, netlist_path: str, blacklisted: set[str]
) -> set[str] | None:
    """The next ``equiv_make -blacklist`` widening for stage 1's cut-point
    refinement loop (issue #1353): the names ``equiv_status`` reported
    unproven that are *not* top-level ports and not already blacklisted --
    or ``None`` when the loop must stop: an unparsable netlist (no new
    candidates can be derived) or nothing new to drop (either every
    unproven obligation is a top-level port -- a real output difference,
    stage 2's job -- or refinement has reached its fixpoint)."""
    try:
        ports = _parse_module_ports(netlist_path, "gold")
    except EquivError:
        return None
    candidates = {
        name for name in _parse_unproven_equiv_signals(stdout) if name not in ports
    }
    if candidates <= blacklisted:
        return None
    return candidates - blacklisted


def _run_transition_stage(
    *,
    report_ctx: _SequentialReportContext,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    output_dir: str,
    effective_timeout_s: float,
    yosys_binary: str,
    diagnostics: list[dict[str, str]],
    total_elapsed_s: float,
    stage1_blacklist_path: str | None,
) -> tuple[TransitionOutcome, float, dict[str, Any] | None]:
    """Run the transition proof with its full budget and add its elapsed time.
    Only a proof produces a final report. Each caller handles the fallback
    according to whether stage 1 completed or timed out.
    """

    transition = run_transition_check(
        gold=gold,
        gate=gate,
        port_map=port_map,
        output_dir=output_dir,
        timeout_s=effective_timeout_s,
        yosys_binary=yosys_binary,
        run_yosys=_run_yosys_subprocess,
    )
    total_elapsed_s = round(total_elapsed_s + transition.elapsed_s, 3)
    if transition.status != "proven":
        return transition, total_elapsed_s, None
    return (
        transition,
        total_elapsed_s,
        report_ctx.build(
            status="equivalent",
            elapsed_s=total_elapsed_s,
            counterexample=None,
            diagnostics=diagnostics + [transition.diagnostic],
            stage1_blacklist_path=stage1_blacklist_path,
            transition=transition,
        ),
    )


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
) -> tuple[Any, set[str], int, str | None, float]:
    """Stage 1's bounded cut-point refinement loop (issue #1353): each pass
    drops the wrongly-paired *internal* wires the previous pass could not
    prove (never a top-level port) from ``equiv_make``'s matching. Returns
    ``(last_stage1_result, blacklisted, refinements, active_blacklist_path,
    total_elapsed_s)``."""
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
        )

        # Every refinement pass shares the single `timeout_s` budget (the
        # first pass gets all of it, since `total_elapsed_s` is still 0), so
        # the loop can never push stage 1 past the one-stage budget the JSON
        # contract documents.
        stage1 = _run_yosys_subprocess(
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

        candidates = _new_blacklist_candidates(stage1.stdout, netlist_path, blacklisted)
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
    output_dir: str,
    effective_timeout_s: float,
    induction_depth: int,
    engine: str,
    sim_backend: str = DEFAULT_SIM_BACKEND,
    resume_block: dict[str, Any] | None = None,
    yosys_binary: str,
    request_doc: dict[str, Any],
    request_dir: str,
) -> dict[str, Any]:
    """The ``"yosys-sequential"`` engine's own top-level driver, called from
    ``run_equiv`` once ``gold``/``gate``/``port_map``/``output_dir`` are
    already resolved -- see this module's docstring, "Engine:
    yosys-sequential" section, for the two-stage rationale, and
    "Resumable runs" (issue #2280) for the ``resume`` contract: a
    fingerprint-matched, log-corroborated ``stage1.commit.json`` skips
    stage 1 (an ``all_proven`` record yields the final ``"equivalent"``
    envelope directly; an ``unproven_cells`` record re-enters at stage 2),
    and every other case re-runs stage 1, committing its own record for
    the next resume."""
    script1_path = os.path.join(output_dir, "equiv_seq_stage1.ys")
    netlist_path = os.path.join(output_dir, "equiv_seq_netlist.v")
    log1_path = os.path.join(output_dir, "equiv_seq_stage1.log")
    blacklist_path = os.path.join(output_dir, "equiv_seq_blacklist.txt")
    record_path = stage_record_path(output_dir, 1)

    int_timeout = max(1, round(effective_timeout_s))
    engine_version = yosys_version(yosys_binary)
    report_ctx = _SequentialReportContext(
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
    )
    fingerprint = stage_fingerprint(
        gold=gold,
        gate=gate,
        port_map=port_map,
        effective_timeout_s=effective_timeout_s,
        engine=engine,
        induction_depth=induction_depth,
        sim_backend=sim_backend,
    )

    # `resumed_stage` is upgraded to 1 inside
    # `_resume_report_from_committed_stage1` iff a committed record was
    # actually adopted; a discarded record keeps it at 0, with the
    # `resume_stage_record_discarded` warning explaining why. The loader
    # only runs when `resume_block` is not None, so a default run neither
    # reads nor writes stage records.
    stage1_record, resume_diagnostics = load_stage1_for_resume(
        resume_block,
        record_path,
        fingerprint,
        log_path=log1_path,
        netlist_path=netlist_path,
    )

    # Stage 1, run as a bounded cut-point refinement loop: each pass drops
    # the wrongly-paired *internal* wires the previous pass could not prove
    # (never a top-level port) from `equiv_make`'s matching, so their false
    # cut points stop poisoning every downstream proof. See this module's
    # docstring, "Stage 1 cut-point refinement" (issue #1353).
    blacklisted: set[str] = set()
    refinements = 0
    total_elapsed_s = 0.0
    active_blacklist_path: str | None = None

    if stage1_record is not None:
        # Resume reuse path (issue #2280): reconstruct stage 1's outcome
        # from the committed record. An `all_proven` record yields the
        # final envelope directly; an `unproven_cells` record falls
        # through to stage 2 with the reconstructed state.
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
            gold=gold,
            gate=gate,
            port_map=port_map,
            netlist_path=netlist_path,
            induction_depth=induction_depth,
            effective_timeout_s=effective_timeout_s,
            yosys_binary=yosys_binary,
        )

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
                gold=gold,
                gate=gate,
                port_map=port_map,
                output_dir=output_dir,
                effective_timeout_s=effective_timeout_s,
                yosys_binary=yosys_binary,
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

        if stage1.returncode != 0:
            # No `select -assert-none` sequential-cell guard exists in this
            # engine's own script (unlike the combinational engine's -- this
            # engine exists specifically *for* sequential designs), so a
            # nonzero return here is always a genuine elaboration/build error,
            # never the combinational engine's own scope-rejection shape.
            write_partial_stage_record(record_path, fingerprint, reason="yosys_error")
            message = yosys_error_message(
                stage1.stdout, stage1.stderr, stage1.returncode
            )
            raise EquivError(message)

        if _EQUIV_NONE_FOUND_RE.search(stage1.stdout):
            write_partial_stage_record(
                record_path, fingerprint, reason="no_equiv_cells"
            )
            raise EquivError(
                "yosys-sequential engine found no matching gold/gate signals to "
                "compare (equiv_make only matches identically-named wires) -- "
                "check that gold/gate share port and register names, or supply "
                "request.port_map"
            )

        # Stage 1 reached a classified outcome -- commit it (issue #2280) so a
        # later `--resume` run of this same request can re-enter from here
        # instead of re-running the (potentially multi-pass, minutes-long)
        # induction proof. Atomic write; `partial` forced false; see the
        # "Resumable runs" module-docstring section.
        stage1_all_proven = bool(EQUIV_ALL_PROVEN_RE.search(stage1.stdout))
        write_stage_record(
            record_path,
            {
                "stage": 1,
                "fingerprint": fingerprint,
                "classification": (
                    STAGE1_ALL_PROVEN if stage1_all_proven else STAGE1_UNPROVEN_CELLS
                ),
                "blacklist": sorted(blacklisted),
                "refinements": refinements,
            },
        )

        if stage1_all_proven:
            return report_ctx.build(
                status="equivalent",
                elapsed_s=total_elapsed_s,
                counterexample=None,
                diagnostics=refinement_diagnostics,
                stage1_blacklist_path=active_blacklist_path,
            )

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
        gold=gold,
        gate=gate,
        port_map=port_map,
        output_dir=output_dir,
        effective_timeout_s=effective_timeout_s,
        yosys_binary=yosys_binary,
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
        gold=gold,
        gate=gate,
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
        run_yosys=_run_yosys_subprocess,
        parse_module_ports=_parse_module_ports,
        confirm_counterexample=_confirm_sequential_counterexample,
    )
