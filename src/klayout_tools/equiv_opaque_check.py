"""Find declared opaque instances before Yosys can optimize them away (#10887)."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ._verilog_params import yosys_filename
from ._yosys_error_messages import yosys_error_message
from .equiv_aux import _AUX_FILE_KEYS, _engine_files, _file_state, read_dependencies
from .equiv_errors import EquivError
from .equiv_yosys import (
    DECLARED_BLACKBOX_ATTR,
    _run_yosys_subprocess,
    _side_read_lines,
    _write_yosys_log,
)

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
    lets the proof proceed. ``read_states`` identifies the files the check read
    beyond the request's, which must not change before the proof ends."""

    elapsed_s: float
    script_path: str
    log_path: str
    diagnostics: list[dict[str, str]]
    read_states: dict[str, tuple[int, ...]] = field(default_factory=dict)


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
        lines += _side_read_lines(side, mark_declared=True)
        lines += [
            f"hierarchy -check -top {side['top']}",
            "proc",
            f"write_json {yosys_filename(designs[label])}",
            "design -reset",
        ]
    stop = _pinned_run(
        lines,
        OpaqueStop(0.0, script_path, log_path, []),
        _declared_states(gold, gate),
        timeout_s,
        yosys_binary,
        run_yosys,
    )
    if stop.diagnostics:
        return stop
    return replace(stop, diagnostics=_instance_diagnostics(gold, gate, designs))


def _declared_states(
    gold: dict[str, Any], gate: dict[str, Any]
) -> dict[str, tuple[int, ...]]:
    """The identity of each file the two sides name, before any read."""
    return {
        os.path.abspath(path): _file_state(path)
        for side in (gold, gate)
        for key in ("sources", *_AUX_FILE_KEYS)
        if side.get(key)
        for path in _engine_files(key, side[key])
        if os.path.exists(path)
    }


def _pinned_run(
    lines: list[str],
    stop: OpaqueStop,
    declared: dict[str, tuple[int, ...]],
    timeout_s: float,
    yosys_binary: str,
    run_yosys: Callable[..., Any],
) -> OpaqueStop:
    """Run the check until every file it opens was identified beforehand.

    A source can read a file the request does not declare (an `` `include `` or
    ``$readmem``), which the proof opens again. Yosys's dependency file names
    those; a run that finds a new one is discovery only and is repeated, and
    the caller verifies the recorded identities after the proof.
    """
    pinned = dict(declared)
    elapsed_s = 0.0
    script = os.path.abspath(stop.script_path)
    # A subdirectory: the input snapshot rewrites the paths in files that sit
    # beside the script.
    with tempfile.TemporaryDirectory(dir=os.path.dirname(script)) as scratch:
        deps = os.path.join(scratch, "check.d")
        while elapsed_s < timeout_s:
            # Written each time: the previous run's script was rewritten too.
            _write_script(script, lines)
            _write_script(deps, [])
            run = run_yosys(script, timeout_s - elapsed_s, yosys_binary, deps)
            elapsed_s = round(elapsed_s + run.elapsed_s, 3)
            _write_yosys_log(stop.log_path, run)
            if run.timed_out:
                break
            if run.returncode != 0:
                raise EquivError(
                    yosys_error_message(run.stdout, run.stderr, run.returncode)
                )
            opened = {str(path) for path in read_dependencies(Path(deps), "equiv")}
            new = opened - pinned.keys() - {script}
            if not new:
                found = {p: s for p, s in pinned.items() if p not in declared}
                return replace(stop, elapsed_s=elapsed_s, read_states=found)
            pinned.update((path, _file_state(path)) for path in sorted(new))
    message = (
        f"yosys (opaque-instance check) did not complete within {timeout_s}s "
        "(process killed) -- proof is inconclusive, not 'equivalent'"
    )
    return replace(
        stop,
        elapsed_s=elapsed_s,
        diagnostics=[
            {"severity": "error", "code": "process_timeout", "message": message}
        ],
    )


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
        design = _load_design(designs[label], label)
        found[label] = _opaque_instance(
            design,
            _root_module(design, label),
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


def _root_module(design: dict[str, Any], label: str) -> str:
    """The module Yosys elaborated as ``label``'s top.

    Read from the design, not the request: Yosys accepts other spellings of a
    name (``\\t``, ``t ``) than the dump keys it by, and a root that is not
    found would look like a design without instances.
    """
    roots = [
        name
        for name, module in design["modules"].items()
        if _is_set(_attributes(module).get("top"))
    ]
    if len(roots) != 1:
        raise EquivError(
            f"the opaque-instance check could not identify the top module of "
            f"{label} ({len(roots)} modules are marked as top)"
        )
    return roots[0]


def _opaque_instance(
    design: Any, top: str, selected: str = "", separator: str = "."
) -> tuple[str, str] | None:
    """The first unselected blackbox under ``top``, as ``(path, module)`` or ``None``.

    The walk follows module instantiations out from the top, breadth first
    and in sorted name order, so an instance in a submodule is reported by its
    path and uninstantiated modules are ignored. Outside the selected path
    every copy of a module holds the same instances, so it is visited once.
    Each instance along that path is visited, as escaped names (``a.b``) can
    make several of them prefixes of the selected one.
    Report the declared module name without Yosys's ``$paramod`` suffix.
    """
    modules = design.get("modules") if isinstance(design, dict) else None
    if not isinstance(modules, dict):
        return None
    queue: deque[tuple[str, str]] = deque([(top, "")])
    entered = set() if selected else {top}  # visited off the selected path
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
            if not selected.startswith(child_prefix):
                if cell_type in entered:
                    continue
                entered.add(cell_type)
            if isinstance(target, dict):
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


def _attributes(module: Any) -> dict[str, Any]:
    attributes = module.get("attributes") if isinstance(module, dict) else None
    return attributes if isinstance(attributes, dict) else {}


def _is_set(value: Any) -> bool:
    """Whether Yosys reads a design-JSON attribute value as true."""
    if isinstance(value, str) and value and set(value) <= set("01xz"):
        return "1" in value
    return bool(value)


def _is_blackbox(module: Any) -> bool:
    """Whether a design-JSON module has no logic a proof can use.

    Every module of a declared library carries :data:`DECLARED_BLACKBOX_ATTR`:
    ``-lib`` discards its body whatever its attributes say, ``(* blackbox=0 *)``
    included. Any other module is boxed only if Yosys reads ``blackbox`` or
    ``whitebox`` as set -- a zero-valued one on real RTL leaves it comparable.
    """
    attributes = _attributes(module)
    return DECLARED_BLACKBOX_ATTR in attributes or any(
        _is_set(attributes.get(name)) for name in ("blackbox", "whitebox")
    )
