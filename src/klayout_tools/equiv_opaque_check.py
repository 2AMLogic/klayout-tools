"""Find opaque instances before Yosys can optimize them away (#10887, #10911).

A request that declares a blackbox is checked before any proof. A blackbox can
also come from the sources themselves (inline, included, or an empty module):
every proof script stops at such an instance (:data:`~klayout_tools.equiv_yosys.
INSTANCE_GUARD`) and :func:`guard_stop` then runs the same check.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from ._provenance import content_hash, content_hash_bytes
from ._yosys_error_messages import yosys_error_message
from ._yosys_script import yosys_path_token
from .equiv_aux import (
    REVISION_ATTEMPTS,
    DependencyRevision,
    dependency_revision,
)
from .equiv_errors import EquivError
from .equiv_yosys import (
    INSTANCE_GUARD,
    _run_yosys_subprocess,
    _side_read_lines,
    _write_yosys_log,
    _YosysRunResult,
)

#: Yosys's refusal to model a cell: ``<name>`` is the (miter-prefixed)
#: instance, ``<type>`` the module it instantiates.
_NO_SAT_MODEL_RE = re.compile(r"No SAT model available for cell (\S+) \((\S+)\)")

#: How Yosys reports that :data:`INSTANCE_GUARD` aborted a script.
_GUARD_TRIPPED = "selection is not empty: " + INSTANCE_GUARD.removeprefix(
    "select -assert-none "
)

#: The side fields that declare an opaque module.
_BLACKBOX_KEYS = ("blackbox_verilog", "blackbox_liberty")

#: Set on each module of a declared library after hierarchy elaboration.
DECLARED_BLACKBOX_ATTR = "klt_declared_blackbox"


def new_declaration_marker() -> str:
    """A frontend attribute reserved for this elaboration's library reads."""
    return f"{DECLARED_BLACKBOX_ATTR}_{uuid4().hex}"


def declaration_marker_lines(marker: str) -> list[str]:
    """Canonicalize declaration origin after parameter derivation.

    A source's own attributes can survive in the frontend AST even after
    `setattr` unsets them on the initial RTLIL module. Give library reads a
    fresh marker, then clear any source-supplied canonical marker and replace
    the fresh one only after hierarchy. The RTLIL dumps can still name the
    fresh marker: see :func:`normalize_declaration_marker`.
    """
    return [
        f"setattr -mod -unset {DECLARED_BLACKBOX_ATTR} =A:{DECLARED_BLACKBOX_ATTR}",
        f"setattr -mod -set {DECLARED_BLACKBOX_ATTR} 1 -unset {marker} =A:{marker}",
    ]


def normalize_declaration_marker(paths: Iterable[str], marker: str) -> None:
    """Give ``marker`` a fixed name in the RTLIL dumps at ``paths``.

    Newer Yosys writes a string table that still lists an unset attribute, and
    keeps it through ``read_rtlil``. A per-run name there would change the
    digest of unchanged inputs (#11935). Dumps without it are not rewritten.
    """
    fresh = marker.encode()
    fixed = f"{DECLARED_BLACKBOX_ATTR}_{'0' * 32}".encode()
    for path in paths:
        try:
            data = Path(path).read_bytes()
            if fresh in data:
                Path(path).write_bytes(data.replace(fresh, fixed))
        except FileNotFoundError:
            continue  # ``design_hash`` and the proof report a missing dump.
        except OSError as exc:
            raise EquivError(f"could not normalize design '{path}': {exc}") from exc


def _declares_blackbox(gold: dict[str, Any], gate: dict[str, Any]) -> bool:
    """Whether either side declares an opaque module."""
    return any(side.get(key) for side in (gold, gate) for key in _BLACKBOX_KEYS)


def _unprovable_message(cell: str, cell_type: str, subject: str = "") -> str:
    """Why a declared blackbox ends the proof: instantiated as ``cell``, or
    named by ``subject`` when it is not an instance."""
    subject = subject or f"cell '{cell}' instantiates"
    return (
        f"{subject} '{cell_type}', a declared "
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
    lets the proof proceed, reading ``designs``: each side as the check
    inspected it."""

    elapsed_s: float
    script_path: str
    log_path: str
    diagnostics: list[dict[str, str]]
    designs: dict[str, str] = field(default_factory=dict)

    def proof_sides(
        self, gold: dict[str, Any], gate: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """``gold`` and ``gate`` as the proof reads them. A second read of the
        sources could resolve an ``include`` or ``$readmem`` to another file."""
        if not self.designs:
            return gold, gate
        return (
            {**gold, "checked_design": self.designs["gold"]},
            {**gate, "checked_design": self.designs["gate"]},
        )

    def design_hash(self) -> str | None:
        """Digest of the inspected designs for a sequential report that needs
        an elaboration hash when an opaque instance stops the proof."""
        digests = [content_hash(path) for path in self.designs.values()]
        if not digests or None in digests:
            return None
        return content_hash_bytes("\n".join(map(str, digests)).encode())


def opaque_check(
    gold: dict[str, Any],
    gate: dict[str, Any],
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
    *,
    sequential: bool = False,
    private_root: str | None = None,
    run_yosys: Callable[..., Any] = _run_yosys_subprocess,
    instance_found: bool = False,
) -> OpaqueStop:
    """Check both sides before optimization can drop an unused macro (#10887).

    Only a request with a declaration, or one whose proof found an instance
    (``instance_found``), needs these extra Yosys runs: two reads of both
    sides, sharing one timeout. The first discovers dependencies, the second
    validates their identities and supplies the proof's designs. A cut instead
    uses the planner's own dump (:func:`check_planned_instances`).
    """
    # The workspace publishes only the current engine's artifacts.
    stem = os.path.join(
        output_dir, "equiv_seq_opaque" if sequential else "equiv_opaque"
    )
    script_path = f"{stem}.ys"
    log_path = f"{stem}.log"
    if not (instance_found or _declares_blackbox(gold, gate)):
        return OpaqueStop(0.0, script_path, log_path, [])
    dumps = {label: f"{stem}_{label}.json" for label in ("gold", "gate")}
    designs = {label: f"{stem}_{label}.il" for label in ("gold", "gate")}
    lines: list[str] = []
    marker = new_declaration_marker()
    for label, side in (("gold", gold), ("gate", gate)):
        lines += _side_read_lines(side, marker=marker)
        lines += [
            f"hierarchy -check -top {side['top']}",
            *declaration_marker_lines(marker),
            "proc",
            f"write_json {yosys_path_token(dumps[label])}",
            f"write_rtlil {yosys_path_token(designs[label])}",
            "design -reset",
        ]
    run = _read_stable_pair(
        lines,
        script_path,
        log_path,
        output_dir,
        timeout_s,
        yosys_binary,
        [*dumps.values(), *designs.values()],
        private_root,
        run_yosys,
    )
    elapsed_s = run.elapsed_s
    stop = OpaqueStop(elapsed_s, script_path, log_path, [], designs)
    if run.timed_out:
        message = (
            f"yosys (opaque-instance check) did not complete within {timeout_s}s "
            "(process killed) -- proof is inconclusive, not 'equivalent'"
        )
        timeout = {"severity": "error", "code": "process_timeout", "message": message}
        return replace(stop, diagnostics=[timeout], designs={})
    if run.returncode != 0:
        raise EquivError(yosys_error_message(run.stdout, run.stderr, run.returncode))
    normalize_declaration_marker(designs.values(), marker)
    return replace(stop, diagnostics=_instance_diagnostics(gold, gate, dumps))


def guard_stop(
    run: Any, check: Callable[..., OpaqueStop], elapsed_s: float
) -> OpaqueStop | None:
    """The stop for a proof :data:`INSTANCE_GUARD` aborted, else ``None``.

    ``check`` is :func:`opaque_check` bound to the proof's own arguments, and
    ``elapsed_s`` the time already spent, the aborted ``run`` included.
    """
    if run.returncode == 0 or _GUARD_TRIPPED not in f"{run.stderr}\n{run.stdout}":
        return None
    stop = check(instance_found=True)
    if not stop.diagnostics:  # The sources no longer hold what the proof read.
        raise EquivError(_CHANGED_INPUT)
    return replace(stop, elapsed_s=round(elapsed_s + stop.elapsed_s, 3))


_CHANGED_INPUT = (
    "an equivalence input changed during the opaque-instance check: "
    "the two reads did not validate the same inputs and designs"
)


def _read_stable_pair(
    lines: list[str],
    script_path: str,
    log_path: str,
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
    artifacts: list[str],
    private_root: str | None,
    run_yosys: Callable[..., Any],
) -> _YosysRunResult:
    """Discover first, then require a read with stable input identities.

    Equal elaboration dumps alone cannot establish consistency: a writer
    could repeat the same edit between gold and gate in both passes. A
    validating read must open only the discovered files, whose identities
    and path resolution have stayed stable since before that read.
    """
    previous: DependencyRevision | None = None
    discovered: list[str | None] = []
    elapsed_s = 0.0
    # Keep raw -E files away from script/log artifact path restoration: these
    # must name the paths Yosys opened, including private mirrored inputs.
    with TemporaryDirectory(prefix="opaque-deps-", dir=output_dir) as scratch:
        # Directory stamps can be unrelated to the input files (e.g. other
        # processes created entries at two adjacent levels). Retry a bounded
        # number of times within the same timeout; never accept an unstable read.
        for attempt in range(REVISION_ATTEMPTS):
            deps = Path(scratch) / f"{attempt}.d"
            _write_script(script_path, lines)
            run = run_yosys(
                script_path, max(timeout_s - elapsed_s, 0.001), yosys_binary, str(deps)
            )
            _write_yosys_log(log_path, run)
            elapsed_s = round(elapsed_s + run.elapsed_s, 3)
            if run.timed_out or run.returncode != 0:
                return replace(run, elapsed_s=elapsed_s)
            revision = dependency_revision(
                deps, script_path, "opaque-instance check", private_root
            )
            digests = [content_hash(path) for path in artifacts]
            if previous is None:
                discovered = digests
            elif revision.files != previous.files or digests != discovered:
                raise EquivError(_CHANGED_INPUT)
            elif revision.directories_held_since(previous):
                return replace(run, elapsed_s=elapsed_s)
            previous = revision
            if elapsed_s >= timeout_s:
                return replace(
                    run, timed_out=True, returncode=None, elapsed_s=elapsed_s
                )
    raise EquivError(_CHANGED_INPUT)


def check_planned_instances(
    sides: dict[str, dict[str, Any]],
    designs: dict[str, str],
    plan_stem: Path,
    output_dir: str,
    selected: frozenset[str],
) -> OpaqueStop | None:
    """Inspect the planner's hierarchy before flattening can erase a stub.

    Re-reading the original sources could observe a different include or memory
    file. Retain the planning evidence only when it explains a stopped proof.
    The caller already charges the planning time.
    """
    gold, gate = sides["gold"], sides["gate"]
    diagnostics = _instance_diagnostics(gold, gate, designs, selected)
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
    gold: dict[str, Any],
    gate: dict[str, Any],
    designs: dict[str, str],
    selected: frozenset[str] = frozenset(),
) -> list[dict[str, str]]:
    """Name the first unselected instance per side, gold first."""
    found = {}
    for label, side in (("gold", gold), ("gate", gate)):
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
        path, module = instance
        subject = "" if path else f"the top module of {label} is"
        message = _unprovable_message(f"{label}.{path}", module, subject)
        if found[other] is None:
            qualifier = "other " if selected else ""
            message += f"; {other} instantiates no {qualifier}declared blackbox"
        if path and not selected:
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
    design: Any, top: str, selected: frozenset[str] = frozenset(), separator: str = "."
) -> tuple[str, str] | None:
    """The first unselected blackbox under ``top``, as ``(path, module)`` or
    ``None``; the path is empty when ``top`` itself is one.

    The walk follows module instantiations out from the top, breadth first
    and in sorted name order, so an instance in a submodule is reported by its
    path and uninstantiated modules are ignored. Outside the selected paths
    every copy of a module holds the same instances, so it is visited once.
    Visit all prefixes of each selection, including escaped names (``a.b``).
    """
    modules = design.get("modules") if isinstance(design, dict) else None
    if not isinstance(modules, dict):
        return None
    if _is_blackbox(root := modules.get(top)):
        return "", _module_name(top, root)
    queue: deque[tuple[str, str]] = deque([(top, "")])
    remaining = set(selected)
    prefixes = {
        name[:i]
        for name in selected
        for i, char in enumerate(name)
        if char == separator
    }
    entered = set() if selected else {top}  # visited off the selected paths
    while queue:
        module, prefix = queue.popleft()
        for name, cell_type in _cells(modules.get(module)):
            target = modules.get(cell_type)
            path = f"{prefix}{name}"
            if _is_blackbox(target):
                if path in remaining:
                    # An escaped name can spell the same path as a nested cell.
                    remaining.remove(path)
                    continue
                return path, _module_name(cell_type, target)
            child_prefix = f"{path}{separator}"
            if path not in prefixes:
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


def _module_name(cell_type: str, module: Any) -> str:
    """The name a module was declared with. A parameter override derives a
    ``$paramod...`` type, whose ``hdlname`` keeps the original."""
    if cell_type.startswith("$paramod"):
        # ``write_json`` pads a string of only 0/1/x/z with a space.
        declared = str(_attributes(module).get("hdlname", "")).strip()
        return declared or cell_type
    return cell_type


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
