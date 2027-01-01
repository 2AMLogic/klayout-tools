"""Stage-1 script and blacklist writers, unproven-signal parsing, report
context, transition and reset drivers, and resume reconstruction (#8734).
Names are re-exported from :mod:`klayout_tools.equiv_sequential`."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from ._yosys_script import yosys_path_token
from .equiv_aux import ProofInputs
from .equiv_coverage import committed_stage1_coverage
from .equiv_elaboration import paired_design_lines, stage1_failure_report
from .equiv_errors import EquivError
from .equiv_fsm_clock import clocked_model_lines, pair_export_lines
from .equiv_fsm_encoding import FsmEncodingInput, _equiv_make_options, yosys_signal_name
from .equiv_fsm_reset import run_reset_check
from .equiv_pdk import _PdkLiberty
from .equiv_report import _build_report
from .equiv_reset_start import validate_reset_input, with_reset_echo
from .equiv_stage import (
    EQUIV_ALL_PROVEN_RE,
    STAGE1_ALL_PROVEN,
    STAGE1_UNPROVEN_CELLS,
    UNPROVEN_EQUIV_RE,
    stage1_refinement_diagnostics,
    write_partial_stage_record,
    write_stage_record,
)
from .equiv_transition import TransitionOutcome, run_transition_check
from .equiv_transition_fsm import prepare_start, recoder_for
from .equiv_transition_register_map import with_register_map_echo
from .equiv_yosys import _run_yosys_subprocess, _YosysRunResult

#: `equiv_make`'s own degenerate-case line: zero `$equiv` cells were even
#: created (no matching gold/gate wire names found at all) -- a request-
#: shape problem (missing/wrong `port_map`, or gold/gate share no register
#: names), not a real proof outcome. Reported as an `EquivError`, not a
#: (misleading) `"inconclusive"` verdict.
_EQUIV_NONE_FOUND_RE = re.compile(r"No \$equiv cells found in")


def _write_sequential_stage1_script(
    *,
    script_path: str,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    netlist_path: str,
    induction_depth: int,
    blacklist_path: str | None = None,
    encfile: str | None = None,
    elaborated_path: str | None = None,
) -> None:
    """Generate stage 1's ``.ys`` script: the named register-correspondence
    technique (``equiv_make``/``equiv_simple``/``equiv_induct``/
    ``equiv_status``) -- see this module's docstring "Engine:
    yosys-sequential" section for the full recipe rationale.

    ``blacklist_path``, when given, is passed to ``equiv_make -blacklist``:
    the wire names listed in that file are not paired, so no ``$equiv``
    cell -- and so no cut point -- is created for them. It is written by
    stage 1's own cut-point refinement loop (:func:`_run_sequential`, issue
    #1353) and never contains a top-level port; see this module's docstring,
    "Stage 1 cut-point refinement", for why removing cut points is sound.

    ``encfile`` (issue #10176) is an FSM encoding map, passed to ``equiv_make
    -encfile`` so a state register synthesis re-encoded is paired with the
    RTL's through its recoding. The map's decoder turns a gate state that is
    not one of the mapped codes (two bits set, or none) into an undefined
    value, and without undef modelling the solver may resolve that to a
    valid code -- evaluating the gate's own logic on a state it is not in
    and proving a wrong netlist. So with a map, and only then, both proof
    passes run with ``-undef``, on a model in which an undefined clock
    leaves its flip-flop undefined (:mod:`klayout_tools.equiv_fsm_clock`).

    Also writes ``netlist_path`` (the plain, flattened, still-really-clocked
    gold/gate netlist, *before* ``equiv_make``/``clk2fflogic`` run) --
    reused both by :func:`_parse_module_ports` (to discover the shared
    gold/gate port list) and by the stage-2 counterexample-confirmation
    testbench (:func:`_confirm_sequential_counterexample`), the same
    "write the netlist once, reuse it for confirmation" convention
    :func:`_write_script` already uses for the combinational engine.
    """
    lines = paired_design_lines(gold, gate, port_map, elaborated_path)
    lines += pair_export_lines(netlist_path, encfile)
    lines.append(f"write_verilog -noattr {yosys_path_token(netlist_path)}")
    options = _equiv_make_options(blacklist_path, encfile)
    lines.append(f"equiv_make{options} gold gate equiv")
    lines.append("hierarchy -top equiv")
    # `clk2fflogic` (not `async2sync`) handles single- and multi-clock, sync-
    # and async-reset designs uniformly via Yosys's formal `$ff` model.
    lines += clocked_model_lines(encfile)
    undef = " -undef" if encfile else ""
    lines.append(f"equiv_simple{undef}")
    lines.append(f"equiv_induct{undef} -seq {induction_depth}")
    lines.append("equiv_status")

    try:
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise EquivError(
            f"could not write equiv script '{script_path}': {exc}"
        ) from exc


def _parse_unproven_equiv_signals(stdout: str) -> set[str]:
    """Extract the *original* wire names behind ``equiv_status``'s own
    ``Unproven $equiv ...: \\foo_gold \\foo_gate`` report lines -- the input
    to stage 1's cut-point refinement loop (:func:`_run_sequential`, issue
    #1353).

    ``equiv_make`` renames each side's copy of a paired wire by appending
    ``_gold``/``_gate``, so the name to feed back to ``equiv_make
    -blacklist`` is the reported signal with that suffix stripped. Keep
    escapes that distinguish RTLIL identifiers such as ``\\0sig``.
    Bit-select tokens (``[3]``) and the
    synthetic ``$auto$...`` names Yosys generates for its own internal cells
    carry no such suffix and are ignored: only real, named wires can be
    blacklisted by name, and it is exactly the real, named wires a P&R tool
    renames or repurposes.
    """
    names: set[str] = set()
    for match in UNPROVEN_EQUIV_RE.finditer(stdout):
        for token in match.group(1).split():
            token = yosys_signal_name(token)
            for suffix in ("_gold", "_gate"):
                if token.endswith(suffix):
                    base = token[: -len(suffix)]
                    if base:
                        names.add(base)
                    break
    return names


def _write_equiv_blacklist(path: str, names: set[str]) -> None:
    """Write ``names``, one per line, as an ``equiv_make -blacklist`` file."""
    try:
        with open(path, "w", encoding="utf-8") as handle:
            for name in sorted(names):
                handle.write(f"{name}\n")
    except OSError as exc:
        raise EquivError(f"could not write equiv blacklist '{path}': {exc}") from exc


def _run_transition_stage(
    *,
    report_ctx: _SequentialReportContext,
    diagnostics: list[dict[str, str]],
    total_elapsed_s: float,
    stage1_blacklist_path: str | None,
    before_stage1: bool = False,
) -> tuple[TransitionOutcome, float, dict[str, Any] | None]:
    """Run the check once per attempt, charging only a fresh run."""
    if before_stage1:
        report_ctx = replace(
            report_ctx, stage1_script_path=None, stage1_completed=False
        )
    transition, total_elapsed_s = report_ctx.transition_result(
        total_elapsed_s, reset=report_ctx.reset if before_stage1 else None
    )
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


@dataclass(frozen=True)
class _SequentialReportContext:
    """Shared inputs, evidence paths and verdict checks for fresh and resumed runs.

    Stage-1 coverage comes only from a completed or adopted refinement
    pass. A skipped stage has no script or log. A mapped verdict also
    needs its reset base case. A cut requires a transition proof from
    corresponding initial states, even if stage 1 discharged every cell.
    """

    engine: str
    engine_version: str | None
    yosys_binary: str | None
    sim_backend: str
    gold: dict[str, Any]
    gate: dict[str, Any]
    port_map: dict[str, str] | None
    timeout_s: float
    induction_depth: int
    stage1_script_path: str | None
    stage1_log_path: str
    netlist_path: str
    resume: dict[str, Any] | None
    pdk_liberty: _PdkLiberty | None
    inputs: ProofInputs
    fsm_encoding: FsmEncodingInput | None = None
    encfile: str | None = None
    output_dir: str | None = None
    run_yosys: Callable[..., Any] = _run_yosys_subprocess
    elaborated_path: str | None = None
    stored_path: str | None = None
    stage1_completed: bool = True
    reset: dict[str, Any] | None = None
    register_map: dict[str, str] | None = None
    #: A re-encoded proof's ``TransitionOutcome.named_design``, and whether a
    #: mapped register has no net of its name, which only that design supplies.
    named_design: tuple[str, int] | None = None
    unnamed_state: bool = False

    # A non-proven check tried before stage 1; later stages reuse its evidence.
    early_transition: TransitionOutcome | None = None

    def transition_result(
        self, elapsed_s: float, *, reset: dict[str, Any] | None = None
    ) -> tuple[TransitionOutcome, float]:
        """Reuse this attempt's early result or charge one fresh check."""
        if self.early_transition is not None:
            return self.early_transition, elapsed_s
        transition = run_transition_check(
            gold=self.inputs.gold,
            gate=self.inputs.gate,
            port_map=self.port_map or {},
            output_dir=self.output_dir or ".",
            timeout_s=self.timeout_s,
            yosys_binary=self.yosys_binary or "yosys",
            run_yosys=self.run_yosys,
            elaborated_path=self.elaborated_path,
            stored_path=self.stored_path,
            reset=reset,
            register_map=self.register_map,
            recoder=recoder_for(
                self.fsm_encoding, self.register_map, self.output_dir or "."
            ),
        )
        return transition, round(elapsed_s + transition.elapsed_s, 3)

    def build(
        self,
        *,
        status: str,
        elapsed_s: float,
        counterexample: dict[str, Any] | None,
        diagnostics: list[dict[str, str]],
        stage2_script_path: str | None = None,
        stage2_log_path: str | None = None,
        stage1_blacklist_path: str | None = None,
        transition: TransitionOutcome | None = None,
    ) -> dict[str, Any]:
        if (
            status == "equivalent"
            and self.gold.get("opaque_cut")
            and transition is None
        ):
            # equiv_induct proves a step under prior agreement. A macro can
            # sample a differing input before that agreement first holds.
            transition, elapsed_s = self.transition_result(elapsed_s)
            if transition.status != "proven":
                status = "inconclusive"
                diagnostics = diagnostics + [
                    {
                        **transition.diagnostic,
                        "message": "Could not prove the cut from corresponding "
                        f"initial states: {transition.block['reason']}",
                    }
                ]
        elif transition is None and self.early_transition is not None:
            transition = self.early_transition
            diagnostics = diagnostics + [
                {
                    **transition.diagnostic,
                    "message": "Register-transition check before stage 1: "
                    f"{transition.block['reason']}",
                }
            ]
        reset = None
        if status == "equivalent" and self.fsm_encoding is not None:
            # An unnamed state register is paired by its proof (#12355).
            start, transition, elapsed_s, diagnostics = prepare_start(
                self, transition, elapsed_s, diagnostics
            )
            reset = run_reset_check(start, stage1_blacklist_path)
            elapsed_s = round(elapsed_s + reset.elapsed_s, 3)
            if reset.status in ("failed", "inconclusive"):
                status = "inconclusive"
            if reset.diagnostic is not None:
                diagnostics = diagnostics + [reset.diagnostic]
        reset_artifacts = {} if reset is None else _present(reset.artifacts)
        report = _build_report(
            resume=self.resume,
            pdk_liberty=self.pdk_liberty,
            engine=self.engine,
            engine_version=self.engine_version,
            yosys_binary=self.yosys_binary,
            sim_backend=self.sim_backend,
            status=status,
            gold=self.gold,
            gate=self.gate,
            port_map=self.port_map,
            timeout_s=self.timeout_s,
            elapsed_s=elapsed_s,
            induction_depth=self.induction_depth,
            counterexample=counterexample,
            diagnostics=self.inputs.restore_diagnostics(diagnostics),
            script_path=self.stage1_script_path,
            netlist_path=self.netlist_path,
            log_path=self.stage1_log_path,
            extra_artifacts={
                "stage2_script_path": stage2_script_path,
                "stage2_log_path": (
                    stage2_log_path
                    if stage2_log_path is not None and os.path.isfile(stage2_log_path)
                    else None
                ),
                "stage1_blacklist_path": (
                    stage1_blacklist_path
                    if stage1_blacklist_path is not None
                    and os.path.isfile(stage1_blacklist_path)
                    else None
                ),
                **_transition_artifacts(transition),
                **reset_artifacts,
            },
            stage_coverage=committed_stage1_coverage(
                self.stage1_log_path if self.stage1_completed else None,
                stage1_blacklist_path,
                self.netlist_path,
                transition,
            ),
            input_hashes=self.inputs.verified_hashes(),
        )
        # `transition_check` follows `diagnostics`, the verdict-shaped block
        # it explains, and precedes `coverage`, which describes stage 1's
        # proof. The combinational engine never carries it: placed here.
        keys = list(report)
        at = keys.index("coverage")
        items: list[tuple[str, Any]] = [(key, report[key]) for key in keys[:at]]
        items.append(
            ("transition_check", transition.block if transition is not None else None)
        )
        items += [(key, report[key]) for key in keys[at:]]
        if self.fsm_encoding is not None:
            # Issue #10176: a map-based run echoes the map beside the
            # request's other inputs and reports the base case last; a
            # request without one is byte-identical to before.
            at = [key for key, _ in items].index("port_map") + 1
            items.insert(at, ("fsm_encoding", self.fsm_encoding.path))
            items.append(("reset_check", reset.block if reset is not None else None))
        echoed = with_register_map_echo(dict(items), self.register_map)
        return with_reset_echo(echoed, self.reset)


def _finish_stage1(
    stage1: _YosysRunResult,
    report_ctx: _SequentialReportContext,
    record_path: str,
    fingerprint: str,
    blacklisted: set[str],
    refinements: int,
    active_blacklist_path: str | None,
    total_elapsed_s: float,
    refinement_diagnostics: list[dict[str, str]],
    *,
    evidence_dir: str,
) -> dict[str, Any] | None:
    """Commit a completed stage for resume and report a terminal outcome."""
    if stage1.returncode != 0:
        write_partial_stage_record(record_path, fingerprint, reason="yosys_error")
        return stage1_failure_report(
            report_ctx,
            stage1,
            elapsed_s=total_elapsed_s,
            diagnostics=refinement_diagnostics,
            blacklist_path=active_blacklist_path,
        )

    validate_reset_input(report_ctx.netlist_path, report_ctx.reset)
    if _EQUIV_NONE_FOUND_RE.search(stage1.stdout):
        write_partial_stage_record(record_path, fingerprint, reason="no_equiv_cells")
        raise EquivError(
            "yosys-sequential engine found no matching gold/gate signals to "
            "compare (equiv_make only matches identically-named wires) -- "
            "check that gold/gate share port and register names, or supply "
            "request.port_map"
        )

    # After an interruption a retry can use this checkpoint before any
    # report has been built. Verify the pinned inputs before publishing it.
    report_ctx.inputs.verified_hashes()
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
            "evidence_dir": evidence_dir,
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
    return None


def _resume_report_from_committed_stage1(
    stage1_record: dict[str, Any],
    *,
    report_ctx: _SequentialReportContext,
    blacklist_path: str,
    resume_diagnostics: list[dict[str, str]],
    elapsed_s: float = 0.0,
) -> tuple[dict[str, Any] | None, set[str], int, str | None]:
    """Restore the blacklist and refinement count of a log-verified checkpoint.

    An ``all_proven`` record uses the same verdict checks as a live proof,
    including a cut's register correspondence or a map's reset base case.
    An ``unproven_cells`` record returns the restored state for the fallback.
    """
    blacklisted = set(stage1_record["blacklist"])
    refinements = stage1_record["refinements"]
    if blacklisted:
        # Regenerate the blacklist artifact deterministically (the same
        # sorted names `_write_equiv_blacklist` always writes), so the
        # resumed envelope's `artifacts.stage1_blacklist_path` matches the
        # uninterrupted run's even when the resume happens on a host that
        # received the record but not that one artifact file. Always
        # rewritten: a map-based run's reset base case reads it (issue
        # #10176), so it must hold exactly the record's names.
        _write_equiv_blacklist(blacklist_path, blacklisted)
    active_blacklist_path = blacklist_path if blacklisted else None

    resume_block = report_ctx.resume
    assert resume_block is not None  # a record is only ever loaded under resume
    resume_block["resumed_stage"] = 1
    refinement_diagnostics = resume_diagnostics + stage1_refinement_diagnostics(
        refinements, blacklisted, report_ctx.encfile
    )

    if stage1_record["classification"] != STAGE1_ALL_PROVEN:
        # classification == unproven_cells: fall through to stage 2,
        # exactly as a live stage-1 run that left cells unproven would.
        return None, blacklisted, refinements, active_blacklist_path

    return (
        report_ctx.build(
            status="equivalent",
            elapsed_s=elapsed_s,
            counterexample=None,
            diagnostics=refinement_diagnostics,
            stage1_blacklist_path=active_blacklist_path,
        ),
        blacklisted,
        refinements,
        active_blacklist_path,
    )


def _transition_artifacts(
    transition: TransitionOutcome | None,
) -> dict[str, str | None]:
    """The transition stage's artifact paths for the envelope: a path the
    stage never wrote is ``None``, the stage-2 artifacts' own convention."""

    written = {
        "transition_miter_path": transition.miter_path if transition else None,
        "transition_script_path": transition.script_path if transition else None,
        "transition_log_path": transition.log_path if transition else None,
    }
    return _present(written)


def _present(written: dict[str, str | None]) -> dict[str, str | None]:
    """``written`` with every path that is not a file on disk made ``None``,
    so the envelope never names an artifact the run did not leave behind."""

    return {
        key: path if path is not None and os.path.isfile(path) else None
        for key, path in written.items()
    }
