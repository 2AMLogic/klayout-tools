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
the match on both sides *before* any proof is built, and every proof script
then replaces the instance with module ports (``expose -evert``, see
:func:`klayout_tools.equiv_yosys._side_prep_lines`). ``equiv_make`` feeds each
macro output from one shared unconstrained input and compares every macro
input bit with the design's own outputs, so the verdict is relative to the
assumption that both sides instantiate the same macro.
"""

from __future__ import annotations

import copy
import json
import os
import re
from typing import Any

from ._report_verify import get_path
from ._yosys_error_messages import yosys_error_message
from .equiv_errors import EquivError
from .equiv_yosys import _run_yosys_subprocess, _side_prep_lines, _write_yosys_log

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

#: A parameter value a Yosys design JSON writes as a fully defined bit vector
#: (a string that merely looks like one is padded with a space).
_BIT_VECTOR_RE = re.compile(r"[01]+")

_CUT_FIELD = "request.opaque_cut"
_CUT_ENGINE = "yosys-sequential"
_PLAN_SCRIPT = "equiv_opaque_cut.ys"
_PLAN_LOG = "equiv_opaque_cut.log"
_PLAN_JSON = "equiv_opaque_cut_{}.json"
#: Ports the cut can turn into module ports; an ``inout`` has no shared-free
#: or compared counterpart and is refused.
_SUPPORTED_DIRECTIONS = ("input", "output")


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
    only one side reports ``drifted`` naming ``<side>.opaque_cut``.
    """
    selected = request_doc.get("opaque_cut")
    checks: list[dict[str, Any]] = []
    for label in ("gold", "gate"):
        recorded = get_path(committed, (label, "opaque_cut"))
        if recorded is None and selected is None:
            continue
        expected = (
            {} if not isinstance(recorded, dict) else recorded.get("instance", {})
        )
        actual = {} if selected is None else selected
        checks.append(
            {
                "field": f"{label}.opaque_cut",
                "expected": expected,
                "actual": actual,
                "match": expected == actual,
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

    Without ``opaque_cut`` this does nothing and returns ``0.0``. With it, one
    Yosys run elaborates each side exactly as the proof scripts will (minus
    the cut itself) and dumps its design as JSON; the named instance is then
    looked up on both sides and the two compared -- module, port names,
    directions, widths and parameter values (:func:`_matching_interface`) --
    and no instance port may be wider than the cut would expose
    (:func:`_side_interface`). Any such finding is an
    :class:`EquivError` naming ``request.opaque_cut``: a
    request-shape problem, like a missing ``blackbox_verilog`` file, not a
    proof outcome -- so nothing is constructed and ``"equivalent"`` is
    unreachable for it. Only the ``"yosys-sequential"`` engine builds its
    proof from the cut design; any other engine is refused the same way.

    On success both resolved sides gain ``opaque_cut`` (the plan:
    instance, module, ports and the ``assumes_same_macro`` assumption),
    which is what the report echoes, what ``stage_fingerprint`` keys the
    resume on, and what ``_side_prep_lines`` reads to emit the cut. Returns
    the planning pass's own elapsed seconds, which the caller adds to the
    envelope's ``elapsed_s``.
    """
    instance = request_doc.get("opaque_cut")
    if instance is None:
        return 0.0
    if not isinstance(instance, str) or not _INSTANCE_NAME_RE.fullmatch(instance):
        raise EquivError(
            f"{_CUT_FIELD} must be the flattened instance name of one declared "
            "blackbox instance -- simple Verilog identifiers joined by '.' "
            '(for example "u_sram" or "u_a.u_sram")'
        )
    if request_doc.get("engine") != _CUT_ENGINE:
        given = request_doc.get("engine") or 'the default "yosys"'
        raise EquivError(
            f'{_CUT_FIELD} requires engine "{_CUT_ENGINE}"; this request '
            f"selects {given}, which does not support the cut"
        )

    sides = (("gold", gold), ("gate", gate))
    json_paths = {
        label: os.path.join(output_dir, _PLAN_JSON.format(label)) for label, _ in sides
    }
    lines: list[str] = []
    for label, side in sides:
        # `_side_prep_lines` ends in `design -stash <label>_design`; the plan
        # has nothing to stash, and `write_json` must run before the stash
        # because a stash drops the blackbox modules whose ports it reads.
        prep = _side_prep_lines(label, side, port_map or {})
        lines += [*prep[:-1], f"write_json {json_paths[label]}", "design -reset"]
    script_path = os.path.join(output_dir, _PLAN_SCRIPT)
    try:
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise EquivError(
            f"could not write equiv script '{script_path}': {exc}"
        ) from exc

    run = _run_yosys_subprocess(script_path, timeout_s, yosys_binary)
    _write_yosys_log(os.path.join(output_dir, _PLAN_LOG), run)
    if run.timed_out:
        raise EquivError(
            f"yosys ({_CUT_FIELD} planning) did not complete within "
            f"{timeout_s}s (process killed) -- the cut could not be "
            "validated, so no proof was constructed"
        )
    if run.returncode != 0:
        raise EquivError(yosys_error_message(run.stdout, run.stderr, run.returncode))

    interfaces = {
        label: _side_interface(json_paths[label], side["top"], instance, label)
        for label, side in sides
    }
    ports = _matching_interface(instance, interfaces)
    plan = {
        "instance": instance,
        "module": interfaces["gold"][0],
        "ports": {
            name: {"direction": direction, "width": width}
            for name, (direction, width) in sorted(ports.items())
        },
        "assumes_same_macro": True,
    }
    for _, side in sides:
        side["opaque_cut"] = copy.deepcopy(plan)
    return run.elapsed_s


#: ``(module, {port: (direction, width)}, {parameter: value})`` of the cut
#: instance on one side.
_Interface = tuple[str, dict[str, tuple[str, int]], dict[str, str]]


def _side_interface(json_path: str, top: str, instance: str, label: str) -> _Interface:
    """The :data:`_Interface` of ``instance`` in one elaborated side, read
    from the planning pass's design JSON: the module it instantiates, that
    module's declared ports, and the instance's parameter values -- the
    declared defaults overlaid with what the instance sets, so a default and
    the same value written out read alike.

    An instance that is not there -- a misspelt name, or the name of a real
    submodule (``flatten`` has already inlined those) -- and an instance of
    anything but a declared blackbox are both request errors here, where they
    can be named, rather than later inside a proof. So is an instance port
    wider than the declared one: for a parameterized width (``[W-1:0]``)
    Yosys sizes the connection to the instance's parameters but keeps the
    module's default port widths, which are what ``expose`` uses -- the extra
    bits would silently drop out of the comparison.
    """
    try:
        with open(json_path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError) as exc:
        raise EquivError(
            f"{_CUT_FIELD} planning pass wrote no readable design JSON "
            f"for {label} ({exc})"
        ) from exc
    modules = document.get("modules") if isinstance(document, dict) else None
    top_module = modules.get(top) if isinstance(modules, dict) else None
    cells = top_module.get("cells") if isinstance(top_module, dict) else None
    cell = cells.get(instance) if isinstance(cells, dict) else None
    if not isinstance(cell, dict):
        raise EquivError(
            f"{_CUT_FIELD} '{instance}': no instance named '{instance}' in "
            f"{label} top '{top}' after flattening"
            f"{_opaque_instances(modules, top_module)} -- name the instance "
            "by its flattened path ('u_a.u_sram' for a nested one)"
        )
    module = str(cell.get("type"))
    ports = _blackbox_ports(modules, module)
    if ports is None:
        raise EquivError(
            f"{_CUT_FIELD} '{instance}': {label} instantiates '{module}', "
            "which has no blackbox declaration -- the cut needs an instance "
            "of a module declared opaque (blackbox_verilog, blackbox_liberty "
            "or an empty stub)"
        )
    declared = {
        name: (port["direction"], len(port["bits"])) for name, port in ports.items()
    }
    for name, bits in sorted(cell.get("connections", {}).items()):
        if name in declared and len(bits) > declared[name][1]:
            raise EquivError(
                f"{_CUT_FIELD} '{instance}': port '{name}' is {len(bits)} "
                f"bits wide on {label}'s instance, but '{module}' declares it "
                f"{declared[name][1]} wide at its default parameter values -- "
                "the cut exposes only the declared bits, so the rest would not "
                "be compared. Declare the width the instance uses as the "
                "parameter's default"
            )
    defaults = get_path(modules, (module, "parameter_default_values")) or {}
    parameters = {**defaults, **cell.get("parameters", {})}
    return (
        module,
        declared,
        {name: _parameter_value(value) for name, value in parameters.items()},
    )


def _parameter_value(value: Any) -> str:
    """A design-JSON parameter value in comparable form: a bit vector loses its
    leading zeros, so one number written at two widths (a ``[7:0]`` default, a
    32-bit override) compares equal. A string, a real or a vector with ``x`` /
    ``z`` bits is compared as written."""
    text = str(value)
    if _BIT_VECTOR_RE.fullmatch(text):
        return text.lstrip("0") or "0"
    return text


def _shown_parameter(value: str | None) -> str:
    """``value`` as the parameter-mismatch message prints it."""
    if value is None:
        return "not declared or set"
    return str(int(value, 2)) if _BIT_VECTOR_RE.fullmatch(value) else repr(value)


def _opaque_instances(modules: Any, top_module: Any) -> str:
    """``"; instances of a declared blackbox there: 'a', 'b'"`` for the
    missing-instance message -- the names the request could have meant --
    or ``""`` when there is none to suggest."""
    if not isinstance(modules, dict) or not isinstance(top_module, dict):
        return ""
    cells = top_module.get("cells")
    if not isinstance(cells, dict):
        return ""
    names = sorted(
        name
        for name, cell in cells.items()
        if isinstance(cell, dict) and _blackbox_ports(modules, cell.get("type"))
    )
    if not names:
        return ""
    return "; instances of a declared blackbox there: " + ", ".join(
        f"'{name}'" for name in names
    )


def _blackbox_ports(modules: Any, name: Any) -> dict[str, Any] | None:
    """The declared ``ports`` of the module ``name`` in a Yosys design JSON
    when it is a blackbox with ports, else ``None`` -- for any input shape,
    including a design that does not define the module at all."""
    module = modules.get(name) if isinstance(modules, dict) else None
    if not isinstance(module, dict) or not isinstance(module.get("attributes"), dict):
        return None
    if "blackbox" not in module["attributes"]:
        return None
    ports = module.get("ports")
    return ports if isinstance(ports, dict) and ports else None


def _matching_interface(
    instance: str, interfaces: dict[str, _Interface]
) -> dict[str, tuple[str, int]]:
    """The one set of ports both sides declare for the cut instance (gold's),
    or :class:`EquivError` naming what differs: the module, an unsupported
    port direction, a port one side lacks, a port's direction or width, or a
    parameter value.

    Yosys cannot be relied on to notice any of these -- after the cut it
    would simply pair the same-named exposed bits that happen to line up.
    """
    (gold_module, gold_ports, gold_parameters) = interfaces["gold"]
    (gate_module, gate_ports, gate_parameters) = interfaces["gate"]
    if gold_module != gate_module:
        raise EquivError(
            f"{_CUT_FIELD} '{instance}': gold instantiates '{gold_module}' "
            f"but gate instantiates '{gate_module}' -- the cut assumes the "
            "same macro on both sides"
        )
    for label, (_, ports, _) in interfaces.items():
        for name, (direction, _) in sorted(ports.items()):
            if direction not in _SUPPORTED_DIRECTIONS:
                raise EquivError(
                    f"{_CUT_FIELD} '{instance}': {direction} port '{name}' on "
                    f"{label} ('{gold_module}') -- the cut supports input and "
                    "output ports only"
                )
    for name in sorted(gold_ports.keys() | gate_ports.keys()):
        if name not in gold_ports or name not in gate_ports:
            present, absent = (
                ("gate", "gold") if name in gate_ports else ("gold", "gate")
            )
            raise EquivError(
                f"{_CUT_FIELD} '{instance}': {present} declares port '{name}', "
                f"which {absent} does not"
            )
        difference = _port_difference(name, gold_ports[name], gate_ports[name])
        if difference:
            raise EquivError(f"{_CUT_FIELD} '{instance}': {difference}")
    for name in sorted(gold_parameters.keys() | gate_parameters.keys()):
        gold_value = gold_parameters.get(name)
        gate_value = gate_parameters.get(name)
        if gold_value != gate_value:
            raise EquivError(
                f"{_CUT_FIELD} '{instance}': parameter '{name}' of "
                f"'{gold_module}' is {_shown_parameter(gold_value)} on gold but "
                f"{_shown_parameter(gate_value)} on gate -- the cut assumes the "
                "same macro on both sides. An unset parameter counts at its "
                "declared default; numbers are compared as unsigned bits, so "
                "write a negative value the same way on both sides"
            )
    return gold_ports


def _port_difference(
    name: str, gold: tuple[str, int], gate: tuple[str, int]
) -> str | None:
    """Why the two declarations of port ``name`` disagree -- direction or
    width -- or ``None`` when they match."""
    (gold_direction, gold_width), (gate_direction, gate_width) = gold, gate
    if gold_direction != gate_direction:
        return (
            f"port '{name}' is {_article(gold_direction)} on gold but "
            f"{_article(gate_direction)} on gate"
        )
    if gold_width != gate_width:
        plural = "" if gold_width == 1 else "s"
        return (
            f"port '{name}' is {gold_width} bit{plural} wide on gold but "
            f"{gate_width} on gate"
        )
    return None


def _article(direction: str) -> str:
    """``"an input"`` / ``"an output"`` for the direction-mismatch message."""
    return f"an {direction}" if direction[0] in "aeiou" else f"a {direction}"
