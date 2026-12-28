"""The ``engine == "yosys"`` (combinational) run of :mod:`klayout_tools.equiv`:
write the ``miter -equiv`` / ``sat -prove-asserts`` script, run Yosys,
classify the result, replay a counterexample and build the report.

Split out of ``equiv.py`` (issue #11739) when that file reached its file-size
ceiling. The Yosys launcher and the replay step are passed in by the caller, so
the seams the tests patch stay ``equiv._run_yosys_subprocess`` and
``equiv.confirm_counterexample``.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from ._provenance import yosys_version
from ._yosys_error_messages import yosys_error_message
from .equiv_assume import classify_assumed_result, plan_assumption
from .equiv_aux import ProofInputs
from .equiv_errors import EquivError
from .equiv_opaque import opaque_cell_diagnostic
from .equiv_pdk import _PdkLiberty
from .equiv_policy import ComparisonPolicy
from .equiv_replay import replay_evidence_is_untrustworthy
from .equiv_report import _build_report
from .equiv_yosys import (
    _build_counterexample,
    _classify_sat_result,
    _parse_signal_table,
    _sequential_error_message,
    _write_script,
    _write_yosys_log,
)


def _run_combinational(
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
    policy: ComparisonPolicy,
    run_yosys_subprocess: Callable[..., Any],
    confirm_counterexample: Callable[..., None],
) -> dict[str, Any]:
    """Run the combinational proof under ``policy`` and return its report."""
    # `resume` has no effect on this engine beyond the envelope block --
    # re-entry *is* the re-run.
    script_path = os.path.join(output_dir, "equiv.ys")
    netlist_path = os.path.join(output_dir, "equiv_netlist.v")
    log_path = os.path.join(output_dir, "equiv.log")

    int_timeout = max(1, round(effective_timeout_s))
    inputs = ProofInputs.capture(gold, gate, scratch_dir=output_dir)
    run_yosys = inputs.snapshot.runner(run_yosys_subprocess)
    plan = None
    if policy.assume is not None:
        plan = plan_assumption(
            policy=policy,
            gold=inputs.gold,
            output_dir=output_dir,
            run_yosys=run_yosys,
            yosys_binary=yosys_binary,
            timeout_s=effective_timeout_s,
        )

    if plan is not None and plan.timed_out is not None:
        run, script_path, elapsed_s = plan.timed_out, plan.script_path, plan.elapsed_s
    else:
        _write_script(
            script_path=script_path,
            gold=inputs.gold,
            gate=inputs.gate,
            port_map=port_map or {},
            netlist_path=netlist_path,
            sat_timeout_s=int_timeout,
            sat_flags=policy.sat_flags,
            proof_lines=None if plan is None else plan.proof_lines,
        )
        run = run_yosys(script_path, effective_timeout_s, yosys_binary)
        elapsed_s = run.elapsed_s + (0.0 if plan is None else plan.elapsed_s)
    _write_yosys_log(log_path, run)

    # Issue #2423: re-derive `engine_version` from the *same* binary that was
    # actually invoked above, so a `request.yosys_binary`/`$KLT_YOSYS_BINARY`
    # override never reports the bare-PATH `yosys`'s version (or `None`) instead.
    engine_version = yosys_version(yosys_binary)

    status = "inconclusive"
    counterexample = None
    diagnostics: list[dict[str, str]] = []
    if run.timed_out:
        diagnostics = [
            {
                "severity": "error",
                "code": "process_timeout",
                "message": (
                    f"yosys did not complete within {effective_timeout_s}s "
                    "(process killed) -- proof is inconclusive, not "
                    "'equivalent'"
                ),
            }
        ]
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
        proof = run.stdout
        if plan is None:
            status, diagnostics = _classify_sat_result(proof)
        else:
            status, diagnostics, proof = classify_assumed_result(run.stdout)

        if status == "counterexample":
            signals = _parse_signal_table(proof)
            counterexample = _build_counterexample(signals)
            confirm_counterexample(
                counterexample=counterexample,
                netlist_path=netlist_path,
                output_dir=output_dir,
                diagnostics=diagnostics,
                sim_backend=sim_backend,
                request_doc=request_doc,
                request_dir=request_dir,
                **({"z_as_x": True} if policy.three_valued else {}),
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
        elapsed_s=round(elapsed_s, 3),
        counterexample=counterexample,
        diagnostics=diagnostics,
        script_path=script_path,
        netlist_path=netlist_path,
        log_path=log_path,
        pdk_liberty=pdk_liberty,
    )
    # Issue #11739: a verdict under an assumption, or in three-valued mode,
    # says so.
    report.update(policy.echo())
    return report
