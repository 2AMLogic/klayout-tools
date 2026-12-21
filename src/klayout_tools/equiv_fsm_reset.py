"""The reset base case of a map-based ``"yosys-sequential"`` proof (issue
#10176).

``equiv_induct`` proves a step, not a start: the circuits will not diverge
*after* they have produced equal outputs for ``-seq`` cycles. For a pair
whose state register was re-encoded that is not enough, because the map,
not the netlist, says which gate state corresponds to the gold's reset
state: a netlist that resets to a code the map does not list, or to no code
at all, would step correctly from a state it can never reach. So an
``"equivalent"`` verdict under ``request.fsm_encoding`` also proves the
start:

1. **Analyze.** Stage 1's own preparation of both sides, then
   ``equiv_make -make_assert -encfile`` into one module and a Yosys JSON
   export. From it: every flip-flop's asynchronous reset net with its
   active level, and the ``$eqx`` cells that decode a mapped state register.
2. **Prove.** ``clk2fflogic``, then with every reset net held active and
   every register undefined at the start (``-set-init-undef -enable_undef``:
   a register neither side resets is ``x`` on both sides and ``$eqx`` calls
   that equal, while the decode of a code the map does not list is ``x`` and
   equals nothing), ``sat -seq 2 -prove-asserts``: one and two cycles under
   reset, every pair compares equal, the mapped state registers included. A
   plain model query first shows a start exists in which every mapped
   register is defined one cycle under reset, so the proof holds neither on
   ``x === x`` nor by contradiction.

A proof that fails is never ``"equivalent"``. When no start can be
established this way the check reports ``unchecked`` and the induction's
verdict stands as it would without a map, behind a warning that says so:
no asynchronous reset to anchor it (a synchronous reset is folded into the
next-state logic and cannot be identified), a reset net without a name, a
flip-flop type whose reset is not read, constraints that contradict, or a
map that matched no state register in the flattened pair. A timeout or a
Yosys error in this check is ``inconclusive`` like everywhere else in
``klt equiv``.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._yosys_error_messages import yosys_error_message
from .equiv_fsm_encoding import load_fsm_encoding
from .equiv_yosys import (
    _classify_sat_result,
    _side_prep_lines,
    _write_yosys_log,
)

if TYPE_CHECKING:
    from .equiv_seq_stage1 import _SequentialReportContext

#: Artifact file names, all under the request's ``.klt/equiv/`` directory.
ANALYSIS_SCRIPT = "equiv_seq_reset_analysis.ys"
ANALYSIS_LOG = "equiv_seq_reset_analysis.log"
ANALYSIS_JSON = "equiv_seq_reset_design.json"
PROOF_SCRIPT = "equiv_seq_reset.ys"
PROOF_LOG = "equiv_seq_reset.log"
MODULE = "equiv_reset"

#: The gate-level asynchronous-reset flip-flops the liberty reader and
#: ``simplemap`` emit (``$_DFF_PN0_``, ``$_DFFE_PP1N_``, ...): after the
#: clock letter comes the reset's polarity (``P`` active high, ``N`` low),
#: then the value it forces, then an enable's polarity when there is one.
_GATE_ASYNC_RE = re.compile(r"^\$_DFFE?_(?:P|N)(P|N)(?:0|1)(?:P|N)?_$")

#: Flip-flops with an asynchronous control this check does not read: a
#: separate set and reset, or an asynchronous load.
_UNREAD_RESET_RE = re.compile(r"^\$(?:dffsr|aldff|_DFFSR|_ALDFF)")

#: ``sat``'s banner, one per invocation in a script.
_SAT_PASS_RE = re.compile(r"^\d+\. Executing SAT pass.*$", re.MULTILINE)
_SAT_MODEL_RE = re.compile(r"^SAT solving finished - model found:$", re.MULTILINE)
_SAT_NO_MODEL_RE = re.compile(
    r"^SAT solving finished - no model found\.$", re.MULTILINE
)

#: ``({reset net: active level}, [decoded state register])`` of one analysis.
_Plan = tuple[dict[str, str], list[str]]


@dataclass(frozen=True)
class ResetOutcome:
    """What the check established. ``status`` is ``proven``, ``failed``,
    ``unchecked`` or ``inconclusive``; ``block`` is the report's
    ``reset_check`` object; ``diagnostic`` is the entry it contributes
    (``None`` when it proved); ``artifacts`` holds a path for what it
    wrote."""

    status: str
    elapsed_s: float
    block: dict[str, Any]
    diagnostic: dict[str, str] | None
    artifacts: dict[str, str | None]


def _write_lines(path: str, lines: list[str]) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _analysis_lines(report_ctx: _SequentialReportContext, json_path: str) -> list[str]:
    """Stage 1's own preparation of both sides, the pairing with the map's
    decoder, and the JSON export the reset nets are read from. Every path is
    absolute, like stage 1's own scripts."""

    lines: list[str] = []
    for label, side in (("gold", report_ctx.gold), ("gate", report_ctx.gate)):
        lines += _side_prep_lines(
            label, side, report_ctx.port_map or {}, extra_opt=True
        )
    lines.append(f"design -copy-from gold_design -as gold {report_ctx.gold['top']}")
    lines.append(f"design -copy-from gate_design -as gate {report_ctx.gate['top']}")
    lines.append(
        f"equiv_make -make_assert -encfile {report_ctx.fsm_encoding} gold gate {MODULE}"
    )
    lines += [f"hierarchy -top {MODULE}", f"write_json {json_path}"]
    return lines


def _proof_lines(
    json_path: str,
    resets: dict[str, str],
    signals: list[str],
    sat_timeout_s: int,
) -> list[str]:
    """The model query and the proof, on the same constraints. Every module
    input is a defined Boolean (``-set-def-inputs``: with undef modelling on,
    an ``x`` input would violate every comparison for free).

    The query additionally asks for a start in which every mapped gold
    register is defined one cycle under reset (``-set-def-at 2``). Without
    such a start the proof would hold on ``x === x`` alone -- a reset that
    reaches the state machine later than one cycle, or through a net this
    check did not find -- so the query's "no model" is reported ``unchecked``,
    never ``proven``."""

    common = ["-set-init-undef", "-enable_undef", "-set-def-inputs"]
    common += [f"-set \\{net} 1'b{level}" for net, level in sorted(resets.items())]
    defined = [f"-set-def-at 2 \\{signal}_gold" for signal in signals]
    return [
        f"read_json {json_path}",
        f"hierarchy -top {MODULE}",
        "clk2fflogic",
        f"sat -seq 2 {' '.join(common + defined)} -show-ports {MODULE}",
        f"sat -seq 2 {' '.join(common)} -prove-asserts "
        f"-timeout {sat_timeout_s} {MODULE}",
    ]


def _reset_nets(module: dict[str, Any]) -> dict[int, str] | str:
    """``{bit id of an asynchronous reset net: active level}``, or the reason
    the reset of some flip-flop cannot be read."""

    resets: dict[int, str] = {}
    for cell in module["cells"].values():
        kind = cell["type"]
        if _UNREAD_RESET_RE.match(kind):
            return f"a flip-flop of type {kind} has a reset this check does not read"
        if kind in ("$adff", "$adffe"):
            port, level = "ARST", cell["parameters"]["ARST_POLARITY"][-1]
        else:
            match = _GATE_ASYNC_RE.match(kind)
            if match is None:
                continue
            port, level = "R", "1" if match.group(1) == "P" else "0"
        bits = cell["connections"].get(port, [])
        if len(bits) == 1 and isinstance(bits[0], int):
            if resets.setdefault(bits[0], level) != level:
                return "two flip-flops reset from one net with opposite polarity"
    return resets


def _net_name(module: dict[str, Any], bit: int) -> str | None:
    """The name ``sat -set`` can address a net by: its input port when it is
    one (gold and gate then read the same input), else its public name."""

    for name, info in module["ports"].items():
        if info["direction"] == "input" and bit in info["bits"]:
            return name
    for name, info in module["netnames"].items():
        public = not info.get("hide_name") and not name.startswith("$")
        if public and name.split() == [name] and bit in info["bits"]:
            return name
    return None


def _bits(module: dict[str, Any], net: str) -> set[int]:
    info = module["netnames"].get(net)
    if info is None:
        return set()
    return {bit for bit in info["bits"] if isinstance(bit, int)}


def _decoded_signals(module: dict[str, Any], signals: tuple[str, ...]) -> list[str]:
    """The mapped state registers the pairing really decodes: a ``$eqx``
    compares the gold register with the gate register's decode."""

    decoded = []
    for signal in signals:
        gold, gate = _bits(module, f"{signal}_gold"), _bits(module, f"{signal}_decoded")
        if (
            gold
            and gate
            and any(
                cell["type"] == "$eqx"
                and gold <= set(cell["connections"]["A"])
                and gate <= set(cell["connections"]["B"])
                for cell in module["cells"].values()
            )
        ):
            decoded.append(signal)
    return decoded


def _plan(document: dict[str, Any], signals: tuple[str, ...]) -> _Plan | str:
    """The reset nets to hold and the state registers they start, or why the
    check does not apply to this pair."""

    module = document["modules"][MODULE]
    decoded = _decoded_signals(module, signals)
    resets = _reset_nets(module)
    if not decoded:
        return (
            "the encoding map matched no state register in the flattened pair "
            "(a state machine in a submodule keeps its bare signal name in the "
            "map, while the flattened netlists carry the instance-qualified one)"
        )
    if isinstance(resets, str):
        return resets
    if not resets:
        return (
            "no flip-flop has an asynchronous reset to anchor the start state "
            "with (a synchronous reset is folded into the next-state logic and "
            "cannot be identified)"
        )
    named: dict[str, str] = {}
    for bit, level in resets.items():
        name = _net_name(module, bit)
        if name is None:
            return "an asynchronous reset net carries no name the proof can constrain"
        named[name] = level
    return named, decoded


def _load(design: str) -> dict[str, Any] | None:
    try:
        with open(design, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def _outcome(
    status: str,
    elapsed_s: float,
    paths: dict[str, str | None],
    *,
    reason: str | None,
    signals: list[str] | None = None,
    resets: dict[str, str] | None = None,
) -> ResetOutcome:
    severity, code = {
        "failed": ("error", "fsm_reset_mismatch"),
        "inconclusive": ("error", "fsm_reset_inconclusive"),
        "unchecked": ("warning", "fsm_reset_unchecked"),
    }.get(status, ("info", "fsm_reset_proven"))
    diagnostic = None
    if reason is not None:
        diagnostic = {
            "severity": severity,
            "code": code,
            "message": "FSM encoding reset correspondence "
            f"{status.replace('_', ' ')}: {reason}",
        }
    return ResetOutcome(
        status,
        elapsed_s,
        {
            "status": status,
            "signals": signals or [],
            "resets": resets,
            "reason": reason,
            "elapsed_s": elapsed_s,
        },
        diagnostic,
        paths,
    )


def _run(
    report_ctx: _SequentialReportContext, script: str, budget: float, log: str
) -> tuple[Any, str | None]:
    """One Yosys run of this check: ``(result, failure)``. A failure -- a
    process killed at the budget, a nonzero exit -- carries the diagnostic
    text; a completed run carries ``None``."""

    result = report_ctx.run_yosys(script, budget, report_ctx.yosys_binary)
    _write_yosys_log(log, result)
    if result.timed_out:
        return result, (f"yosys did not complete within {budget}s (process killed)")
    if result.returncode != 0:
        return result, yosys_error_message(
            result.stdout, result.stderr, result.returncode
        )
    return result, None


def _analyze(
    report_ctx: _SequentialReportContext,
    encoding: str,
    output_dir: str,
    paths: dict[str, str | None],
) -> tuple[str, _Plan | None, str | None, float]:
    """``(status, plan, reason, elapsed)`` of the analysis: ``"ok"`` with the
    plan, ``"unchecked"`` with the reason the check does not apply, or
    ``"inconclusive"`` with why the analysis itself failed."""

    script = os.path.join(output_dir, ANALYSIS_SCRIPT)
    design = os.path.join(output_dir, ANALYSIS_JSON)
    try:
        _write_lines(script, _analysis_lines(report_ctx, design))
    except OSError as exc:
        return "inconclusive", None, f"could not write the analysis script ({exc})", 0.0
    analysis, failure = _run(
        report_ctx, script, report_ctx.timeout_s, os.path.join(output_dir, ANALYSIS_LOG)
    )
    elapsed = analysis.elapsed_s
    if failure is not None:
        return "inconclusive", None, f"the analysis {failure}", elapsed
    document = _load(design)
    if document is None:
        return (
            "inconclusive",
            None,
            "the analysis produced no readable design JSON",
            elapsed,
        )
    paths["reset_design_path"] = design
    try:
        plan = _plan(document, load_fsm_encoding(encoding).signals)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        return (
            "inconclusive",
            None,
            f"the analysis export is not a Yosys design ({exc!r})",
            elapsed,
        )
    if isinstance(plan, str):
        return "unchecked", None, plan, elapsed
    return "ok", plan, None, elapsed


def _classify(stdout: str) -> tuple[str, str | None]:
    """``(status, reason)`` of the proof script's two ``sat`` invocations:
    the model query first, the proof second."""

    sections = _SAT_PASS_RE.split(stdout)[1:]
    if len(sections) != 2:
        return "inconclusive", "the solver reported no verdict"
    if _SAT_NO_MODEL_RE.search(sections[0]):
        return (
            "unchecked",
            "no start has every mapped state register defined one cycle under "
            "the reset nets this check found (the reset reaches the state "
            "machine later, or through another net), or those nets contradict",
        )
    if not _SAT_MODEL_RE.search(sections[0]):
        return "inconclusive", "the solver gave no verdict on the reset constraints"
    status, diagnostics = _classify_sat_result(sections[1])
    if status == "equivalent":
        return "proven", None
    if status == "counterexample":
        return (
            "failed",
            "after reset the re-encoded state registers do not decode to the "
            "gold registers' reset values",
        )
    return (
        "inconclusive",
        "; ".join(d["message"] for d in diagnostics)
        or "the solver reported no verdict",
    )


def _prove(
    report_ctx: _SequentialReportContext,
    output_dir: str,
    paths: dict[str, str | None],
    plan: _Plan,
    elapsed: float,
) -> tuple[str, str | None, float]:
    """``(status, reason, elapsed)`` of the proof, given the analysis spent
    ``elapsed`` seconds of the check's one budget."""

    resets, signals = plan
    script = os.path.join(output_dir, PROOF_SCRIPT)
    budget = report_ctx.timeout_s - elapsed
    try:
        _write_lines(
            script,
            _proof_lines(
                os.path.join(output_dir, ANALYSIS_JSON),
                resets,
                signals,
                max(1, round(budget)),
            ),
        )
    except OSError as exc:
        return "inconclusive", f"could not write the proof script ({exc})", elapsed
    paths["reset_script_path"] = script
    proof, failure = _run(
        report_ctx, script, max(budget, 0.001), os.path.join(output_dir, PROOF_LOG)
    )
    paths["reset_log_path"] = os.path.join(output_dir, PROOF_LOG)
    elapsed = round(elapsed + proof.elapsed_s, 3)
    if failure is not None:
        return "inconclusive", f"the proof {failure}", elapsed
    status, reason = _classify(proof.stdout)
    return status, reason, elapsed


def run_reset_check(report_ctx: _SequentialReportContext) -> ResetOutcome:
    """Run the reset base case for one map-based pair; never raises, since
    every failure is an outcome the caller reports. ``timeout_s`` is the
    check's own budget, shared by its two Yosys runs the way the
    register-transition check shares its own."""

    paths: dict[str, str | None] = {
        "reset_design_path": None,
        "reset_script_path": None,
        "reset_log_path": None,
    }
    output_dir = report_ctx.output_dir or "."
    encoding = report_ctx.fsm_encoding
    assert encoding is not None  # `build` runs the check for a map-based run only
    status, plan, reason, elapsed = _analyze(report_ctx, encoding, output_dir, paths)
    signals, resets = None, None
    if status == "ok" and plan is not None:
        resets, signals = plan
        status, reason, elapsed = _prove(report_ctx, output_dir, paths, plan, elapsed)
    return _outcome(
        status, elapsed, paths, reason=reason, signals=signals, resets=resets
    )
