"""Applying ``request.assume`` to the combinational proof (issue #11739).

The assumption is compiled as a module of its own, ``klt_assume``, whose
ports are gold's inputs with gold's widths and signedness, so a whole-port
reference reads as it would inside gold (selects are refused: see
:func:`~klayout_tools.equiv_policy.tokenize_assumption`). A wrapper around the
``miter`` circuit feeds it the same inputs as both sides, and the proof is
constrained to the inputs where its one output bit is ``1``.

Two short Yosys runs come before the proof: one reads gold's ports, one
compiles the assumption alone, so a request that cannot be applied stops
there with an error. The proof script then asks first whether *any* input
satisfies the assumption: a proof over no inputs succeeds vacuously and must
never read as ``"equivalent"``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ._verilog_identifiers import verilog_identifier
from ._yosys_error_messages import yosys_error_message
from ._yosys_script import yosys_path_token
from .equiv_errors import EquivError
from .equiv_policy import ASSUME_FIELD, proc_lines, tokenize_assumption
from .equiv_yosys import (
    _SAT_MODEL_RE,
    _SAT_NO_MODEL_RE,
    _SAT_PASS_RE,
    _SAT_TIMEOUT_RE,
    _classify_sat_result,
    _elaboration_lines,
    _sequential_error_message,
    _YosysRunResult,
)

_WHERE = f"request.{ASSUME_FIELD}"
_ASSUME_MODULE = "klt_assume"
_TOP_MODULE = "klt_equiv_top"
#: The stem of the port carrying the assumption's value: see :func:`_ok_name`.
_OK = "klt_assume_ok"


@dataclass(frozen=True)
class AssumptionPlan:
    """What the proof needs: the ``.ys`` lines that replace the plain ``sat``
    proof, or the preparation run that timed out before they could be built."""

    proof_lines: list[str] | None
    timed_out: _YosysRunResult | None
    script_path: str
    elapsed_s: float


def _bind_expression(
    tokens: list[tuple[str, str]], ports: dict[str, dict[str, Any]]
) -> str:
    """The expression as Verilog, after checking every name is an input of
    gold. Tokens are re-joined with spaces, so Yosys splits them where the
    validation did."""
    inputs = [name for name, port in ports.items() if port["direction"] == "input"]
    words: list[str] = []
    for kind, text in tokens:
        if kind == "name":
            if text not in inputs:
                reason = "is not an input of" if text in ports else "is not a port of"
                raise EquivError(
                    f"{_WHERE}: '{text}' {reason} gold (its inputs: "
                    f"{', '.join(sorted(inputs)) or 'none'})"
                )
            text = verilog_identifier(text)
        words.append(text)
    return " ".join(words)


def _range(port: dict[str, Any]) -> str:
    low = port.get("offset", 0)
    high = low + len(port["bits"]) - 1
    return f"[{low}:{high}]" if port.get("upto") else f"[{high}:{low}]"


def _ok_name(ports: dict[str, dict[str, Any]]) -> str:
    """A name for the assumption's value that no gold port has: the assumption
    module declares both. No miter port can collide with it, since those are
    all ``in_*``, ``gold_*``, ``gate_*`` or ``trigger``."""
    name = _OK
    while name in ports:
        name += "_"
    return name


def _harness_source(expression: str, ports: dict[str, dict[str, Any]]) -> str:
    """The assumption module and the wrapper that joins it to ``miter``."""
    assume_ports: list[str] = []
    assume_pins: list[str] = []
    top_ports: list[str] = []
    miter_pins: list[str] = []
    ok = _ok_name(ports)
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
    assume_ports.append(f"output wire [$bits({expression})-1:0] {ok}")
    top_ports += ["output wire trigger", f"output wire {ok}"]
    miter_pins.append(".trigger(trigger)")
    assume_pins.append(f".{ok}({ok})")

    def _listed(entries: list[str]) -> str:
        return ",\n    ".join(entries)

    return "\n".join(
        [
            "`default_nettype none",
            f"module {_ASSUME_MODULE} (\n    {_listed(assume_ports)}\n);",
            f"  assign {ok} = ({expression});",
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


def _read_ports(path: str) -> dict[str, dict[str, Any]]:
    """The ports of the module yosys marked as top in the design at ``path``.
    The request may spell that name otherwise (``\\m``)."""
    try:
        with open(path, encoding="utf-8") as handle:
            modules = json.load(handle)["modules"].values()
        (top,) = [m for m in modules if "1" in str(m["attributes"].get("top", ""))]
        return top["ports"]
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
        # Only inspect ports here. The proof's instance guard can then
        # diagnose an inline blackbox on either side through guard_stop.
        [
            *_elaboration_lines(gold, keep_x=False),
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
    ports = _read_ports(ports_path)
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
    ok = _ok_name(ports)
    width = len(_read_ports(check_path)[ok]["bits"])
    if width != 1:
        raise EquivError(
            f"{_WHERE} must be 1 bit wide, not {width} (compare it, e.g. 'sel != 0')"
        )

    sat = f"{sat_flags}-set {ok} 1 -timeout {max(1, round(timeout_s))}"
    proof_lines = [
        f"read_verilog {yosys_path_token(harness)}",
        f"hierarchy -top {_TOP_MODULE}",
        # `proc` optimizes the whole design, the miter included.
        *proc_lines(bool(sat_flags)),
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
