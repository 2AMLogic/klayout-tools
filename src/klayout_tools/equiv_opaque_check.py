"""Find declared opaque instances before Yosys can optimize them away (#10887)."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ._verilog_params import yosys_filename
from ._yosys_error_messages import yosys_error_message
from .equiv_errors import EquivError
from .equiv_yosys import _run_yosys_subprocess, _side_read_lines, _write_yosys_log

#: Yosys's refusal to model a cell: ``<name>`` is the (miter-prefixed)
#: instance, ``<type>`` the module it instantiates.
_NO_SAT_MODEL_RE = re.compile(r"No SAT model available for cell (\S+) \((\S+)\)")

#: The side fields that declare an opaque module.
_BLACKBOX_KEYS = ("blackbox_verilog", "blackbox_liberty")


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


@dataclass(frozen=True)
class OpaqueStop:
    """Check evidence and time outside cut planning. An empty diagnostic list
    lets the proof proceed."""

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
    sequential: bool = False,
    run_yosys: Callable[..., Any] = _run_yosys_subprocess,
) -> OpaqueStop:
    """Check both sides before optimization can drop an unused macro (#10887).

    Only requests with a declaration need this extra Yosys run. It uses the
    same reads as the proof and a separate timeout. A cut instead uses the
    planner's own dump (:func:`check_planned_instances`).
    """
    # The workspace publishes only the current engine's artifacts.
    stem = os.path.join(
        output_dir, "equiv_seq_opaque" if sequential else "equiv_opaque"
    )
    script_path = f"{stem}.ys"
    log_path = f"{stem}.log"
    if not _declares_blackbox(gold, gate):
        return OpaqueStop(0.0, script_path, log_path, [])
    designs = {label: f"{stem}_{label}.json" for label in ("gold", "gate")}
    lines: list[str] = []
    for label, side in (("gold", gold), ("gate", gate)):
        lines += _side_read_lines(side)
        lines += [
            f"hierarchy -check -top {side['top']}",
            "proc",
            f"write_json {yosys_filename(designs[label])}",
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


def check_planned_instances(
    sides: dict[str, dict[str, Any]],
    designs: dict[str, str],
    plan_stem: Path,
    output_dir: str,
) -> OpaqueStop | None:
    """Inspect the planner's hierarchy before flattening can erase a stub.

    Re-reading the original sources could observe a different include or memory
    file. Retain the planning evidence only when it explains a stopped proof.
    The caller already charges the planning time.
    """
    gold, gate = sides["gold"], sides["gate"]
    if not _declares_blackbox(gold, gate):
        return None
    diagnostics = _instance_diagnostics(gold, gate, designs)
    if not diagnostics:
        return None
    stem = Path(output_dir) / "equiv_seq_opaque"
    script, log = stem.with_suffix(".ys"), stem.with_suffix(".log")
    try:
        for target in (script, log):
            shutil.copyfile(plan_stem.with_suffix(target.suffix), target)
    except OSError as exc:
        raise EquivError(f"could not retain opaque check evidence: {exc}") from exc
    return OpaqueStop(0.0, str(script), str(log), diagnostics)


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
    if not isinstance(document, dict) or not isinstance(document.get("modules"), dict):
        raise EquivError(
            f"the opaque-instance check wrote no design modules for {label}"
        )
    return document


def _instance_diagnostics(
    gold: dict[str, Any], gate: dict[str, Any], designs: dict[str, str]
) -> list[dict[str, str]]:
    """Name the first unselected instance per side, gold first."""
    has_cut = bool(gold.get("opaque_cut") or gate.get("opaque_cut"))
    found = {}
    for label, side in (("gold", gold), ("gate", gate)):
        selected = (side.get("opaque_cut") or {}).get("instance", "")
        found[label] = _opaque_instance(
            _load_design(designs[label], label),
            side["top"],
            selected,
            side.get("flatten_separator", "."),
        )
    diagnostics: list[dict[str, str]] = []
    for label, other in (("gold", "gate"), ("gate", "gold")):
        instance = found[label]
        if instance is None:
            continue
        message = _unprovable_message(f"{label}.{instance[0]}", instance[1])
        if found[other] is None:
            qualifier = "other " if has_cut else ""
            message += f"; {other} instantiates no {qualifier}declared blackbox"
        if not has_cut:
            message += (
                "; to prove the logic around one macro, use yosys-sequential "
                "with opaque_cut"
            )
        diagnostics.append(_unprovable_diagnostic(message))
    return diagnostics


def _opaque_instance(
    design: Any, top: str, selected: str = "", separator: str = "."
) -> tuple[str, str] | None:
    """The first unselected blackbox under ``top``, as ``(path, module)`` or ``None``.

    The walk follows module instantiations out from the top, breadth first
    and in sorted name order, so an instance in a submodule is reported by its
    path and uninstantiated modules are ignored. A module can be reached
    both along the selected path and outside it. Visit each case once so a
    cut in one copy cannot mask a macro in another, even in a shared DAG.
    Report the declared module name without Yosys's ``$paramod`` suffix.
    """
    modules = design.get("modules") if isinstance(design, dict) else None
    if not isinstance(modules, dict):
        return None
    queue: deque[tuple[str, str]] = deque([(top, "")])
    entered = {(top, bool(selected))}
    while queue:
        module, prefix = queue.popleft()
        for name, cell_type in _cells(modules.get(module)):
            target = modules.get(cell_type)
            path = f"{prefix}{name}"
            if _is_blackbox(target):
                if path == selected:
                    # An escaped name can spell the same path as a nested cell.
                    selected = ""
                    continue
                return path, cell_type.split("$paramod", 1)[0]
            child_prefix = f"{path}{separator}"
            key = (cell_type, selected.startswith(child_prefix))
            if isinstance(target, dict) and key not in entered:
                entered.add(key)
                queue.append((cell_type, child_prefix))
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
