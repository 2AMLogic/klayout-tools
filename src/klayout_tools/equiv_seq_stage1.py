"""Leaf helpers for stage 1 of the ``"yosys-sequential"`` engine: the stage-1
script writer, ``equiv_status`` unproven-signal parsing, the ``-blacklist``
writer, the shared report context, the drivers of the register-transition
stage and of the reset base case, and stage-1 resume reconstruction
(#8734). Split out of ``equiv_sequential.py``; every name is re-exported
from :mod:`klayout_tools.equiv_sequential`.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .equiv_coverage import committed_stage1_coverage
from .equiv_elaboration import paired_design_lines
from .equiv_errors import EquivError
from .equiv_fsm_encoding import FsmEncodingInput, _equiv_make_options, yosys_signal_name
from .equiv_fsm_reset import run_reset_check
from .equiv_opaque import stage1_failure_report
from .equiv_pdk import _PdkLiberty
from .equiv_report import _build_report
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
    passes run with ``-undef``.

    Also writes ``netlist_path`` (the plain, flattened, still-really-clocked
    gold/gate netlist, *before* ``equiv_make``/``clk2fflogic`` run) --
    reused both by :func:`_parse_module_ports` (to discover the shared
    gold/gate port list) and by the stage-2 counterexample-confirmation
    testbench (:func:`_confirm_sequential_counterexample`), the same
    "write the netlist once, reuse it for confirmation" convention
    :func:`_write_script` already uses for the combinational engine.
    """
    lines = paired_design_lines(gold, gate, port_map, elaborated_path)
    lines.append(f"write_verilog -noattr {netlist_path}")
    options = _equiv_make_options(blacklist_path, encfile)
    lines.append(f"equiv_make{options} gold gate equiv")
    lines.append("hierarchy -top equiv")
    # `clk2fflogic` (not `async2sync`): handles single- and multi-clock,
    # sync- and async-reset designs uniformly via Yosys's own formal-
    # verification `$ff` model -- see module docstring.
    lines.append("clk2fflogic")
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
    output_dir: str,
    effective_timeout_s: float,
    diagnostics: list[dict[str, str]],
    total_elapsed_s: float,
    stage1_blacklist_path: str | None,
) -> tuple[TransitionOutcome, float, dict[str, Any] | None]:
    """Run the register-transition proof with its full budget and add its
    elapsed time. Only a proof produces a final report, through
    ``report_ctx.build`` -- which, for a map-based run, proves the reset
    base case first. Each caller handles the fallback according to whether
    stage 1 completed or timed out."""

    transition = run_transition_check(
        gold=report_ctx.gold,
        gate=report_ctx.gate,
        port_map=report_ctx.port_map or {},
        output_dir=output_dir,
        timeout_s=effective_timeout_s,
        yosys_binary=report_ctx.yosys_binary or "yosys",
        run_yosys=report_ctx.run_yosys,
        elaborated_path=report_ctx.elaborated_path,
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


@dataclass(frozen=True)
class _SequentialReportContext:
    """The envelope fields that never change within one
    ``"yosys-sequential"`` run, bound once by :func:`_run_sequential` so
    every return path -- and a resumed run's reconstructed one -- reports
    them identically. :meth:`build` adds the per-outcome fields through the
    shared :func:`_build_report`, which is what keeps this engine's envelope
    the combinational engine's own shape plus the two additive fields it
    alone needs: ``induction_depth`` (the effective ``equiv_induct -seq``/
    stage-2 ``sat -seq`` depth actually used) and
    ``artifacts.stage2_script_path``/``artifacts.stage2_log_path``
    (``None`` when stage 2 never ran, i.e. stage 1 alone reached
    ``"equivalent"``). ``artifacts.script_path``/``artifacts.log_path`` keep
    referring to stage 1 (always run), matching the combinational engine's
    own singular ``script_path``/``log_path`` field names so a caller that
    only reads those two fields still gets a meaningful path.

    ``stage1_blacklist_path`` (issue #1353) is the ``equiv_make
    -blacklist`` file stage 1's cut-point refinement loop wrote, or
    ``None`` when no refinement was needed -- the auditable record of
    exactly which internal wire pairings the proof dropped.

    ``resume`` (issue #2280) is the additive ``resume`` envelope block,
    attached only when ``--resume`` was requested (``None`` otherwise, so a
    run without the flag emits byte-identical output to pre-#2280 builds --
    the same present-only-when-requested convention ``klt sim``'s
    ``environment.resume`` block uses).

    ``pdk_liberty`` (issue #10194) is the top-level ``pdk`` selector that
    supplied a side's liberty, recorded as the run's deck by every report
    this context builds -- a resumed one included, so it matches the
    uninterrupted envelope.

    :meth:`build`'s ``transition`` (issue #8185) is the register-transition
    stage's outcome; it supplies the additive ``transition_check`` block
    (``None`` when the stage did not run) and the three
    ``artifacts.transition_*`` paths. It reads ``coverage`` (issue #11252) off
    the final refinement pass's log, which a resumed run has adopted; a killed
    or failed stage 1 (``stage1_completed`` false) establishes none of it.

    ``fsm_encoding`` (issue #10176) is the request's resolved FSM encoding
    map, ``None`` without one. ``output_dir`` is where artifacts go and
    ``run_yosys`` the caller's resolved Yosys launcher, which the drivers
    above honor so a patch of ``equiv_sequential._run_yosys_subprocess``
    reaches them too. :meth:`build` is the one place an ``"equivalent"``
    envelope is made, so it is where a map-based run proves its reset base
    case: :func:`klayout_tools.equiv_fsm_reset.run_reset_check` runs there,
    and a base case that fails or cannot complete turns the status
    ``"inconclusive"``. A resumed ``all_proven`` record passes through the
    same door, so a cached stage-1 proof never yields ``"equivalent"`` past
    a reset state the map does not correspond on.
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
    stage1_script_path: str
    stage1_log_path: str
    netlist_path: str
    resume: dict[str, Any] | None
    pdk_liberty: _PdkLiberty | None
    fsm_encoding: FsmEncodingInput | None = None
    encfile: str | None = None
    output_dir: str | None = None
    run_yosys: Callable[..., Any] = _run_yosys_subprocess
    elaborated_path: str | None = None
    input_hashes: dict[str, Any] | None = None
    stage1_completed: bool = True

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
        reset = None
        if status == "equivalent" and self.fsm_encoding is not None:
            reset = run_reset_check(self, stage1_blacklist_path)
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
            diagnostics=diagnostics,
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
            fsm_encoding_digest=self.fsm_encoding.digest if self.fsm_encoding else None,
            input_hashes=self.input_hashes,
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
        return dict(items)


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

    if _EQUIV_NONE_FOUND_RE.search(stage1.stdout):
        write_partial_stage_record(record_path, fingerprint, reason="no_equiv_cells")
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
    """Adopt a loader-validated stage-1 commit record (issue #2280): the
    committed record IS stage 1's outcome, so reconstruct the exact
    post-stage-1 state the interrupted run left -- blacklisted set,
    refinement count, refinement diagnostic, blacklist artifact -- without
    re-running Yosys. The loader has already corroborated the recorded
    classification against the committed log's own bytes, which is what
    makes this reconstruction safe to trust (see
    :func:`load_committed_stage1`).

    Returns ``(report, blacklisted, refinements, active_blacklist_path)``
    where ``report`` is the final ``"equivalent"`` envelope when the
    record's classification is ``all_proven`` (the run is done -- stage 2
    must not run; for a map-based run, issue #10176, it still passes the
    reset base case inside :meth:`_SequentialReportContext.build`, which a
    cached stage-1 proof never skips), or ``None`` when it is
    ``unproven_cells`` and the caller falls through to stage 2 with the
    reconstructed state.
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
        refinements, blacklisted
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
