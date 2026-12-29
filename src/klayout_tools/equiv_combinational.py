"""The ``engine == "yosys"`` (combinational) run of ``klt equiv``.

Split out of ``equiv.py`` (#11742) to keep that file under the file-size
ceiling; behaviour and JSON output are unchanged by the move. It imports
nothing from ``equiv``: the Yosys launcher and the replay function are passed
in, so ``equiv._run_yosys_subprocess`` and ``equiv.confirm_counterexample``
stay the seams tests patch.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ._provenance import yosys_version
from ._yosys_error_messages import yosys_error_message
from ._yosys_script import yosys_path_token
from .equiv_assume import AssumptionPlan, classify_assumed_result, plan_assumption
from .equiv_aux import ProofInputs
from .equiv_errors import EquivError
from .equiv_gold_x import (
    GOLD_X_OUTPUTS_FIELD,
    IGNORE_GOLD_X_FIELD,
    miter_proof_lines,
)
from .equiv_gold_x_scan import scan_gold_x_outputs
from .equiv_opaque import opaque_cell_diagnostic
from .equiv_opaque_check import OpaqueStop, opaque_check
from .equiv_pdk import _PdkLiberty
from .equiv_policy import (
    UNDEF_SAT_FLAGS,
    ComparisonPolicy,
    tristate_diagnostic,
)
from .equiv_replay import replay_evidence_is_untrustworthy
from .equiv_report import _build_report
from .equiv_yosys import (
    _SEQUENTIAL_CELL_GLOBS,
    _build_counterexample,
    _classify_sat_result,
    _parse_signal_table,
    _sequential_error_message,
    _side_prep_lines,
    _write_yosys_log,
    _YosysRunResult,
)


def _write_script(
    *,
    script_path: str,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    netlist_path: str,
    sat_timeout_s: int,
    gold_x_miter_path: str | None = None,
    sat_flags: str = "",
    proof_lines: list[str] | None = None,
    sides_json_path: str | None = None,
) -> None:
    """Generate the ``.ys`` equivalence-check script.

    The recipe (canonical, from the Yosys manual's own equivalence-checking
    worked example): read + ``hierarchy`` + ``proc`` + flatten each side into a single
    module under its own design *stash* namespace (so both sides may
    legally share a top-level module name, e.g. both called ``top``);
    reject either side if it contains sequential cells (combinational-only
    MVP -- see :data:`_SEQUENTIAL_CELL_GLOBS`); copy both stashed
    top-modules into the current design as ``gold``/``gate``; write them
    out as one combined, flattened Verilog file (reused for the
    counterexample-confirmation testbench, see :func:`confirm_counterexample`);
    build a ``miter -equiv`` circuit with an assertion that the two never
    diverge; and ask ``sat -prove-asserts`` to prove or refute it.

    ``gold_x_miter_path`` selects ``request.ignore_gold_x`` (#11742): see
    :func:`~klayout_tools.equiv_gold_x.miter_proof_lines`.

    Every path embedded in the script is absolute, so the script runs
    correctly regardless of the invoking process's own working directory.

    ``sat_flags`` adds ``sat`` options (``request.three_valued``), and then
    the sides are elaborated without folding unknowns away;
    ``proof_lines`` replaces the proof after the miter (``request.assume``).
    ``sides_json_path`` is where ``gold``/``gate`` are also dumped, for
    :func:`~klayout_tools.equiv_policy.tristate_diagnostic`.
    """
    lines: list[str] = []

    for label, side in (("gold", gold), ("gate", gate)):
        lines += _side_prep_lines(label, side, port_map, keep_x=bool(sat_flags))

    lines.append(f"design -copy-from gold_design -as gold {gold['top']}")
    lines.append(f"design -copy-from gate_design -as gate {gate['top']}")
    lines.append(
        "select -assert-none "
        + " ".join(f"gold/t:{glob} gate/t:{glob}" for glob in _SEQUENTIAL_CELL_GLOBS)
    )
    lines.append(f"write_verilog -noattr {yosys_path_token(netlist_path)}")
    if sides_json_path is not None:
        lines.append(f"write_json {yosys_path_token(sides_json_path)}")
    lines += miter_proof_lines(sat_timeout_s, gold_x_miter_path, sat_flags, proof_lines)

    try:
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise EquivError(
            f"could not write equiv script '{script_path}': {exc}"
        ) from exc


def _run_proof(
    *,
    policy: ComparisonPolicy,
    ignore_gold_x: bool,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    output_dir: str,
    netlist_path: str,
    miter_path: str | None,
    sides_path: str | None,
    run_yosys: Callable[..., _YosysRunResult],
    yosys_binary: str,
    timeout_s: float,
) -> tuple[_YosysRunResult, AssumptionPlan | None, str, float]:
    """Write the proof script and run it, first building the lines that apply
    ``request.assume`` when ``policy`` has one: ``(run, plan, script_path,
    elapsed_s)``. A preparation run that timed out stands in for the proof."""
    # Either field needs unknown values modelled; an assumed proof takes the
    # same flags, or a gate-only `x` would be solved as `0` under it.
    sat_flags = UNDEF_SAT_FLAGS if policy.three_valued or ignore_gold_x else ""
    plan = None
    if policy.assume is not None:
        plan = plan_assumption(
            expression=policy.assume,
            sat_flags=sat_flags,
            gold=gold,
            output_dir=output_dir,
            run_yosys=run_yosys,
            yosys_binary=yosys_binary,
            timeout_s=timeout_s,
        )
        if plan.timed_out is not None:
            return plan.timed_out, plan, plan.script_path, plan.elapsed_s

    script_path = os.path.join(output_dir, "equiv.ys")
    _write_script(
        script_path=script_path,
        gold=gold,
        gate=gate,
        port_map=port_map,
        netlist_path=netlist_path,
        sat_timeout_s=max(1, round(timeout_s)),
        gold_x_miter_path=miter_path,
        sat_flags=sat_flags,
        proof_lines=None if plan is None else plan.proof_lines,
        sides_json_path=sides_path,
    )
    run = run_yosys(script_path, timeout_s, yosys_binary)
    elapsed_s = run.elapsed_s + (0.0 if plan is None else plan.elapsed_s)
    return run, plan, script_path, round(elapsed_s, 3)


@dataclass(frozen=True)
class _Proof:
    """What the Yosys runs left behind. ``run`` is ``None`` when the
    opaque-instance check ended the run with ``diagnostics`` before a proof."""

    run: _YosysRunResult | None
    plan: AssumptionPlan | None
    script_path: str
    netlist_path: str
    log_path: str
    elapsed_s: float
    diagnostics: list[dict[str, str]]


def _timeout_diagnostic(timeout_s: float) -> dict[str, str]:
    return {
        "severity": "error",
        "code": "process_timeout",
        "message": (
            f"yosys did not complete within {timeout_s}s "
            "(process killed) -- proof is inconclusive, not "
            "'equivalent'"
        ),
    }


def _check_stopped_assumption(
    assume: str | None,
    stop: OpaqueStop,
    *,
    gold: dict[str, Any],
    gate: dict[str, Any],
    output_dir: str,
    run_yosys: Callable[..., _YosysRunResult],
    yosys_binary: str,
    timeout_s: float,
) -> tuple[list[dict[str, str]], float]:
    """An assumption that cannot be applied is an error even when the
    opaque-instance check ends the run: validate it against gold's ports as
    that check read them. A check that did not finish left none to read."""
    if assume is None or not stop.designs:
        return stop.diagnostics, stop.elapsed_s
    plan = plan_assumption(
        expression=assume,
        sat_flags="",
        gold=stop.proof_sides(gold, gate)[0],
        output_dir=output_dir,
        run_yosys=run_yosys,
        yosys_binary=yosys_binary,
        timeout_s=timeout_s,
    )
    diagnostics = stop.diagnostics
    if plan.timed_out is not None:
        diagnostics = [*diagnostics, _timeout_diagnostic(timeout_s)]
    return diagnostics, round(stop.elapsed_s + plan.elapsed_s, 3)


def _run_checked_proof(
    *,
    policy: ComparisonPolicy,
    ignore_gold_x: bool,
    inputs: ProofInputs,
    port_map: dict[str, str],
    output_dir: str,
    miter_path: str | None,
    sides_path: str | None,
    run_yosys: Callable[..., _YosysRunResult],
    yosys_binary: str,
    timeout_s: float,
) -> _Proof:
    """Check for declared macros before optimization can drop one (#10887),
    then prove on the designs that check inspected."""
    stop = opaque_check(
        inputs.gold,
        inputs.gate,
        output_dir,
        timeout_s,
        yosys_binary,
        private_root=inputs.snapshot.root,
        run_yosys=run_yosys,
        keep_x=policy.three_valued or ignore_gold_x,
    )
    if stop.diagnostics:
        diagnostics, elapsed_s = _check_stopped_assumption(
            policy.assume,
            stop,
            gold=inputs.gold,
            gate=inputs.gate,
            output_dir=output_dir,
            run_yosys=run_yosys,
            yosys_binary=yosys_binary,
            timeout_s=timeout_s,
        )
        return _Proof(
            None, None, stop.script_path, "", stop.log_path, elapsed_s, diagnostics
        )
    gold, gate = stop.proof_sides(inputs.gold, inputs.gate)
    netlist_path = os.path.join(output_dir, "equiv_netlist.v")
    run, plan, script_path, elapsed_s = _run_proof(
        policy=policy,
        ignore_gold_x=ignore_gold_x,
        gold=gold,
        gate=gate,
        port_map=port_map,
        output_dir=output_dir,
        netlist_path=netlist_path,
        miter_path=miter_path,
        sides_path=sides_path,
        run_yosys=run_yosys,
        yosys_binary=yosys_binary,
        timeout_s=timeout_s,
    )
    log_path = os.path.join(output_dir, "equiv.log")
    _write_yosys_log(log_path, run)
    elapsed_s = round(stop.elapsed_s + elapsed_s, 3)
    return _Proof(run, plan, script_path, netlist_path, log_path, elapsed_s, [])


def _classify_proof(
    stdout: str, plan: AssumptionPlan | None
) -> tuple[str, list[dict[str, str]], str]:
    """``(status, diagnostics, proof text)`` of a completed proof run; the
    text is where a counterexample table is read from."""
    if plan is not None:
        return classify_assumed_result(stdout)
    return *_classify_sat_result(stdout), stdout


def _judge_proof(
    run: _YosysRunResult,
    plan: AssumptionPlan | None,
    *,
    gold: dict[str, Any],
    gate: dict[str, Any],
    ignore_gold_x: bool,
    three_valued: bool,
    netlist_path: str,
    output_dir: str,
    timeout_s: float,
    sim_backend: str,
    request_doc: dict[str, Any],
    request_dir: str,
    confirm_fn: Callable[..., None],
) -> tuple[str, dict[str, Any] | None, list[dict[str, str]]]:
    """``(status, counterexample, diagnostics)`` of a proof run, replaying a
    counterexample with ``confirm_fn``."""
    status = "inconclusive"
    counterexample = None
    diagnostics: list[dict[str, str]] = []
    if run.timed_out:
        diagnostics = [_timeout_diagnostic(timeout_s)]
    elif run.returncode != 0:
        # Issue #9652: stopped at a declared opaque instance -> "inconclusive".
        opaque = opaque_cell_diagnostic(run.stdout, run.stderr, gold, gate)
        if opaque is None:
            message = _sequential_error_message(run.stdout, run.stderr)
            if message is None:
                message = yosys_error_message(run.stdout, run.stderr, run.returncode)
            raise EquivError(message)
        diagnostics = [opaque]
    else:
        status, diagnostics, proof = _classify_proof(run.stdout, plan)

        if status == "counterexample":
            signals = _parse_signal_table(proof)
            counterexample = _build_counterexample(signals, ignore_gold_x)
            confirm_fn(
                counterexample=counterexample,
                netlist_path=netlist_path,
                output_dir=output_dir,
                diagnostics=diagnostics,
                sim_backend=sim_backend,
                request_doc=request_doc,
                request_dir=request_dir,
                # Only when on: a strict replay is called as it always was.
                **({"ignore_gold_x": True} if ignore_gold_x else {}),
                **({"three_valued": True} if three_valued else {}),
            )
            if replay_evidence_is_untrustworthy(counterexample):
                # Either the replay through the flattened netlists did not
                # reproduce a diverging output (`counterexample_not_reproduced`,
                # appended above) -- an unsound `$equiv`/miter artifact, not a
                # demonstrated functional difference -- or (`sim_backend: "both"`)
                # the two replay backends disagreed. Either way "inconclusive" is
                # the honest verdict, as in the sequential engine's stage 2
                # (equiv_sequential). Never when `confirmed_by_simulation` is
                # `None` because no simulator was available (e.g. no `iverilog` on
                # $PATH): no evidence either way, so the solver's verdict stands.
                status = "inconclusive"

    return status, counterexample, diagnostics


def _refuse_tristate(
    status: str,
    counterexample: dict[str, Any] | None,
    diagnostics: list[dict[str, str]],
    sides_path: str | None,
) -> tuple[str, list[dict[str, str]]]:
    """``inconclusive`` for a three-valued verdict a ``z`` undermines
    (``sides_path`` is ``None`` outside that mode). A counterexample the replay
    confirmed is evidence of its own and stands."""
    confirmed = (counterexample or {}).get("confirmed_by_simulation") is True
    if sides_path is None or status == "inconclusive" or confirmed:
        return status, diagnostics
    diagnostic = tristate_diagnostic(sides_path, status)
    if diagnostic is None:
        return status, diagnostics
    return "inconclusive", [*diagnostics, diagnostic]


def run_combinational(
    *,
    engine: str,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str] | None,
    output_dir: str,
    effective_timeout_s: float,
    sim_backend: str,
    resume_block: dict[str, Any] | None,
    yosys_binary: str,
    pdk_liberty: _PdkLiberty | None,
    request_doc: dict[str, Any],
    request_dir: str,
    ignore_gold_x: bool,
    policy: ComparisonPolicy,
    run_yosys_fn: Callable[..., _YosysRunResult],
    confirm_fn: Callable[..., None],
) -> dict[str, Any]:
    """Write the ``miter -equiv`` / ``sat -prove-asserts`` script, run it with
    ``run_yosys_fn``, classify the result, replay a counterexample with
    ``confirm_fn``, and build the report. ``ignore_gold_x`` (#11742) relaxes
    the proof and the replay on gold ``x`` bits, and runs a second Yosys pass
    to name the gold outputs that can be ``x``. ``policy`` (#11739) restricts
    the proof to an assumption and/or compares ``x`` as a value."""
    # `resume` has no effect on this engine beyond the envelope block --
    # re-entry *is* the re-run.
    miter_path = (
        os.path.join(output_dir, "gold_x_miter.json") if ignore_gold_x else None
    )
    sides_path = None
    if policy.three_valued:
        sides_path = os.path.join(output_dir, "equiv_sides.json")

    inputs = ProofInputs.capture(gold, gate, scratch_dir=output_dir)
    run_yosys = inputs.snapshot.runner(run_yosys_fn)
    proof = _run_checked_proof(
        policy=policy,
        ignore_gold_x=ignore_gold_x,
        inputs=inputs,
        port_map=port_map or {},
        output_dir=output_dir,
        miter_path=miter_path,
        sides_path=sides_path,
        run_yosys=run_yosys,
        yosys_binary=yosys_binary,
        timeout_s=effective_timeout_s,
    )
    run, elapsed_s = proof.run, proof.elapsed_s

    # Issue #2423: re-derive `engine_version` from the *same* binary that was
    # actually invoked above, so a `request.yosys_binary`/`$KLT_YOSYS_BINARY`
    # override never reports the bare-PATH `yosys`'s version (or `None`) instead.
    engine_version = yosys_version(yosys_binary)

    status, counterexample, diagnostics = "inconclusive", None, proof.diagnostics
    if run is not None:
        status, counterexample, diagnostics = _judge_proof(
            run,
            proof.plan,
            gold=gold,
            gate=gate,
            ignore_gold_x=ignore_gold_x,
            three_valued=policy.three_valued,
            netlist_path=proof.netlist_path,
            output_dir=output_dir,
            timeout_s=effective_timeout_s,
            sim_backend=sim_backend,
            request_doc=request_doc,
            request_dir=request_dir,
            confirm_fn=confirm_fn,
        )
        status, diagnostics = _refuse_tristate(
            status, counterexample, diagnostics, sides_path
        )

    gold_x_outputs = None
    proved = run is not None and not run.timed_out and run.returncode == 0
    if miter_path is not None and proved:
        gold_x_outputs, scan_diagnostics, scan_elapsed_s = scan_gold_x_outputs(
            miter_json_path=miter_path,
            output_dir=output_dir,
            timeout_s=effective_timeout_s,
            yosys_binary=yosys_binary,
            run_yosys=run_yosys,
        )
        diagnostics = diagnostics + scan_diagnostics
        elapsed_s = round(elapsed_s + scan_elapsed_s, 3)

    report = _build_report(
        input_hashes=inputs.verified_hashes(),
        resume=resume_block,
        engine=engine,
        engine_version=engine_version,
        yosys_binary=yosys_binary,
        sim_backend=sim_backend,
        status=status,
        gold=gold,
        gate=gate,
        port_map=port_map,
        timeout_s=effective_timeout_s,
        elapsed_s=elapsed_s,
        counterexample=counterexample,
        diagnostics=inputs.restore_diagnostics(diagnostics),
        script_path=proof.script_path,
        netlist_path=proof.netlist_path,
        log_path=proof.log_path,
        pdk_liberty=pdk_liberty,
    )
    if ignore_gold_x:
        # Present only when on, so a strict report keeps its shape.
        report[IGNORE_GOLD_X_FIELD] = True
        report[GOLD_X_OUTPUTS_FIELD] = gold_x_outputs
    # Issue #11739: a verdict under an assumption, or in three-valued mode,
    # says so.
    report.update(policy.echo())
    return report
