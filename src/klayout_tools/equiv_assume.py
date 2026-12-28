"""Applying ``request.assume`` to the combinational proof (issue #11739).

The assumption is compiled as a module of its own, ``klt_assume``, whose
ports are gold's inputs with gold's ranges and signedness, so the expression
reads exactly as it would inside gold. A wrapper around the ``miter`` circuit
feeds it the same inputs as both sides, and the proof is constrained to the
inputs where its one output bit is ``1``.

Two short Yosys runs come before the proof: one reads gold's ports, one
compiles the assumption alone, so a request that cannot be applied stops
there with an error. The proof script then asks first whether *any* input
satisfies the assumption: a proof over no inputs succeeds vacuously and must
never read as ``"equivalent"``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ._verilog_identifiers import verilog_identifier
from ._yosys_error_messages import yosys_error_message
from ._yosys_script import yosys_path_token
from .equiv_errors import EquivError
from .equiv_policy import ASSUME_FIELD, tokenize_assumption
from .equiv_yosys import (
    _SAT_MODEL_RE,
    _SAT_NO_MODEL_RE,
    _SAT_PASS_RE,
    _SAT_TIMEOUT_RE,
    _classify_sat_result,
    _sequential_error_message,
    _side_prep_lines,
    _YosysRunResult,
)

_WHERE = f"request.{ASSUME_FIELD}"
_ASSUME_MODULE = "klt_assume"
_TOP_MODULE = "klt_equiv_top"
#: The assumption's value. No miter port can collide with it: those are all
#: ``in_*``, ``gold_*``, ``gate_*`` or ``trigger``.
_OK = "klt_assume_ok"
_DECIMAL_RE = re.compile(r"[0-9]+")


@dataclass(frozen=True)
class AssumptionPlan:
    """What the proof needs: the ``.ys`` lines that replace the plain ``sat``
    proof, or the preparation run that timed out before they could be built."""

    proof_lines: list[str] | None
    timed_out: _YosysRunResult | None
    script_path: str
    elapsed_s: float


def _check_select(
    tokens: list[tuple[str, str]], at: int, name: str, port: dict[str, Any]
) -> None:
    """Require the ``[`` at ``tokens[at]`` to start a constant select inside
    the port's declared range. Yosys reads an out-of-range or reversed select
    without an error, which would change what the assumption means."""
    width, low = len(port["bits"]), port.get("offset", 0)
    end = next((i for i in range(at, len(tokens)) if tokens[i][1] == "]"), at)
    inside = [text for _, text in tokens[at + 1 : end]]
    indices = inside[::2]
    if (
        len(inside) not in (1, 3)
        or inside[1:2] not in ([], [":"])
        or not all(_DECIMAL_RE.fullmatch(index) for index in indices)
    ):
        raise EquivError(
            f"{_WHERE}: a select of '{name}' must be [N] or [N:M] with decimal "
            "constants"
        )
    values = [int(index) for index in indices]
    ascending = bool(port.get("upto"))
    reversed_part = values[0] != values[-1] and (values[0] < values[-1]) != ascending
    if reversed_part or not all(low <= value < low + width for value in values):
        raise EquivError(
            f"{_WHERE}: select [{':'.join(indices)}] is outside or against the "
            f"declared range of '{name}'"
        )


def _bind_expression(
    tokens: list[tuple[str, str]], ports: dict[str, dict[str, Any]]
) -> str:
    """The expression as Verilog, after checking every name is an input of
    gold and every select is in range. Tokens are re-joined with spaces, so
    Yosys splits them where the validation did."""
    inputs = [name for name, port in ports.items() if port["direction"] == "input"]
    words: list[str] = []
    for index, (kind, text) in enumerate(tokens):
        if kind == "name":
            if text not in inputs:
                reason = "is not an input of" if text in ports else "is not a port of"
                raise EquivError(
                    f"{_WHERE}: '{text}' {reason} gold (its inputs: "
                    f"{', '.join(sorted(inputs)) or 'none'})"
                )
            words.append(verilog_identifier(text))
            continue
        if text == "[":
            kind_before, name = tokens[index - 1] if index else ("", "")
            if kind_before != "name":
                raise EquivError(f"{_WHERE}: only an input name can be indexed")
            _check_select(tokens, index, name, ports[name])
        words.append(text)
    return " ".join(words)


def _range(port: dict[str, Any]) -> str:
    low = port.get("offset", 0)
    high = low + len(port["bits"]) - 1
    return f"[{low}:{high}]" if port.get("upto") else f"[{high}:{low}]"


def _harness_source(expression: str, ports: dict[str, dict[str, Any]]) -> str:
    """The assumption module and the wrapper that joins it to ``miter``."""
    assume_ports: list[str] = []
    assume_pins: list[str] = []
    top_ports: list[str] = []
    miter_pins: list[str] = []
    for name, port in ports.items():
        width = f"[{len(port['bits']) - 1}:0]"
        sides = {"input": ("in",), "output": ("gold", "gate")}.get(
            port["direction"], ("in", "gold", "gate")
        )
        for side in sides:
            net = verilog_identifier(f"{side}_{name}")
            direction = "input" if side == "in" else "output"
            top_ports.append(f"{direction} wire {width} {net}")
            miter_pins.append(f".{net}({net})")
        if port["direction"] == "input":
            ident = verilog_identifier(name)
            signed = "signed " if port.get("signed") else ""
            assume_ports.append(f"input wire {signed}{_range(port)} {ident}")
            assume_pins.append(f".{ident}({verilog_identifier(f'in_{name}')})")
    # `$bits` carries the expression's own width to the port, where it is
    # checked; a plain 1-bit port would truncate a wider one silently.
    assume_ports.append(f"output wire [$bits({expression})-1:0] {_OK}")
    top_ports += ["output wire trigger", f"output wire {_OK}"]
    miter_pins.append(".trigger(trigger)")
    assume_pins.append(f".{_OK}({_OK})")

    def _listed(entries: list[str]) -> str:
        return ",\n    ".join(entries)

    return "\n".join(
        [
            "`default_nettype none",
            f"module {_ASSUME_MODULE} (\n    {_listed(assume_ports)}\n);",
            f"  assign {_OK} = ({expression});",
            "endmodule",
            f"module {_TOP_MODULE} (\n    {_listed(top_ports)}\n);",
            f"  miter u_miter (\n    {_listed(miter_pins)}\n  );",
            f"  {_ASSUME_MODULE} u_assume (\n    {_listed(assume_pins)}\n  );",
            "endmodule",
            "",
        ]
    )


def _write(path: str, text: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        raise EquivError(f"could not write '{path}': {exc}") from exc


def _read_ports(path: str, module: str) -> dict[str, dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)["modules"][module]["ports"]
    except (OSError, ValueError, KeyError) as exc:
        raise EquivError(f"could not read the ports yosys wrote: {exc}") from exc


def plan_assumption(
    *,
    expression: str,
    sat_flags: str,
    gold: dict[str, Any],
    output_dir: str,
    run_yosys: Callable[..., _YosysRunResult],
    yosys_binary: str,
    timeout_s: float,
) -> AssumptionPlan:
    """Validate ``expression`` against gold's elaborated ports and build
    the proof lines that apply it. Each preparation run has the proof's own
    ``timeout_s``. ``sat_flags`` are the comparison's ``sat`` options."""
    tokens = tokenize_assumption(expression)
    harness = os.path.join(output_dir, "equiv_assume.v")
    elapsed = 0.0

    def _step(stem: str, lines: list[str]) -> tuple[str, _YosysRunResult]:
        # Written just before it runs: the snapshot runner rewrites the
        # scripts already in the directory after every run.
        nonlocal elapsed
        script = os.path.join(output_dir, f"{stem}.ys")
        _write(script, "\n".join(lines) + "\n")
        run = run_yosys(script, timeout_s, yosys_binary)
        elapsed += run.elapsed_s
        return script, run

    ports_path = os.path.join(output_dir, "equiv_gold_ports.json")
    script, run = _step(
        "equiv_gold_ports",
        _side_prep_lines("gold", gold, {})
        + [
            f"design -copy-from gold_design -as gold {gold['top']}",
            f"write_json {yosys_path_token(ports_path)}",
        ],
    )
    if run.timed_out:
        return AssumptionPlan(None, run, script, elapsed)
    if run.returncode != 0:
        raise EquivError(
            _sequential_error_message(run.stdout, run.stderr)
            or yosys_error_message(run.stdout, run.stderr, run.returncode)
        )
    ports = _read_ports(ports_path, "gold")
    _write(harness, _harness_source(_bind_expression(tokens, ports), ports))

    check_path = os.path.join(output_dir, "equiv_assume.json")
    script, run = _step(
        "equiv_assume",
        [
            f"read_verilog {yosys_path_token(harness)}",
            f"hierarchy -top {_ASSUME_MODULE}",
            "proc",
            f"write_json {yosys_path_token(check_path)}",
        ],
    )
    if run.timed_out:
        return AssumptionPlan(None, run, script, elapsed)
    if run.returncode != 0:
        message = yosys_error_message(run.stdout, run.stderr, run.returncode)
        raise EquivError(f"{_WHERE} could not be applied: {message}")
    width = len(_read_ports(check_path, _ASSUME_MODULE)[_OK]["bits"])
    if width != 1:
        raise EquivError(
            f"{_WHERE} must be 1 bit wide, not {width} (compare it, e.g. 'sel != 0')"
        )

    sat = f"{sat_flags}-set {_OK} 1 -timeout {max(1, round(timeout_s))}"
    proof_lines = [
        f"read_verilog {yosys_path_token(harness)}",
        f"hierarchy -top {_TOP_MODULE}",
        "proc",
        "flatten",
        f"sat {sat} {_TOP_MODULE}",
        f"sat -prove-asserts -show-ports {sat} {_TOP_MODULE}",
    ]
    return AssumptionPlan(proof_lines, None, script, elapsed)


def classify_assumed_result(
    stdout: str,
) -> tuple[str, list[dict[str, str]], str]:
    """``(status, diagnostics, proof section)`` for a proof script built from
    :func:`plan_assumption`'s lines, whose first ``sat`` pass looks for one
    input satisfying the assumption and whose second proves over all of them.
    The proof section is the text a counterexample table is read from."""
    if _SAT_TIMEOUT_RE.search(stdout):
        return *_classify_sat_result(stdout), ""
    sections = _SAT_PASS_RE.split(stdout)
    if len(sections) == 3:
        satisfiable, proof = sections[1], sections[2]
        if _SAT_NO_MODEL_RE.search(satisfiable):
            unsatisfiable = {
                "severity": "error",
                "code": "assumption_unsatisfiable",
                "message": f"no input satisfies {_WHERE}, so nothing was "
                "compared -- the proof is inconclusive, not 'equivalent'",
            }
            return "inconclusive", [unsatisfiable], ""
        if _SAT_MODEL_RE.search(satisfiable):
            return *_classify_sat_result(proof), proof
    return *_classify_sat_result(""), ""
