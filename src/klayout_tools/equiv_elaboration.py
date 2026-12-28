"""The elaborated input shared by all mapped sequential proof stages.

RTLIL preserves resolved includes, Liberty models, parameters, and register
initialization. Each stage can build its own miter from the same two modules
without reopening the original inputs.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from ._jsonnum import is_finite_number
from ._provenance import content_hash
from ._report_verify import get_path, hash_check
from .equiv_aux import ProofInputs
from .equiv_errors import EquivError
from .equiv_opaque import stage1_failure_report
from .equiv_opaque_check import OpaqueStop, _declares_blackbox, opaque_check
from .equiv_yosys import (
    _resolve_yosys_binary,
    _run_yosys_subprocess,
    _side_prep_lines,
    _write_yosys_log,
    _YosysRunResult,
)

if TYPE_CHECKING:
    from .equiv_seq_stage1 import _SequentialReportContext

ELABORATION_SCRIPT = "equiv_seq_elaborate.ys"
ELABORATION_LOG = "equiv_seq_elaborate.log"
ELABORATED_DESIGN = "equiv_seq_inputs.il"
ELABORATION_HASH = "elaboration_hash"


def paired_design_lines(
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    elaborated_path: str | None = None,
    *,
    coalesce: bool = True,
) -> list[str]:
    """Load the named gold and gate modules for ``equiv_make``."""
    if elaborated_path is not None:
        return [f'read_rtlil "{elaborated_path}"']
    lines = []
    for label, side in (("gold", gold), ("gate", gate)):
        lines += _side_prep_lines(
            label, side, port_map, extra_opt=True, coalesce=coalesce
        )
    lines += [
        f"design -copy-from gold_design -as gold {gold['top']}",
        f"design -copy-from gate_design -as gate {gate['top']}",
    ]
    return lines


def elaborate_pair(
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
    run_yosys: Callable[..., _YosysRunResult] = _run_yosys_subprocess,
) -> tuple[_YosysRunResult, str | None]:
    """Write the common RTLIL input and hash the exact bytes the proof reads."""
    script = Path(output_dir) / ELABORATION_SCRIPT
    design = os.path.join(output_dir, ELABORATED_DESIGN)
    lines = paired_design_lines(gold, gate, port_map)
    lines.append(f'write_rtlil "{design}"')
    try:
        script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:
        raise EquivError(
            f"could not write elaboration script '{script}': {exc}"
        ) from exc
    result = run_yosys(str(script), timeout_s, yosys_binary)
    _write_yosys_log(os.path.join(output_dir, ELABORATION_LOG), result)
    if result.timed_out or result.returncode != 0:
        return result, None
    digest = content_hash(design)
    if digest is None:
        raise EquivError(f"could not hash elaborated design '{design}'")
    return result, digest


def prepare_stage1_inputs(
    report_ctx: _SequentialReportContext,
    output_dir: str,
    started: float,
    opaque_stop: OpaqueStop | None,
) -> tuple[_SequentialReportContext, float, dict[str, Any] | None]:
    """Stop on an opaque finding or prepare the shared RTLIL for a mapped run.

    Return the time charged to stage 1. The opaque check has its own budget.
    """
    if opaque_stop is not None and opaque_stop.diagnostics:
        return report_ctx, 0.0, _opaque_stop_report(report_ctx, opaque_stop)
    encoding = report_ctx.fsm_encoding
    if encoding is None:
        return report_ctx, 0.0, None
    gold, gate = report_ctx.inputs.gold, report_ctx.inputs.gate
    remaining = report_ctx.timeout_s - (time.monotonic() - started)
    result, digest = None, None
    if remaining > 0:
        result, digest = elaborate_pair(
            gold,
            gate,
            report_ctx.port_map or {},
            output_dir,
            remaining,
            report_ctx.yosys_binary or "yosys",
            report_ctx.run_yosys,
        )
    elapsed = time.monotonic() - started
    # Later stages only read the private RTLIL. An edit after elaboration
    # cannot affect them or change the pins for the original source files.
    hashes = {**report_ctx.inputs.verified_hashes(), ELABORATION_HASH: digest}
    report_ctx = replace(
        report_ctx, inputs=replace(report_ctx.inputs, hashes=hashes, file_states={})
    )
    checked_s = opaque_stop.elapsed_s if opaque_stop is not None else 0.0
    reported_elapsed = round(round(elapsed, 3) + checked_s, 3)
    if result is None or result.timed_out or elapsed >= report_ctx.timeout_s:
        report_ctx = replace(
            report_ctx,
            stage1_script_path=os.path.join(output_dir, ELABORATION_SCRIPT),
            stage1_log_path=os.path.join(output_dir, ELABORATION_LOG),
        )
        return (
            report_ctx,
            elapsed,
            report_ctx.build(
                status="inconclusive",
                elapsed_s=reported_elapsed,
                counterexample=None,
                diagnostics=[
                    {
                        "severity": "error",
                        "code": "process_timeout",
                        "message": "elaboration exhausted the stage 1 budget",
                    }
                ],
            ),
        )
    if result.returncode != 0:
        return (
            report_ctx,
            elapsed,
            stage1_failure_report(
                report_ctx,
                result,
                elapsed_s=reported_elapsed,
                diagnostics=[],
                blacklist_path=None,
            ),
        )
    return (
        replace(
            report_ctx, elaborated_path=os.path.join(output_dir, ELABORATED_DESIGN)
        ),
        elapsed,
        None,
    )


def _opaque_stop_report(
    report_ctx: _SequentialReportContext, stop: OpaqueStop
) -> dict[str, Any]:
    """Build the stopped report from the opaque check's own evidence."""
    if report_ctx.fsm_encoding is not None:
        # A mapped run's --check compares this hash even when no stage ran.
        hashes = {**report_ctx.inputs.hashes, ELABORATION_HASH: stop.design_hash()}
        report_ctx = replace(
            report_ctx, inputs=replace(report_ctx.inputs, hashes=hashes)
        )
    return replace(
        report_ctx,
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


def check_elaboration(
    committed: dict[str, Any],
    gold: dict[str, Any],
    gate: dict[str, Any],
    request_doc: dict[str, Any],
    request_dir: str,
) -> dict[str, Any]:
    """Re-elaborate to resolve includes and library inputs the way Yosys does.

    A missing pin or an elaboration failure cannot verify a mapped proof.
    The proof's artifact directory is untouched by verification.
    """
    recorded = get_path(committed, ("provenance", "input", ELABORATION_HASH))
    actual = None
    timeout_s = committed.get("timeout_s")
    if recorded is not None and is_finite_number(timeout_s) and timeout_s > 0:
        port_map = _validate_port_map(request_doc) or {}
        try:
            yosys = _resolve_yosys_binary(request_doc, request_dir)
            with TemporaryDirectory(prefix="klt-equiv-check-") as directory:
                # Read the sides as the proof did: with a declaration, from
                # the opaque-instance check's designs.
                if _declares_blackbox(gold, gate):
                    inputs = ProofInputs.capture(gold, gate, scratch_dir=directory)
                    stop = opaque_check(
                        inputs.gold,
                        inputs.gate,
                        directory,
                        timeout_s,
                        yosys,
                        sequential=True,
                        private_root=inputs.snapshot.root,
                        run_yosys=inputs.snapshot.runner(_run_yosys_subprocess),
                    )
                    inputs.verified_hashes()
                else:
                    stop = opaque_check(
                        gold, gate, directory, timeout_s, yosys, sequential=True
                    )
                if stop.diagnostics:  # A stopped proof recorded the check's.
                    actual = stop.design_hash()
                else:
                    sides = stop.proof_sides(gold, gate)
                    _, actual = elaborate_pair(
                        *sides, port_map, directory, timeout_s, yosys
                    )
        except (EquivError, OSError):
            pass
    return hash_check(f"provenance.input.{ELABORATION_HASH}", recorded, actual)


def _validate_port_map(request_doc: dict[str, Any]) -> dict[str, str] | None:
    """Read the gate-to-gold port renames shared by proof and verification."""
    port_map = request_doc.get("port_map")
    if port_map is not None and (
        not isinstance(port_map, dict)
        or not all(
            isinstance(k, str) and isinstance(v, str) and k and v
            for k, v in port_map.items()
        )
    ):
        raise EquivError(
            "request.port_map must be a JSON object of "
            "{gate_port_name: gold_port_name} string pairs"
        )
    return port_map
