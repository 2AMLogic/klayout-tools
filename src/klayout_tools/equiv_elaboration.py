"""The elaborated input shared across sequential proof stages.

RTLIL preserves resolved includes, Liberty models, parameters, and register
initialization. Each stage can build its own miter from the same two modules
without reopening the original inputs.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from ._jsonnum import is_finite_number
from ._provenance import combined_content_hash, content_hash
from ._report_verify import get_path, hash_check
from ._yosys_error_messages import yosys_error_message
from ._yosys_script import require_literal_path, yosys_path_needs_quoting
from .equiv_aux import ProofInputs
from .equiv_errors import EquivError
from .equiv_fsm_encoding import FSM_ENCODING_ENGINE, FSM_ENCODING_FIELD
from .equiv_opaque_check import (
    OpaqueStop,
    guard_stop,
    opaque_cell_diagnostic,
    opaque_check,
)
from .equiv_paths import validate_engine_paths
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
STORED_DESIGN = "equiv_seq_inputs_stored.il"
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
    *,
    keep_stored: bool = False,
) -> tuple[_YosysRunResult, str | None]:
    """Prepare and hash the common RTLIL, retaining the uncoalesced pair
    when a mapless transition proof may need to inspect stored registers."""
    script = Path(output_dir) / ELABORATION_SCRIPT
    design = os.path.join(output_dir, ELABORATED_DESIGN)
    lines = paired_design_lines(gold, gate, port_map, coalesce=not keep_stored)
    stored = os.path.join(output_dir, STORED_DESIGN)
    if keep_stored:
        lines += [f'write_rtlil "{stored}"', "opt -noff"]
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
    digest = (
        combined_content_hash([design, stored]) if keep_stored else content_hash(design)
    )
    if digest is None:
        raise EquivError(f"could not hash elaborated design '{design}'")
    return result, digest


def _requires_elaboration(
    engine: str | None, run_dir: str, *, mapped: bool, opaque_cut: bool
) -> bool:
    """Whether the proof consumes an elaborated pair and must pin its digest."""
    return engine == FSM_ENCODING_ENGINE and (
        mapped or (not opaque_cut and yosys_path_needs_quoting(run_dir))
    )


def prepare_sequential_inputs(
    report_ctx: _SequentialReportContext,
    output_dir: str,
    started: float,
    opaque_stop: OpaqueStop | None,
) -> tuple[_SequentialReportContext, float, dict[str, Any] | None]:
    """Stop at unselected macros before loading a checkpoint. Mapped proofs
    and mapless proofs in quoted run directories share prepared RTLIL across
    stages so a change of working directory cannot change the inputs.
    """
    needs_elaboration = _requires_elaboration(
        report_ctx.engine,
        output_dir,
        mapped=report_ctx.fsm_encoding is not None,
        opaque_cut=bool(report_ctx.gold.get("opaque_cut")),
    )
    if opaque_stop is not None and opaque_stop.diagnostics:
        return (
            report_ctx,
            0.0,
            _opaque_stop_report(report_ctx, opaque_stop, needs_elaboration),
        )
    if not needs_elaboration:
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
            keep_stored=report_ctx.fsm_encoding is None,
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
            report_ctx,
            elaborated_path=os.path.join(output_dir, ELABORATED_DESIGN),
            stored_path=(
                os.path.join(output_dir, STORED_DESIGN)
                if report_ctx.fsm_encoding is None
                else None
            ),
        ),
        elapsed,
        None,
    )


def stage1_failure_report(
    report_ctx: _SequentialReportContext,
    stage1: _YosysRunResult,
    *,
    elapsed_s: float,
    diagnostics: list[dict[str, str]],
    blacklist_path: str | None,
) -> dict[str, Any]:
    """What ``"yosys-sequential"`` returns when elaboration or stage 1 exits
    nonzero.

    A genuine elaboration/build error raises :class:`EquivError` (this engine
    has no sequential-cell guard -- it is *for* sequential designs), except a
    stop at an opaque instance. That is the ``"inconclusive"`` report: the
    check's own when the script's instance guard tripped (#10911), otherwise
    ``diagnostics`` plus the ``opaque_cell_unprovable`` one.
    """
    check = partial(
        opaque_check,
        report_ctx.inputs.gold,
        report_ctx.inputs.gate,
        report_ctx.output_dir or ".",
        report_ctx.timeout_s,
        report_ctx.yosys_binary or "yosys",
        sequential=True,
        private_root=report_ctx.inputs.snapshot.root,
        run_yosys=report_ctx.run_yosys,
    )
    if stop := guard_stop(stage1, check, elapsed_s):
        pinned = ELABORATION_HASH in report_ctx.inputs.hashes
        return _opaque_stop_report(report_ctx, stop, pinned)
    opaque = opaque_cell_diagnostic(
        stage1.stdout, stage1.stderr, report_ctx.gold, report_ctx.gate
    )
    if opaque is None:
        raise EquivError(
            yosys_error_message(stage1.stdout, stage1.stderr, stage1.returncode)
        )
    return replace(report_ctx, stage1_completed=False).build(
        status="inconclusive",
        elapsed_s=elapsed_s,
        counterexample=None,
        diagnostics=diagnostics + [opaque],
        stage1_blacklist_path=blacklist_path,
    )


def _opaque_stop_report(
    report_ctx: _SequentialReportContext, stop: OpaqueStop, needs_elaboration: bool
) -> dict[str, Any]:
    """Build the stopped report from the opaque check's own evidence."""
    if needs_elaboration:
        # Verification compares this pin even when the opaque check stopped the run.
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
) -> list[dict[str, Any]]:
    """Re-elaborate to resolve includes and library inputs the way Yosys does.

    A proof that used the elaborated pair must have a reproducible pin.
    The proof's artifact directory is untouched by verification. A pin that
    could not be recomputed is ``unverifiable`` with a ``reason``, not drift
    (#12009): nothing was compared.
    """
    inputs = get_path(committed, ("provenance", "input"))
    pins = inputs if isinstance(inputs, dict) else {}
    # The original run chose its proof inputs before the request or report
    # could be relocated. Use the recorded path only to identify that choice.
    run_dir = get_path(committed, ("artifacts", "attempt_dir"))
    if not isinstance(run_dir, str):
        # Older reports published the script beside the checkpoint.
        script = get_path(committed, ("artifacts", "script_path"))
        run_dir = os.path.dirname(script) if isinstance(script, str) else request_dir
    if ELABORATION_HASH not in pins and not _requires_elaboration(
        committed.get("engine", request_doc.get("engine")),
        run_dir,
        mapped=request_doc.get(FSM_ENCODING_FIELD) is not None,
        opaque_cut="opaque_cut" in request_doc,
    ):
        return []
    recorded = pins.get(ELABORATION_HASH)
    actual, inputs = None, None
    reason = "the report records no positive timeout_s to re-elaborate under"
    timeout_s = committed.get("timeout_s")
    if recorded is not None and is_finite_number(timeout_s) and timeout_s > 0:
        port_map = _validate_port_map(request_doc) or {}
        validate_engine_paths(request_dir, gold, gate)
        try:
            yosys = _resolve_yosys_binary(request_doc, request_dir)
            with TemporaryDirectory(prefix="klt-equiv-check-") as directory:
                require_literal_path(
                    directory, "elaboration directory", EquivError, allow_patterns=True
                )
                inputs = ProofInputs.capture(gold, gate, scratch_dir=directory)
                run_yosys = inputs.snapshot.runner(_run_yosys_subprocess)
                instance_check = partial(
                    opaque_check,
                    inputs.gold,
                    inputs.gate,
                    directory,
                    timeout_s,
                    yosys,
                    sequential=True,
                    private_root=inputs.snapshot.root,
                    run_yosys=run_yosys,
                )
                stop = instance_check()
                if not stop.diagnostics:
                    result, digest = elaborate_pair(
                        *stop.proof_sides(inputs.gold, inputs.gate),
                        port_map,
                        directory,
                        timeout_s,
                        yosys,
                        run_yosys,
                        keep_stored=request_doc.get(FSM_ENCODING_FIELD) is None,
                    )
                    reason = _failure_reason(result, timeout_s)
                    stop = guard_stop(result, instance_check, 0.0) or stop
                if stop.diagnostics:
                    digest = stop.design_hash()
                    reason = "; ".join(d["message"] for d in stop.diagnostics)
                inputs.verified_hashes()
                actual = digest
        except (EquivError, OSError) as exc:
            reason = str(exc)
    check = hash_check(f"provenance.input.{ELABORATION_HASH}", recorded, actual)
    if recorded is not None and actual is None:
        if inputs is not None:
            reason = inputs.snapshot.restore(reason)
        check.update(status="unverifiable", reason=reason)
    return [check]


def _failure_reason(result: _YosysRunResult, timeout_s: float) -> str:
    """Why an elaboration that produced no digest did not."""
    if result.timed_out:
        return f"yosys (elaboration) did not complete within {timeout_s}s"
    return yosys_error_message(result.stdout, result.stderr, result.returncode)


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
