"""Leaf helpers for stage 1 of the ``"yosys-sequential"`` engine: the stage-1
script writer, ``equiv_status`` unproven-signal parsing, the ``-blacklist``
writer, the shared report context, and stage-1 resume reconstruction
(#8734). Split out of ``equiv_sequential.py``; every name is re-exported
from :mod:`klayout_tools.equiv_sequential`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from .equiv_coverage import committed_stage1_coverage
from .equiv_errors import EquivError
from .equiv_pdk import _PdkLiberty
from .equiv_report import _build_report
from .equiv_stage import (
    STAGE1_ALL_PROVEN,
    UNPROVEN_EQUIV_RE,
    stage1_refinement_diagnostics,
)
from .equiv_transition import TransitionOutcome
from .equiv_yosys import _side_prep_lines


def _write_sequential_stage1_script(
    *,
    script_path: str,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    netlist_path: str,
    induction_depth: int,
    blacklist_path: str | None = None,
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

    Also writes ``netlist_path`` (the plain, flattened, still-really-clocked
    gold/gate netlist, *before* ``equiv_make``/``clk2fflogic`` run) --
    reused both by :func:`_parse_module_ports` (to discover the shared
    gold/gate port list) and by the stage-2 counterexample-confirmation
    testbench (:func:`_confirm_sequential_counterexample`), the same
    "write the netlist once, reuse it for confirmation" convention
    :func:`_write_script` already uses for the combinational engine.
    """
    lines: list[str] = []
    for label, side in (("gold", gold), ("gate", gate)):
        lines += _side_prep_lines(label, side, port_map, extra_opt=True)

    lines.append(f"design -copy-from gold_design -as gold {gold['top']}")
    lines.append(f"design -copy-from gate_design -as gate {gate['top']}")
    lines.append(f"write_verilog -noattr {netlist_path}")
    if blacklist_path:
        lines.append(f"equiv_make -blacklist {blacklist_path} gold gate equiv")
    else:
        lines.append("equiv_make gold gate equiv")
    lines.append("hierarchy -top equiv")
    # `clk2fflogic` (not `async2sync`): handles single- and multi-clock,
    # sync- and async-reset designs uniformly via Yosys's own formal-
    # verification `$ff` model -- see module docstring.
    lines.append("clk2fflogic")
    lines.append("equiv_simple")
    lines.append(f"equiv_induct -seq {induction_depth}")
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
    -blacklist`` is the reported signal with that suffix (and Yosys's
    leading ``\\`` escape) stripped. Bit-select tokens (``[3]``) and the
    synthetic ``$auto$...`` names Yosys generates for its own internal cells
    carry no such suffix and are ignored: only real, named wires can be
    blacklisted by name, and it is exactly the real, named wires a P&R tool
    renames or repurposes.
    """
    names: set[str] = set()
    for match in UNPROVEN_EQUIV_RE.finditer(stdout):
        for token in match.group(1).split():
            token = token.lstrip("\\")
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
    ``artifacts.transition_*`` paths.

    Issue #11252: every report :meth:`build` assembles reads stage 1's
    ``$equiv`` counts and paired registers off ``stage1_log_path`` -- the
    final refinement pass's own log, which a resumed run has just adopted
    from its committed record -- so the ``coverage`` block matches between an
    uninterrupted and a resumed run without re-running Yosys.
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
            },
            stage_coverage=committed_stage1_coverage(
                self.stage1_log_path, stage1_blacklist_path
            ),
        )
        # `transition_check` follows `diagnostics`, the verdict-shaped block
        # it explains, and precedes `coverage`, whose stage-1 half describes
        # the proof stage 1 made rather than this check. `_build_report` is
        # shared with the combinational engine, which never carries the key,
        # so it is placed here.
        keys = list(report)
        at = keys.index("coverage")
        return {
            **{key: report[key] for key in keys[:at]},
            "transition_check": transition.block if transition is not None else None,
            **{key: report[key] for key in keys[at:]},
        }


def _resume_report_from_committed_stage1(
    stage1_record: dict[str, Any],
    *,
    report_ctx: _SequentialReportContext,
    blacklist_path: str,
    resume_diagnostics: list[dict[str, str]],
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
    must not run), or ``None`` when it is ``unproven_cells`` and the
    caller falls through to stage 2 with the reconstructed state.
    """
    blacklisted = set(stage1_record["blacklist"])
    refinements = stage1_record["refinements"]
    if blacklisted and not os.path.isfile(blacklist_path):
        # Regenerate the blacklist artifact deterministically (the same
        # sorted names `_write_equiv_blacklist` always writes), so the
        # resumed envelope's `artifacts.stage1_blacklist_path` matches the
        # uninterrupted run's even when the resume happens on a host that
        # received the record but not that one artifact file.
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
            elapsed_s=0.0,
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
    return {
        key: path if path is not None and os.path.isfile(path) else None
        for key, path in written.items()
    }
