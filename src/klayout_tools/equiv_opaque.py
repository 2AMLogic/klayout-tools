"""A proof that stops at a declared opaque module (issue #9652).

A side may declare modules it has no logic for (``blackbox_verilog`` /
``blackbox_liberty`` -- a hard macro, see
:func:`klayout_tools.equiv_report._resolve_side`). Elaboration then succeeds,
but the SAT / ``equiv_make`` proof cannot reason through such an instance and
Yosys aborts with ``No SAT model available for cell <name> (<type>)``. That
is not a tool failure: the honest answer is ``"inconclusive"``, naming the
opaque cell, never an ``EquivError`` and never ``"equivalent"``.

The opt-in named cut (issue #10869) is the way past that stop for one
instance: ``request.opaque_cut`` names it, :func:`plan_opaque_cut` validates
the match on both sides, replaces the instance with module ports, and checks
those ports on the prepared designs shared by all proof stages.
``equiv_make`` feeds each macro output from a shared input and compares every macro
input bit with the design's own outputs, so the verdict is relative to the
assumption that both sides instantiate the same macro.
"""

from __future__ import annotations

import copy
import os
import re
from typing import Any

from ._report_verify import get_path
from ._yosys_error_messages import yosys_error_message
from .equiv_errors import EquivError
from .equiv_opaque_interface import (
    PROBE_MODULE,
    Interface,
    matching_interface,
    probe_source,
    read_elaboration,
    read_side,
    verify_cut_ports,
)
from .equiv_opaque_parameters import CUT_FIELD, check_parameter_declarations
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
#: *flattened* instance name -- simple Verilog identifiers joined by ``.``
#: (``u_sram``, ``u_a.u_sram``) -- so the value can carry neither a selection
#: wildcard nor a separator into the ``expose -evert c:<name>`` line it is
#: written to.
_INSTANCE_NAME_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)*$"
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
    return report_ctx.build(
        status="inconclusive",
        elapsed_s=elapsed_s,
        counterexample=None,
        diagnostics=diagnostics + [opaque],
        stage1_blacklist_path=blacklist_path,
    )


# --------------------------------------------------------------------------- #
# -- The opt-in named cut (issue #10869)
# --------------------------------------------------------------------------- #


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
    only one side reports ``drifted`` naming ``<side>.opaque_cut``. Absence
    is ``null``, so no value a request can write (``{}``) reads as absent.
    """
    selected = request_doc.get("opaque_cut")
    checks: list[dict[str, Any]] = []
    for label in ("gold", "gate"):
        recorded = get_path(committed, (label, "opaque_cut"))
        if recorded is None and selected is None:
            continue
        expected = recorded.get("instance") if isinstance(recorded, dict) else None
        checks.append(
            {
                "field": f"{label}.opaque_cut",
                "expected": expected,
                "actual": selected,
                "match": expected == selected,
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
) -> float:
    """Validate ``request.opaque_cut`` against both elaborated sides and arm
    the cut, before any proof is constructed (issue #10869).

    Read the selected cell from each flattened design before memory mapping or
    cleanup. Derive a parameterized macro separately to check its effective
    interface. Evert exactly that cell in each validated snapshot, then check
    the exported proof ports after optimization. Every proof stage consumes
    the resulting RTLIL. Return the Yosys time charged to the planning budget.
    """
    instance = request_doc.get("opaque_cut")
    if instance is None:
        return 0.0
    if not isinstance(instance, str) or not _INSTANCE_NAME_RE.fullmatch(instance):
        raise EquivError(
            f"{CUT_FIELD} must be the flattened instance name of one declared "
            "blackbox instance -- simple Verilog identifiers joined by '.' "
            '(for example "u_sram" or "u_a.u_sram")'
        )
    if request_doc.get("engine") != _CUT_ENGINE:
        given = request_doc.get("engine") or 'the default "yosys"'
        raise EquivError(
            f'{CUT_FIELD} requires engine "{_CUT_ENGINE}"; this request '
            f"selects {given}, which does not support the cut"
        )

    sides = {"gold": gold, "gate": gate}
    paths = {label: _dump_paths(output_dir, _PLAN_NAME, label) for label in sides}
    lines: list[str] = []
    for label, side in sides.items():
        lines += [
            *_side_read_lines(side),
            f"hierarchy -check -top {side['top']}",
            "proc",
            "flatten",
            *_port_rename_lines(label, side["top"], port_map or {}),
            *_dump_lines(paths[label]),
            "design -reset",
        ]
    elapsed = _run_plan(lines, _PLAN_NAME, output_dir, timeout_s, yosys_binary)
    interfaces = {
        label: read_side(*paths[label], side["top"], instance, label)
        for label, side in sides.items()
    }

    probed = [label for label in sides if interfaces[label].probe]
    if probed:
        elapsed += _run_probe(
            {label: sides[label] for label in probed},
            {label: interfaces[label] for label in probed},
            output_dir,
            timeout_s - elapsed,
            yosys_binary,
        )
        for label in probed:
            dumps = _dump_paths(output_dir, _PROBE_NAME, label)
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
            *_dump_lines(_dump_paths(output_dir, OPAQUE_CUT_READY, label)),
            "design -reset",
        ]
    elapsed += _run_plan(
        lines, OPAQUE_CUT_READY, output_dir, timeout_s - elapsed, yosys_binary
    )
    for label, side in sides.items():
        ready_json, _ = _dump_paths(output_dir, OPAQUE_CUT_READY, label)
        verify_cut_ports(ready_json, side["top"], instance, label, interfaces[label])
    plan = {
        "instance": instance,
        "module": interfaces["gold"].module,
        "ports": {
            name: {"direction": direction, "width": width}
            for name, (direction, width) in sorted(ports.items())
        },
        "assumes_same_macro": True,
    }
    for side in sides.values():
        side["opaque_cut"] = copy.deepcopy(plan)
    return elapsed


def _dump_lines(paths: tuple[str, str]) -> list[str]:
    json_path, rtlil_path = paths
    return [f"write_json {json_path}", f"write_rtlil {rtlil_path}"]


def _dump_paths(output_dir: str, name: str, label: str) -> tuple[str, str]:
    """One side's ``(design JSON, RTLIL)`` dump paths for the run ``name``."""
    stem = os.path.join(output_dir, f"{name}_{label}")
    return f"{stem}.json", f"{stem}.il"


def _run_probe(
    sides: dict[str, Any],
    interfaces: dict[str, Interface],
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
) -> float:
    """Derive each side's macro from its instance's own parameter values.

    ``hierarchy`` leaves a blackbox instance's parameters unapplied, so each
    side reads its declarations again, deferred, next to a module holding only
    that cell. Returns the run's elapsed seconds.
    """
    lines: list[str] = []
    declaration_logs: dict[str, list[str]] = {}
    for label, side in sides.items():
        source = os.path.join(output_dir, f"{_PROBE_NAME}_{label}_cell.il")
        _write_script(source, probe_source(interfaces[label].probe))
        logs: list[str] = []
        declaration_logs[label] = logs
        for line in _side_read_lines(side):
            if line.startswith("read_verilog "):
                path = os.path.join(
                    output_dir, f"{_PROBE_NAME}_{label}_{len(logs)}.log"
                )
                logs.append(path)
                lines.append(f"tee -q -o {path} {_deferred(line)}")
            else:
                lines.append(line)
        lines += [
            f"read_rtlil {source}",
            f"hierarchy -top {PROBE_MODULE}",
            *_dump_lines(_dump_paths(output_dir, _PROBE_NAME, label)),
            "design -reset",
        ]
    elapsed = _run_plan(lines, _PROBE_NAME, output_dir, timeout_s, yosys_binary)
    for label, interface in interfaces.items():
        if interface.parameters:
            check_parameter_declarations(
                declaration_logs[label], interface.module, interface.parameters
            )
    return elapsed


def _deferred(line: str) -> str:
    """Defer elaboration, keeping the parameter wires and preprocessed declarations."""
    command, _, rest = line.partition(" ")
    defer = "" if "-defer" in rest.split() else "-defer "
    return f"{command} -pwires -ppdump {defer}{rest}"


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
    run = _run_yosys_subprocess(script_path, timeout_s, yosys_binary)
    _write_yosys_log(os.path.join(output_dir, f"{name}.log"), run)
    if run.timed_out:
        raise EquivError(
            f"yosys ({CUT_FIELD} planning) did not complete within "
            f"{timeout_s:g}s (process killed) -- the cut could not be "
            "validated, so no proof was constructed"
        )
    if run.returncode != 0:
        raise EquivError(yosys_error_message(run.stdout, run.stderr, run.returncode))
    return run.elapsed_s
