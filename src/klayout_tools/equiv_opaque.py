"""A proof that stops at a declared opaque module (issue #9652).

An unmodelled blackbox makes a proof inconclusive. A named cut (issue #10869)
validates one macro on both sides and exposes its pins before optimization.
Every proof stage consumes those prepared designs. The solver shares the
macro outputs and compares its inputs under the same-macro assumption.
"""

from __future__ import annotations

import copy
import hashlib
import os
import re
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from ._report_verify import get_path
from ._yosys_error_messages import yosys_error_message
from .equiv_errors import EquivError
from .equiv_flatten import flatten_command
from .equiv_fsm_encoding import FSM_ENCODING_FIELD
from .equiv_opaque_interface import (
    PROBE_MODULE,
    Interface,
    matching_interface,
    probe_source,
    read_elaboration,
    read_side,
    top_ports,
    verify_cut_ports,
)
from .equiv_opaque_parameters import CUT_FIELD
from .equiv_opaque_sources import (
    PlanningInputs,
    capture_declarations,
    check_declarations,
    frontend_error,
    isolated_cwd,
    probe_reads,
)
from .equiv_opaque_types import refuse_two_state
from .equiv_yosys import (
    OPAQUE_CUT_READY,
    _port_rename_lines,
    _run_yosys_subprocess,
    _side_read_lines,
    _write_yosys_log,
)

#: Yosys's refusal to model a cell: ``<name>`` is the (miter-prefixed)
#: instance, ``<type>`` the module it instantiates.
_NO_SAT_MODEL_RE = re.compile(r"No SAT model available for cell (\S+) \((\S+)\)")

#: The side fields that declare an opaque module.
_BLACKBOX_KEYS = ("blackbox_verilog", "blackbox_liberty")

#: A ``request.opaque_cut`` value, matched with :meth:`fullmatch`: a
#: *flattened* instance name -- simple Verilog identifiers joined by ``.`` or
#: ``/``, the two ``flatten_separator`` values (``u_sram``, ``u_a/u_sram``) --
#: so the value can carry neither a selection wildcard nor a command separator
#: into the ``expose -evert c:<name>`` line it is written to.
_INSTANCE_NAME_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_$]*(?:[./][A-Za-z_][A-Za-z0-9_$]*)*$"
)

_CUT_ENGINE = "yosys-sequential"
_PLAN_NAME = "equiv_opaque_cut"
_PROBE_NAME = "equiv_opaque_cut_probe"


def opaque_cell_diagnostic(
    stdout: str, stderr: str, gold: dict[str, Any], gate: dict[str, Any]
) -> dict[str, str] | None:
    """The ``opaque_cell_unprovable`` diagnostic for a failed Yosys run that
    stopped at an instance of a declared opaque module, else ``None``.

    Only a request that declared blackboxes on a side is reclassified: for any
    other request a "no SAT model" abort stays the application error it always
    was, so no existing run changes.
    """
    if not any(side.get(key) for side in (gold, gate) for key in _BLACKBOX_KEYS):
        return None
    for stream in (stderr, stdout):
        match = _NO_SAT_MODEL_RE.search(stream)
        if match:
            cell, cell_type = match.groups()
            return {
                "severity": "error",
                "code": "opaque_cell_unprovable",
                "message": (
                    f"cell '{cell}' instantiates '{cell_type}', a declared "
                    "blackbox with no logic model (a hard macro): the proof "
                    "cannot reason through it, so equivalence is neither "
                    "proven nor refuted -- inconclusive, not 'equivalent'"
                ),
            }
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
    return replace(report_ctx, stage1_completed=False).build(
        status="inconclusive",
        elapsed_s=elapsed_s,
        counterexample=None,
        diagnostics=diagnostics + [opaque],
        stage1_blacklist_path=blacklist_path,
    )


# --------------------------------------------------------------------------- #
# -- The opt-in named cut (issue #10869)
# --------------------------------------------------------------------------- #


class CutPlan(dict[str, Any]):
    """One side's ``opaque_cut`` report echo (the mapping itself), carrying
    the validated design the proof consumes and its digest (attributes, so
    that neither enters the report)."""

    def __init__(self, echo: dict[str, Any], design: str, sha256: str) -> None:
        super().__init__(echo)
        self.design = design
        self.sha256 = sha256


def opaque_cut_checks(
    committed: dict[str, Any], request_doc: dict[str, Any]
) -> list[dict[str, Any]]:
    """The cheap-mode ``checks[]`` entries for the cut (issue #10869):
    ``gold.opaque_cut`` and ``gate.opaque_cut``, each the committed report's
    own ``gold``/``gate`` echo of the selected instance against the value
    this request gives.

    The selection is a request value, not a file, so no content hash covers
    it -- the rule ``defines``/``parameters`` follow (issue #9668). A report
    or request that carries no cut contributes nothing on that side, so a
    request without ``opaque_cut`` keeps its payload unchanged; a value on
    only one side reports ``drifted`` naming ``<side>.opaque_cut``. An
    explicit ``null`` is a value, not an omission: a run would reject it.
    """
    selected = request_doc.get("opaque_cut")
    given = "opaque_cut" in request_doc
    checks = []
    for label in ("gold", "gate"):
        recorded = get_path(committed, (label, "opaque_cut"))
        if recorded is None and not given:
            continue
        expected = recorded.get("instance") if isinstance(recorded, dict) else None
        checks.append(
            {
                "field": f"{label}.opaque_cut",
                "expected": expected,
                "actual": selected,
                "match": given == (recorded is not None) and expected == selected,
            }
        )
    return checks


def plan_opaque_cut(
    request_doc: dict[str, Any],
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str] | None,
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
) -> tuple[float, PlanningInputs | None]:
    """Validate ``request.opaque_cut`` against both elaborated sides and arm
    the cut, before any proof is constructed (issue #10869).

    Read the selected cell from each flattened design before memory mapping or
    cleanup. Derive a parameterized macro separately to check its effective
    interface. Evert exactly that cell in each validated snapshot, then check
    the exported proof ports after optimization. Every proof stage consumes
    the resulting RTLIL, named by content and fingerprinted for resume.
    Other planning files stay private to this call. Return the time charged
    to the Yosys planning budget and the input revision it validated.
    """
    if "opaque_cut" not in request_doc:
        return 0.0, None
    instance = request_doc["opaque_cut"]
    if not isinstance(instance, str) or not _INSTANCE_NAME_RE.fullmatch(instance):
        raise EquivError(
            f"{CUT_FIELD} must be the flattened instance name of one declared "
            "blackbox instance -- simple Verilog identifiers joined by '.' "
            'or \'/\' (for example "u_sram" or "u_a.u_sram")'
        )
    if request_doc.get("engine") != _CUT_ENGINE:
        given = request_doc.get("engine") or 'the default "yosys"'
        raise EquivError(
            f'{CUT_FIELD} requires engine "{_CUT_ENGINE}"; this request '
            f"selects {given}, which does not support the cut"
        )
    if request_doc.get(FSM_ENCODING_FIELD) is not None:
        raise EquivError(
            f"{CUT_FIELD} cannot be combined with request.{FSM_ENCODING_FIELD}: "
            "the state-map reset proof does not support a cut"
        )

    try:
        work = tempfile.TemporaryDirectory(prefix=f"{_PLAN_NAME}_", dir=output_dir)
    except OSError as exc:
        raise EquivError(f"{CUT_FIELD} could not create a work dir: {exc}") from exc
    with work as work_dir:
        return _plan_in(
            work_dir,
            output_dir,
            instance,
            {"gold": gold, "gate": gate},
            port_map or {},
            timeout_s,
            yosys_binary,
        )


def _plan_in(
    work_dir: str,
    output_dir: str,
    instance: str,
    sides: dict[str, dict[str, Any]],
    port_map: dict[str, str],
    timeout_s: float,
    yosys_binary: str,
) -> tuple[float, PlanningInputs]:
    paths = {label: _dump_paths(work_dir, _PLAN_NAME, label) for label in sides}
    originals = {
        label: os.path.join(work_dir, f"{_PLAN_NAME}_{label}_original.json")
        for label in sides
    }
    revision = PlanningInputs(sides, work_dir, output_dir)
    captured = {"gold": revision.inputs.gold, "gate": revision.inputs.gate}
    logs: dict[str, list[Path]] = {}
    lines: list[str] = []
    for label, side in captured.items():
        reads, logs[label] = capture_declarations(
            _side_read_lines(side), work_dir, label
        )
        lines += reads
        lines += [
            f"hierarchy -check -top {side['top']}",
            # Keep assignments directional until the cut is validated.
            "insbuf",
            "proc -noopt -norom",  # Keep each 'case' recognisable as one.
            flatten_command(side),
            "opt_expr -keepdc t:$meminit*",  # Resolve constant memory init enables.
            "memory_collect",
            "insbuf",  # Include assignments introduced by lowering and flattening.
            *([f"write_json {originals[label]}"] if port_map else []),
            *_port_rename_lines(label, side["top"], port_map),
            *_dump_lines(paths[label]),
            "design -reset",
        ]
    elapsed = _run_plan(lines, _PLAN_NAME, work_dir, timeout_s, yosys_binary)
    # A header or data file which only the frontend can discover had no
    # before-read identity. Repeat the read under its newly recorded identity.
    if revision.discover(_PLAN_NAME):
        elapsed += _run_plan(
            lines, _PLAN_NAME, work_dir, timeout_s - elapsed, yosys_binary
        )
        revision.verify(_PLAN_NAME)
    for label, side in captured.items():
        refuse_two_state(_side_read_lines(side), logs[label], label)
    if port_map:
        _check_port_map(port_map, originals, sides)
    interfaces = {
        label: _read_interface(paths[label], side["top"], instance, label, logs[label])
        for label, side in sides.items()
    }

    probed = [label for label in sides if interfaces[label].probe]
    if probed:
        elapsed += _run_probe(
            {
                label: probe_reads(_side_read_lines(captured[label]), logs[label])
                for label in probed
            },
            {label: interfaces[label] for label in probed},
            work_dir,
            timeout_s - elapsed,
            yosys_binary,
        )
        revision.verify(_PROBE_NAME)
        for label in probed:
            dumps = _dump_paths(work_dir, _PROBE_NAME, label)
            interfaces[label] = read_elaboration(
                interfaces[label], *dumps, instance, label
            )

    ports = matching_interface(instance, interfaces)
    # Transform the exact snapshots just validated. All three proof stages
    # consume the resulting RTLIL, including when stage 1 retries refinement.
    lines = []
    for label, side in sides.items():
        lines += [
            f"read_rtlil {paths[label][1]}",
            f"select -module {side['top']}",
            f"select -assert-count 1 c:{instance}",
            f"expose -evert c:{instance}",
            "select -clear",
            "memory_map",
            "opt_clean",
            "opt -noff",
            *_dump_lines(_dump_paths(work_dir, OPAQUE_CUT_READY, label)),
            "design -reset",
        ]
    elapsed += _run_plan(
        lines, OPAQUE_CUT_READY, work_dir, timeout_s - elapsed, yosys_binary
    )
    ready: dict[str, tuple[str, str]] = {}
    for label, side in sides.items():
        ready_json, ready_il = _dump_paths(work_dir, OPAQUE_CUT_READY, label)
        verify_cut_ports(ready_json, side["top"], instance, label, interfaces[label])
        ready[label] = _publish_design(ready_il, output_dir, label)
    plan = {
        "instance": instance,
        "module": interfaces["gold"].module,
        "ports": {
            name: {"direction": direction, "width": width}
            for name, (direction, width) in sorted(ports.items())
        },
        "assumes_same_macro": True,
    }
    for label, side in sides.items():
        cut = CutPlan(copy.deepcopy(plan), *ready[label])
        side["opaque_cut"] = captured[label]["opaque_cut"] = cut
    return elapsed, revision


#: The directory part of the source path inside a Yosys-generated name
#: (``$xor$/work/gate.v:6$2``). The trailing ``:line$`` keeps a string
#: constant that merely looks like a path out of it.
_RTLIL_DIR_RE = re.compile(r'(?<=\$)/(?:[^\s/$"]*/)*(?=[^\s/$"]*:\d+\$)')
# Flatten preserves the original module and cell locations on $scopeinfo cells.
_RTLIL_LOCATION_RE = re.compile(r"\s*attribute \\(?:src|module_src|cell_src) ")


def _publish_design(path: str, output_dir: str, label: str) -> tuple[str, str]:
    """Move a validated design to a name taken from its content, so the proof
    stages and the resume fingerprint refer to exactly this one.

    The digest ignores source-location attributes and source directories: the same
    request checked out elsewhere must still resume.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().split("\n")
        text = "\n".join(
            _RTLIL_DIR_RE.sub("", line)
            for line in lines
            if not _RTLIL_LOCATION_RE.match(line)
        )
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        published = os.path.join(
            output_dir, f"{OPAQUE_CUT_READY}_{label}_{digest[:16]}.il"
        )
        os.replace(path, published)
    except (OSError, ValueError) as exc:
        raise EquivError(
            f"{CUT_FIELD} could not keep the validated {label} design: {exc}"
        ) from exc
    return published, digest


def _check_port_map(
    port_map: dict[str, str],
    originals: dict[str, str],
    sides: dict[str, dict[str, Any]],
) -> None:
    """With a cut, ``port_map`` may only rename top-level ports: renaming a
    cell would let a missing instance be supplied by another one."""
    ports = {
        label: top_ports(originals[label], side["top"], label)
        for label, side in sides.items()
    }
    for gate_name, gold_name in port_map.items():
        for label, name in (("gate", gate_name), ("gold", gold_name)):
            if name not in ports[label]:
                raise EquivError(
                    f"{CUT_FIELD}: request.port_map names '{name}', which is not "
                    f"a top-level port of {label} -- with a cut, port_map may "
                    "only rename top-level ports"
                )


def _dump_lines(paths: tuple[str, str]) -> list[str]:
    json_path, rtlil_path = paths
    return [f"write_json {json_path}", f"write_rtlil {rtlil_path}"]


def _dump_paths(output_dir: str, name: str, label: str) -> tuple[str, str]:
    """One side's ``(design JSON, RTLIL)`` dump paths for the run ``name``."""
    stem = os.path.join(output_dir, f"{name}_{label}")
    return f"{stem}.json", f"{stem}.il"


def _read_interface(
    paths: tuple[str, str], top: str, instance: str, label: str, logs: list[Path]
) -> Interface:
    interface = read_side(*paths, top, instance, label)
    if interface.from_verilog:
        check_declarations(
            logs,
            interface.module,
            set(interface.ports),
            interface.parameters,
            freeze=bool(interface.probe),
        )
    elif interface.probe:
        raise EquivError(
            f"{CUT_FIELD}: cannot validate parameters of Liberty cell "
            f"'{interface.module}'"
        )
    return interface


def _run_probe(
    reads: dict[str, list[str]],
    interfaces: dict[str, Interface],
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
) -> float:
    """Derive each macro from the captured Verilog and its cell's overrides."""
    lines: list[str] = []
    for label, interface in interfaces.items():
        source = os.path.join(output_dir, f"{_PROBE_NAME}_{label}_cell.il")
        _write_script(source, probe_source(interface.probe))
        lines += [
            *reads[label],
            f"read_rtlil {source}",
            f"hierarchy -top {PROBE_MODULE}",
            *_dump_lines(_dump_paths(output_dir, _PROBE_NAME, label)),
            "design -reset",
        ]
    return _run_plan(lines, _PROBE_NAME, output_dir, timeout_s, yosys_binary)


def _write_script(path: str, text: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        raise EquivError(f"could not write equiv script '{path}': {exc}") from exc


def _run_plan(
    lines: list[str],
    name: str,
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
) -> float:
    """Run one planning script and log it; returns its elapsed seconds."""
    if timeout_s <= 0:
        raise EquivError(f"{CUT_FIELD}: planning exhausted its timeout before {name}")
    script_path = os.path.join(output_dir, f"{name}.ys")
    _write_script(script_path, "\n".join(lines) + "\n")
    deps = f"{script_path}.d" if name in (_PLAN_NAME, _PROBE_NAME) else None
    if deps:
        # A verified reread must produce its own dependency evidence.
        _write_script(deps, "")
    cwd = isolated_cwd(output_dir)
    run = _run_yosys_subprocess(script_path, timeout_s, yosys_binary, deps, cwd)
    _write_yosys_log(os.path.join(output_dir, f"{name}.log"), run)
    if run.timed_out:
        raise EquivError(
            f"yosys ({CUT_FIELD} planning) did not complete within "
            f"{timeout_s:g}s (process killed) -- the cut could not be "
            "validated, so no proof was constructed"
        )
    if run.returncode != 0:
        stderr = run.stderr or frontend_error(output_dir)
        raise EquivError(yosys_error_message(run.stdout, stderr, run.returncode))
    return run.elapsed_s
