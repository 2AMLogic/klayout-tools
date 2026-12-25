"""A proof that stops at a declared opaque module (issues #9652, #10887).

A side may declare modules it has no logic for (``blackbox_verilog`` /
``blackbox_liberty`` -- a hard macro, see
:func:`klayout_tools.equiv_report._resolve_side`). Elaboration then succeeds,
but neither engine can *prove* anything through an instance of such a module:
Yosys has no SAT model for a cell with no logic. The honest answer is
``"inconclusive"``, naming the opaque cell, never an ``EquivError`` and never
``"equivalent"``.

Yosys cannot be left to say so. The ``opt_clean`` in the shared side
preparation (:func:`klayout_tools.equiv_yosys._side_prep_lines`) drops an
instance whose outputs nothing reads, and on ``"yosys-sequential"`` a surviving
instance is a shared free source whose inputs no proof compares. Both engines
therefore call :func:`opaque_check` before any proof is built
(#10887): one elaboration of each side, walked for such an instance, ends the
run ``"inconclusive"`` naming it. A proof that stops at one anyway -- "No SAT
model available for cell" -- is classified the same way by
:func:`opaque_cell_diagnostic`.
"""

from __future__ import annotations

import json
import os
import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from ._yosys_error_messages import yosys_error_message
from .equiv_errors import EquivError
from .equiv_yosys import _run_yosys_subprocess, _side_read_lines, _write_yosys_log

if TYPE_CHECKING:
    from .equiv_seq_stage1 import _SequentialReportContext

#: Yosys's refusal to model a cell: ``<name>`` is the (miter-prefixed)
#: instance, ``<type>`` the module it instantiates.
_NO_SAT_MODEL_RE = re.compile(r"No SAT model available for cell (\S+) \((\S+)\)")

#: The side fields that declare an opaque module.
_BLACKBOX_KEYS = ("blackbox_verilog", "blackbox_liberty")

#: Artifacts of the pre-proof check, under the request's ``.klt/equiv/``.
_CHECK_SCRIPT = "equiv_opaque.ys"
_CHECK_LOG = "equiv_opaque.log"
_CHECK_DESIGN = "equiv_opaque_{}.json"


def _declares_blackbox(gold: dict[str, Any], gate: dict[str, Any]) -> bool:
    """Whether either side declares an opaque module."""
    return any(side.get(key) for side in (gold, gate) for key in _BLACKBOX_KEYS)


def _unprovable_message(cell: str, cell_type: str) -> str:
    """Why an instance of a declared blackbox ends the proof."""
    return (
        f"cell '{cell}' instantiates '{cell_type}', a declared "
        "blackbox with no logic model (a hard macro): the proof "
        "cannot reason through it, so equivalence is neither "
        "proven nor refuted -- inconclusive, not 'equivalent'"
    )


def _unprovable_diagnostic(message: str) -> dict[str, str]:
    return {"severity": "error", "code": "opaque_cell_unprovable", "message": message}


def opaque_cell_diagnostic(
    stdout: str, stderr: str, gold: dict[str, Any], gate: dict[str, Any]
) -> dict[str, str] | None:
    """The ``opaque_cell_unprovable`` diagnostic for a failed Yosys run that
    stopped at an instance of a declared opaque module, else ``None``.

    Only a request that declared blackboxes on a side is reclassified: for any
    other request a "no SAT model" abort stays the application error it always
    was, so no existing run changes. :func:`opaque_check` normally
    ends such a run before a proof starts; this classifies a proof that
    stopped at an instance anyway.
    """
    if not _declares_blackbox(gold, gate):
        return None
    for stream in (stderr, stdout):
        match = _NO_SAT_MODEL_RE.search(stream)
        if match:
            return _unprovable_diagnostic(_unprovable_message(*match.groups()))
    return None


def stage1_failure_report(
    report_ctx: Any,
    stage1: Any,
    *,
    elapsed_s: float,
    diagnostics: list[dict[str, str]],
    blacklist_path: str | None,
) -> dict[str, Any]:
    """What ``"yosys-sequential"`` returns when its stage 1 exits nonzero.

    A genuine elaboration/build error raises :class:`EquivError` (this engine
    has no sequential-cell guard -- it is *for* sequential designs), except a
    stop at a declared opaque instance, which is the ``"inconclusive"`` report
    from ``report_ctx`` (a ``_SequentialReportContext``) with the
    ``opaque_cell_unprovable`` diagnostic appended to ``diagnostics``.
    """
    opaque = opaque_cell_diagnostic(
        stage1.stdout, stage1.stderr, report_ctx.gold, report_ctx.gate
    )
    if opaque is None:
        raise EquivError(
            yosys_error_message(stage1.stdout, stage1.stderr, stage1.returncode)
        )
    return report_ctx.build(
        status="inconclusive",
        elapsed_s=elapsed_s,
        counterexample=None,
        diagnostics=diagnostics + [opaque],
        stage1_blacklist_path=blacklist_path,
    )


@dataclass(frozen=True)
class OpaqueStop:
    """What :func:`opaque_check` established: the seconds its Yosys
    run took, the script and log it wrote, and the ``diagnostics`` that end
    the run -- empty when neither side instantiates a declared blackbox and
    the proof may be built."""

    elapsed_s: float
    script_path: str
    log_path: str
    diagnostics: list[dict[str, str]]


def opaque_check(
    gold: dict[str, Any],
    gate: dict[str, Any],
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
    *,
    run_yosys: Callable[..., Any] = _run_yosys_subprocess,
) -> OpaqueStop:
    """Look on both sides for an instance of a declared blackbox, before any
    proof is built (issue #10887).

    A request that declares no blackbox launches no Yosys and is unchanged.
    Otherwise one Yosys run reads each side exactly as the proof scripts do
    (:func:`klayout_tools.equiv_yosys._side_read_lines`), runs ``hierarchy
    -check`` and ``proc``, and dumps the design as JSON *before* the first
    ``opt_clean`` -- the pass that silently drops an instance nothing reads.
    Each dump is walked from the top (:func:`_opaque_instance`), so an
    instance nested in a submodule is found like a top-level one. Nothing can
    be proved through such an instance, so one ends the run whatever the two
    sides hold -- also when they instantiate the same macro identically.

    Each side with an instance gets one ``opaque_cell_unprovable`` diagnostic
    naming its first instance, gold before gate; when the other side has
    none, the message says so. The check's own process timeout is a
    ``process_timeout`` diagnostic, never raised. A Yosys error raises
    :class:`EquivError` with Yosys's own message: the proof's elaboration
    would have failed the same way, at the same step. ``timeout_s`` is the
    check's whole budget, independent of the proof's.
    """
    script_path = os.path.join(output_dir, _CHECK_SCRIPT)
    log_path = os.path.join(output_dir, _CHECK_LOG)
    if not _declares_blackbox(gold, gate):
        return OpaqueStop(0.0, script_path, log_path, [])
    designs = {
        label: os.path.join(output_dir, _CHECK_DESIGN.format(label))
        for label in ("gold", "gate")
    }
    lines: list[str] = []
    for label, side in (("gold", gold), ("gate", gate)):
        lines += _side_read_lines(side)
        lines += [
            f"hierarchy -check -top {side['top']}",
            "proc",
            f"write_json {designs[label]}",
            "design -reset",
        ]
    _write_script(script_path, lines)
    run = run_yosys(script_path, timeout_s, yosys_binary)
    _write_yosys_log(log_path, run)
    stop = OpaqueStop(run.elapsed_s, script_path, log_path, [])
    if run.timed_out:
        return replace(
            stop,
            diagnostics=[
                {
                    "severity": "error",
                    "code": "process_timeout",
                    "message": (
                        f"yosys (opaque-instance check) did not complete "
                        f"within {timeout_s}s (process killed) -- proof is "
                        "inconclusive, not 'equivalent'"
                    ),
                }
            ],
        )
    if run.returncode != 0:
        raise EquivError(yosys_error_message(run.stdout, run.stderr, run.returncode))
    return replace(stop, diagnostics=_instance_diagnostics(gold, gate, designs))


def _write_script(path: str, lines: list[str]) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise EquivError(f"could not write equiv script '{path}': {exc}") from exc


def _load_design(path: str, label: str) -> dict[str, Any]:
    """One side's dumped design; an unreadable dump is an :class:`EquivError`,
    never a run that goes on to prove."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError) as exc:
        raise EquivError(
            f"the opaque-instance check wrote no readable design JSON for "
            f"{label} ({exc})"
        ) from exc
    return document if isinstance(document, dict) else {}


def _instance_diagnostics(
    gold: dict[str, Any], gate: dict[str, Any], designs: dict[str, str]
) -> list[dict[str, str]]:
    """One ``opaque_cell_unprovable`` diagnostic per side that instantiates a
    declared blackbox, gold first, each naming that side's first instance."""
    found = {
        label: _opaque_instance(_load_design(designs[label], label), side["top"])
        for label, side in (("gold", gold), ("gate", gate))
    }
    diagnostics: list[dict[str, str]] = []
    for label, other in (("gold", "gate"), ("gate", "gold")):
        instance = found[label]
        if instance is None:
            continue
        message = _unprovable_message(f"{label}.{instance[0]}", instance[1])
        if found[other] is None:
            message += f"; {other} instantiates no declared blackbox"
        diagnostics.append(_unprovable_diagnostic(message))
    return diagnostics


def _opaque_instance(design: Any, top: str) -> tuple[str, str] | None:
    """The first instance of a blackbox module under ``top`` in a Yosys design
    JSON, as ``(instance path, module)``, or ``None``.

    The walk follows module instantiations out from the top, breadth first
    and in sorted name order, so an instance in a submodule is reported by its
    path (``u_sub.u_m``) and a module nothing instantiates is ignored. A
    module is entered once whatever the design, however many times it is
    instantiated. A parameterised module is reported by the name it was
    declared with, without Yosys's ``$paramod`` suffix.
    """
    modules = design.get("modules") if isinstance(design, dict) else None
    if not isinstance(modules, dict):
        return None
    queue: deque[tuple[str, str]] = deque([(top, "")])
    entered = {top}
    while queue:
        module, prefix = queue.popleft()
        nested: list[tuple[str, str]] = []
        for name, cell_type in _cells(modules.get(module)):
            target = modules.get(cell_type)
            if _is_blackbox(target):
                return f"{prefix}{name}", cell_type.split("$paramod", 1)[0]
            if isinstance(target, dict) and cell_type not in entered:
                entered.add(cell_type)
                nested.append((cell_type, f"{prefix}{name}."))
        queue.extend(nested)
    return None


def _cells(definition: Any) -> list[tuple[str, str]]:
    """``(name, type)`` of a module's cells, by sorted name, for any shape."""
    cells = definition.get("cells") if isinstance(definition, dict) else None
    if not isinstance(cells, dict):
        return []
    return [
        (name, str(cell.get("type")))
        for name in sorted(cells)
        if isinstance(cell := cells[name], dict)
    ]


def _is_blackbox(module: Any) -> bool:
    """Whether a design-JSON module carries any blackbox-like attribute:
    ``blackbox``, ``whitebox`` or ``lib_whitebox``. ``flatten`` keeps an
    instance of a ``whitebox`` module in place just as it does a
    ``blackbox`` one, and ``read_verilog -lib`` leaves such a stub without
    ``blackbox``. The attribute's value is not read -- ``(* blackbox=0 *)``
    in a declared file is still read empty -- so presence fails safe."""
    attributes = module.get("attributes") if isinstance(module, dict) else None
    names = ("blackbox", "whitebox", "lib_whitebox")
    return isinstance(attributes, dict) and any(name in attributes for name in names)


def add_check_elapsed(report: dict[str, Any], elapsed_s: float) -> dict[str, Any]:
    """``report`` with the opaque check's own Yosys seconds added to its
    ``elapsed_s``: they ran in this invocation, so the envelope counts them
    (a resumed run that adopts an ``all_proven`` record reports ``0.0`` of
    its own)."""
    return {**report, "elapsed_s": round(report["elapsed_s"] + elapsed_s, 3)}


def opaque_stop_report(
    report_ctx: _SequentialReportContext,
) -> tuple[dict[str, Any] | None, float]:
    """The ``"yosys-sequential"`` engine's use of :func:`opaque_check`:
    ``(report, elapsed_s)``, the report ``None`` when the proof may be built.

    It runs before the stage record is read, so a record committed before the
    check existed -- ``all_proven``, for a design that has an instance -- is
    never adopted into ``"equivalent"``. A stopped report keeps the engine's
    envelope and names the check's own script and log as the run's artifacts:
    no stage ran and none was written.
    """
    assert report_ctx.yosys_binary is not None
    stop = opaque_check(
        report_ctx.gold,
        report_ctx.gate,
        report_ctx.output_dir,
        report_ctx.timeout_s,
        report_ctx.yosys_binary,
    )
    if not stop.diagnostics:
        return None, stop.elapsed_s
    stopped = replace(
        report_ctx,
        stage1_script_path=stop.script_path,
        stage1_log_path=stop.log_path,
        netlist_path="",  # not an earlier run's netlist left in the directory
    )
    report = stopped.build(
        status="inconclusive",
        elapsed_s=stop.elapsed_s,
        counterexample=None,
        diagnostics=stop.diagnostics,
    )
    return report, stop.elapsed_s
