"""A proof that stops at a declared opaque module (issue #9652).

An unmodelled blackbox makes a proof inconclusive. A named cut (issue #10869)
validates one macro on both sides and exposes its pins before optimization;
a list of names cuts several at once (issue #11639). Every proof stage
consumes those prepared designs. The solver shares the macro outputs and
compares its inputs under the same-macro assumption.
"""

from __future__ import annotations

import copy
import os
import re
import tempfile
from dataclasses import replace
from pathlib import Path
from time import monotonic as _clock
from typing import Any

from ._report_verify import get_path
from ._yosys_error_messages import yosys_error_message
from ._yosys_script import yosys_path_token
from .equiv_artifacts import publish_cut_design
from .equiv_errors import EquivError
from .equiv_fsm_encoding import FSM_ENCODING_FIELD
from .equiv_opaque_interface import (
    DesignDump,
    Interface,
    check_port_map,
    load_modules,
    matching_interface,
    read_elaboration,
    read_side,
    verify_cut_ports,
)
from .equiv_opaque_multi import (
    check_selection,
    cut_echo,
    match_wires,
    normalize_selection,
    request_key,
    selection_key,
)
from .equiv_opaque_parameters import CUT_FIELD
from .equiv_opaque_scripts import (
    STORED,
    dump_paths,
    expose_lines,
    inspect_lines,
    probe_lines,
    write_script,
)
from .equiv_opaque_sources import (
    PlanningInputs,
    capture_declarations,
    check_declarations,
    frontend_error,
    isolated_cwd,
    probe_reads,
    refuse_ambiguous_feedback,
)
from .equiv_opaque_types import refuse_two_state
from .equiv_yosys import (
    OPAQUE_CUT_READY,
    _run_yosys_subprocess,
    _side_read_lines,
    _write_yosys_log,
)

#: Yosys's refusal to model a cell: ``<name>`` is the (miter-prefixed)
#: instance, ``<type>`` the module it instantiates.
_NO_SAT_MODEL_RE = re.compile(r"No SAT model available for cell (\S+) \((\S+)\)")

#: The side fields that declare an opaque module.
_BLACKBOX_KEYS = ("blackbox_verilog", "blackbox_liberty")

_CUT_ENGINE = "yosys-sequential"
_PLAN_NAME = "equiv_opaque_cut"
_PROBE_NAME = "equiv_opaque_cut_probe"


class _PlanningBudget:
    """One wall-clock budget for Python validation and every planning run."""

    def __init__(self, timeout_s: float) -> None:
        self.start = _clock()
        self.timeout_s = timeout_s

    def remaining(self, phase: str) -> float:
        remaining = self.timeout_s - (_clock() - self.start)
        if remaining <= 0:
            raise EquivError(
                f"{CUT_FIELD}: planning exhausted its timeout before {phase}"
            )
        return remaining


def opaque_cell_diagnostic(
    stdout: str, stderr: str, gold: dict[str, Any], gate: dict[str, Any]
) -> dict[str, str] | None:
    """Return ``opaque_cell_unprovable`` for Yosys's failure to model a
    declared opaque instance. Other failures remain application errors.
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
    the validated design the proof consumes, its digest, the same design
    before ``opt -noff`` and the selection key the fingerprint compares
    (attributes, so that only the echo itself enters the report)."""

    def __init__(
        self, echo: dict[str, Any], design: str, sha256: str, stored: str | None = None
    ) -> None:
        super().__init__(echo)
        self.design, self.sha256, self.stored = design, sha256, stored
        self.selection = selection_key(echo)


def opaque_cut_checks(
    committed: dict[str, Any], request_doc: dict[str, Any]
) -> list[dict[str, Any]]:
    """The cheap-mode ``checks[]`` entries for the cut (issue #10869):
    ``gold.opaque_cut`` and ``gate.opaque_cut``, each the committed report's
    own ``gold``/``gate`` echo of the selection against the value this
    request gives -- one instance name, or the names of a list in order
    (issue #11639).

    The selection is a request value, not a file, so no content hash covers
    it -- the rule ``defines``/``parameters`` follow (issue #9668). A report
    or request that carries no cut contributes nothing on that side, so a
    request without ``opaque_cut`` keeps its payload unchanged; a value on
    only one side reports ``drifted`` naming ``<side>.opaque_cut``. An
    explicit ``null`` is a value, not an omission: a run would reject it.
    """
    selected = request_doc.get("opaque_cut")
    given = "opaque_cut" in request_doc
    actual = request_key(selected)
    checks = []
    for label in ("gold", "gate"):
        recorded = get_path(committed, (label, "opaque_cut"))
        if recorded is None and not given:
            continue
        expected = selection_key(recorded)
        checks.append(
            {
                "field": f"{label}.opaque_cut",
                "expected": expected,
                "actual": actual,
                "match": given == (recorded is not None) and expected == actual,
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

    Read each selected cell from the flattened design before memory mapping
    or cleanup. Derive a parameterized macro separately to check its
    effective interface. Evert exactly those cells in each validated
    snapshot, then check the exported proof ports after optimization. Every
    proof stage consumes the resulting RTLIL, named by content and
    fingerprinted for resume. It is also published as it was before
    optimization, so a duplicate proof can inspect the stored registers.
    Other planning files stay private to this call. Return the elapsed
    planning time and the input revision it validated.
    """
    if "opaque_cut" not in request_doc:
        return 0.0, None
    budget = _PlanningBudget(timeout_s)
    shape, names = normalize_selection(request_doc["opaque_cut"])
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
        revision = _plan_in(
            work_dir,
            output_dir,
            shape,
            names,
            {"gold": gold, "gate": gate},
            port_map or {},
            budget,
            yosys_binary,
        )
    return timeout_s - budget.remaining("stage 1"), revision


def _plan_in(
    work_dir: str,
    output_dir: str,
    shape: str,
    names: list[str],
    sides: dict[str, dict[str, Any]],
    port_map: dict[str, str],
    budget: _PlanningBudget,
    yosys_binary: str,
) -> PlanningInputs:
    paths = {label: dump_paths(work_dir, _PLAN_NAME, label) for label in sides}
    originals = {
        label: os.path.join(work_dir, f"{_PLAN_NAME}_{label}_original.json")
        for label in sides
    }
    revision = PlanningInputs(sides, work_dir, output_dir)
    captured = {"gold": revision.inputs.gold, "gate": revision.inputs.gate}
    logs: dict[str, list[Path]] = {}
    log_tokens: set[str] = set()
    lines: list[str] = []
    for label, side in captured.items():
        budget.remaining(f"capturing {label} declarations")
        reads, logs[label] = capture_declarations(
            _side_read_lines(side), work_dir, label
        )
        log_tokens.update(map(yosys_path_token, logs[label]))
        lines.extend(reads)
        lines.extend(
            inspect_lines(side, label, port_map, originals[label], paths[label])
        )
    _run_plan(lines, _PLAN_NAME, work_dir, budget, yosys_binary)
    # A header or data file which only the frontend can discover had no
    # before-read identity. Repeat the read under its newly recorded identity.
    if revision.discover(_PLAN_NAME, log_tokens):
        _run_plan(lines, _PLAN_NAME, work_dir, budget, yosys_binary)
        revision.verify(_PLAN_NAME, log_tokens)
    for label, side in captured.items():
        budget.remaining(f"checking {label} declarations")
        refuse_two_state(_side_read_lines(side), logs[label], label)
    if port_map:
        check_port_map(port_map, originals, sides)
    interfaces = _read_interfaces(paths, sides, names, logs, budget)
    _probe_interfaces(
        work_dir, names, captured, interfaces, logs, revision, budget, yosys_binary
    )
    ports = {}
    for name in names:
        budget.remaining(f"matching interfaces for '{name}'")
        ports[name] = matching_interface(
            name, {label: interfaces[label][name] for label in sides}
        )
    ready = _expose_cut(
        work_dir, output_dir, names, sides, paths, interfaces, budget, yosys_binary
    )
    plan = cut_echo(shape, names, interfaces["gold"], ports)
    for label, side in sides.items():
        cut = CutPlan(copy.deepcopy(plan), *ready[label])
        side["opaque_cut"] = captured[label]["opaque_cut"] = cut
    return revision


def _read_interfaces(
    paths: dict[str, tuple[str, str]],
    sides: dict[str, dict[str, Any]],
    names: list[str],
    logs: dict[str, list[Path]],
    budget: _PlanningBudget,
) -> dict[str, dict[str, Interface]]:
    dumps = {}
    interfaces: dict[str, dict[str, Interface]] = {}
    for label, side in sides.items():
        budget.remaining(f"loading the {label} snapshot")
        dump = dumps[label] = DesignDump(paths[label], label)
        checked: set[tuple[str, bool]] = set()
        interfaces[label] = selected = {}
        for name in names:
            budget.remaining(f"validating '{name}' on {label}")
            selected[name] = _read_interface(
                dump, side["top"], name, logs[label], checked
            )
    # A path between two cut macros is visible only across the selection.
    wires = {}
    for label, side in sides.items():
        budget.remaining(f"checking cross-instance wires on {label}")
        wires[label] = check_selection(dumps[label], side["top"], interfaces[label])
        if wires[label] or any(iface.feedback for iface in interfaces[label].values()):
            refuse_ambiguous_feedback(logs[label], label)
    match_wires(wires["gold"], wires["gate"])
    return interfaces


def _expose_cut(
    work_dir: str,
    output_dir: str,
    names: list[str],
    sides: dict[str, dict[str, Any]],
    paths: dict[str, tuple[str, str]],
    interfaces: dict[str, dict[str, Interface]],
    budget: _PlanningBudget,
    yosys_binary: str,
) -> dict[str, tuple[str, str, str]]:
    """Export and verify the exact snapshots the proof stages will consume."""
    lines = []
    for label, side in sides.items():
        lines.extend(expose_lines(work_dir, label, side["top"], paths[label][1], names))
    _run_plan(lines, OPAQUE_CUT_READY, work_dir, budget, yosys_binary)
    ready: dict[str, tuple[str, str, str]] = {}
    for label, side in sides.items():
        budget.remaining(f"loading the exported {label} snapshot")
        ready_json, ready_il = dump_paths(work_dir, OPAQUE_CUT_READY, label)
        module = load_modules(ready_json, label).get(side["top"], {})
        for name in names:
            budget.remaining(f"checking the exported ports for '{name}' on {label}")
            verify_cut_ports(module, name, label, interfaces[label][name])
        budget.remaining(f"publishing the exported {label} snapshot")
        stored_il = dump_paths(work_dir, STORED, label)[1]
        stored = publish_cut_design(stored_il, output_dir, f"{label}_stored")[0]
        ready[label] = (*publish_cut_design(ready_il, output_dir, label), stored)
    return ready


def _probe_interfaces(
    work_dir: str,
    names: list[str],
    sides: dict[str, dict[str, Any]],
    interfaces: dict[str, dict[str, Interface]],
    logs: dict[str, list[Path]],
    revision: PlanningInputs,
    budget: _PlanningBudget,
    yosys_binary: str,
) -> None:
    """Derive every probed instance's module from its cell's overrides and
    replace its interface with the elaborated one (issue #11639: one probe
    run per side, holding each probed cell). A parameterless instance has no
    probe and keeps its declared interface."""
    probed: dict[str, list[str]] = {}
    for label in sides:
        if selected := [n for n in names if interfaces[label][n].probe]:
            probed[label] = selected
    if not probed:
        return
    lines = probe_lines(
        {
            label: probe_reads(_side_read_lines(sides[label]), logs[label])
            for label in probed
        },
        {
            label: [interfaces[label][n] for n in selected]
            for label, selected in probed.items()
        },
        work_dir,
        _PROBE_NAME,
    )
    _run_plan(lines, _PROBE_NAME, work_dir, budget, yosys_binary)
    revision.verify(_PROBE_NAME)
    for label, selected in probed.items():
        budget.remaining(f"loading the {label} parameter probe")
        dump = DesignDump(dump_paths(work_dir, _PROBE_NAME, label), label)
        for name in selected:
            budget.remaining(f"reading parameters for '{name}' on {label}")
            interfaces[label][name] = read_elaboration(
                interfaces[label][name], dump, name
            )


def _read_interface(
    dump: DesignDump,
    top: str,
    instance: str,
    logs: list[Path],
    checked: set[tuple[str, bool]],
) -> Interface:
    interface = read_side(dump, top, instance)
    # The checked arguments belong to the module, not the instance: before the
    # probe, ``parameters`` is every declared parameter, overridden or not.
    declaration = (interface.module, bool(interface.probe))
    if interface.from_verilog:
        if declaration not in checked:
            check_declarations(
                logs,
                interface.module,
                set(interface.ports),
                interface.parameters,
                freeze=bool(interface.probe),
            )
            checked.add(declaration)
    elif interface.probe:
        raise EquivError(
            f"{CUT_FIELD}: cannot validate parameters of Liberty cell "
            f"'{interface.module}'"
        )
    return interface


def _run_plan(
    lines: list[str],
    name: str,
    output_dir: str,
    budget: _PlanningBudget,
    yosys_binary: str,
) -> None:
    """Run and log a script within the time left after preparing its inputs."""
    script_path = os.path.join(output_dir, f"{name}.ys")
    write_script(script_path, "\n".join(lines) + "\n")
    deps = f"{script_path}.d" if name in (_PLAN_NAME, _PROBE_NAME) else None
    if deps:
        # A verified reread must produce its own dependency evidence.
        write_script(deps, "")
    cwd = isolated_cwd(output_dir)
    timeout_s = budget.remaining(name)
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
    budget.remaining(f"reading {name} results")
