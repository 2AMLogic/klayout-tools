"""What a map-based ``"yosys-sequential"`` proof needs beyond the induction
(issue #10176): a faithful re-encoding and a corresponding start.

``equiv_induct`` proves a step, and under ``request.fsm_encoding`` it proves
it about a gate whose logic reads a *re-encoded* copy of its state register.
Neither is enough on its own for ``"equivalent"``:

1. **Analyze.** Stage 1's own preparation of both sides, then
   ``equiv_make -make_assert -encfile`` (with stage 1's ``-blacklist``, so
   the same pairs are compared) into one module and a Yosys JSON export,
   read by :mod:`klayout_tools.equiv_fsm_design`.
2. **The substitution.** For every value of the gate register, each defined
   bit of the decoded and re-encoded value equals the register's own
   (``sat -prove-x``; a value the map does not list re-encodes to ``x``,
   which the induction's ``-undef`` already treats as proving nothing). A
   map that fails this let the induction evaluate the gate's logic on a
   state the netlist is not in.
3. **The start.** ``clk2fflogic``, every register undefined unless it
   declares an initial value, every input a defined Boolean, and every pair
   compared for one step more than the induction depth: with the gold
   design's external reset inputs held active when the pair has an
   asynchronous reset (a register the reset does not drive keeps its initial
   value there), else from the declared initial values. No other net is
   held: the gate's own resets, and any computed by logic, must be proven
   active from those inputs alone. A plain model query first shows that start
   exists with the mapped registers defined, so the proof holds neither on
   ``x === x`` nor by contradiction.

A proof that fails or cannot be established is never ``"equivalent"``: a map
that re-encoded no register, a reset the gold's external inputs do not imply,
no asynchronous reset and no initial value to anchor the start (a synchronous
reset is folded into the next-state logic and cannot be identified), a
flip-flop type whose reset is not read, a reset that does not reach the
mapped registers, constraints that contradict, a timeout or a Yosys error.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._yosys_error_messages import yosys_error_message
from ._yosys_script import yosys_path_token
from .equiv_elaboration import paired_design_lines
from .equiv_errors import EquivError
from .equiv_fsm_design import MAP_MODULE, MODULE, ProofPlan, plan_proof
from .equiv_fsm_encoding import _equiv_make_options
from .equiv_paths import engine_run_kwargs
from .equiv_transition_budget import Budget
from .equiv_yosys import (
    _classify_sat_result,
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

# Yosys logs every encoder it creates, using the same names as write_json.
_ENCODER_RE = re.compile(r"^Creating encoder/decoder for signal (.+)\.$", re.MULTILINE)

#: ``sat``'s banner, one per invocation in a script.
_SAT_PASS_RE = re.compile(r"^\d+\. Executing SAT pass.*$", re.MULTILINE)
_SAT_MODEL_RE = re.compile(r"^SAT solving finished - model found:$", re.MULTILINE)
_SAT_NO_MODEL_RE = re.compile(
    r"^SAT solving finished - no model found\.$", re.MULTILINE
)

#: Why each start could not be established, and what its failed proof means.
_NO_START = {
    "reset": "no start has every mapped state register defined one cycle under "
    "the reset nets this check found (the reset reaches the state machine "
    "later, or through another net), or those nets contradict",
    "initial": "no start has every mapped state register defined by the "
    "declared initial values, or those values contradict",
}
_MISMATCH = {
    "reset": "after reset the re-encoded state registers do not decode to the "
    "gold registers' reset values, or a register the reset does not drive "
    "starts from an initial value only one side declares (technology mapping "
    "drops initial values)",
    "initial": "from the declared initial values the two sides do not "
    "correspond (a register one side initializes and the other does not, or "
    "initializes differently)",
}
_NOT_IMPLIED = (
    "an asynchronous reset in the pair is not held active by the gold design's "
    "external reset inputs alone (it also depends on an ordinary input or "
    "unreset state), so no start covers every legal input"
)
_UNFAITHFUL = (
    "for some value of the gate's state register, decoding it through the map "
    "and encoding it again gives a different value, so the induction read a "
    "state the netlist is not in (a wildcard pattern that no other row covers, "
    "for example)"
)


@dataclass(frozen=True)
class ResetOutcome:
    """What the check established. ``status`` is ``proven``, ``failed`` or
    ``inconclusive``; ``block`` is the report's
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


def _analysis_lines(
    report_ctx: _SequentialReportContext,
    json_path: str,
    blacklist_path: str | None = None,
) -> list[str]:
    """Stage 1's own preparation of both sides, the pairing with the map's
    decoder, and the JSON export the reset nets are read from. Every path is
    absolute, like stage 1's own scripts.

    ``blacklist_path`` is the ``-blacklist`` file of the stage-1 proof. The
    start has to establish what that induction assumed, so it compares the
    same pairs: a wire stage 1 stopped pairing is not compared here either."""

    lines = paired_design_lines(
        report_ctx.inputs.gold,
        report_ctx.inputs.gate,
        report_ctx.port_map or {},
        report_ctx.elaborated_path,
    )
    options = _equiv_make_options(blacklist_path, report_ctx.encfile)
    lines.append(f"equiv_make -make_assert{options} gold gate {MODULE}")
    lines += [f"hierarchy -top {MODULE}", f"write_json {yosys_path_token(json_path)}"]
    return lines


def _base(plan: ProofPlan) -> str:
    """The start this pair is proven from: under reset when it has one, else
    from its declared initial values."""

    return "reset" if plan.reset_nets else "initial"


def _proof_lines(
    json_path: str, plan: ProofPlan, induction_depth: int, sat_timeout_s: int
) -> list[str]:
    """The faithfulness proof, the reset implication when the pair has resets
    the contract does not hold, then a model query and a proof of the start.
    The implication is enforced from the second step, where the query first
    requires the mapped registers to be defined.

    Every module input is a defined Boolean (``-set-def-inputs``: with undef
    modelling on, an ``x`` input would violate every comparison for free).
    The proof covers one step more than the induction depth, so the induction
    has that many equal steps with defined state to stand on. ``sat`` applies
    declared initial values with or without a reset held.

    The query asks for a start in which every mapped gold register is defined
    -- one cycle under reset (``-set-def-at 2``), or by its initial value
    (``-set-def-at 1``). Without such a start the proof would hold on
    ``x === x`` alone."""

    timeout = f"-timeout {sat_timeout_s}"
    faithful = " ".join(f"-prove-x {new} {old}" for new, old in plan.faithful)
    held = "".join(f" -set {net} 1'b{level}" for net, level in plan.reset_nets.items())
    step = 2 if plan.reset_nets else 1
    defined = "".join(f" -set-def-at {step} {net}" for net in plan.state_nets)
    depth = max(2, induction_depth) + 1
    start = f"sat -seq {depth} -set-init-undef -enable_undef -set-def-inputs{held}"
    active = "".join(
        f" -prove {net} 1'b{level}" for net, level in plan.implied_nets.items()
    )
    implication = [f"{start} -prove-skip 1{active} {timeout} {MODULE}"]
    return [
        f"read_json {yosys_path_token(json_path)}",
        f"sat -enable_undef -set-def-inputs {faithful} {timeout} {MAP_MODULE}",
        "clk2fflogic",
        *(implication if active else []),
        f"{start}{defined} -show-ports {MODULE}",
        f"{start} -prove-asserts {timeout} {MODULE}",
    ]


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
    """The outcome for ``status``. ``unfaithful`` is a failed check under its
    own diagnostic code."""

    severity, code = {
        "failed": ("error", "fsm_reset_mismatch"),
        "unfaithful": ("error", "fsm_map_unfaithful"),
        "inconclusive": ("error", "fsm_reset_inconclusive"),
    }.get(status, ("info", "fsm_reset_proven"))
    subject = "reset correspondence"
    if status == "unfaithful":
        status, subject = "failed", "map check"
    diagnostic = None
    if reason is not None:
        diagnostic = {
            "severity": severity,
            "code": code,
            "message": f"FSM encoding {subject} {status.replace('_', ' ')}: {reason}",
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
    report_ctx: _SequentialReportContext,
    script: str,
    budget: Budget,
    log: str,
    option_path: str | None = None,
) -> tuple[str, str | None]:
    """One Yosys run of this check: ``(stdout, failure)``."""

    remaining = budget.remaining
    try:
        result = report_ctx.run_yosys(
            script,
            remaining,
            report_ctx.yosys_binary,
            **engine_run_kwargs(option_path),
        )
    except EquivError as exc:
        budget.spent("launching Yosys")
        return "", str(exc)
    budget.ran(result)
    _write_yosys_log(log, result)
    expired = budget.spent("running Yosys and writing its log")
    if result.timed_out:
        return "", f"yosys did not complete within {remaining}s (process killed)"
    if result.returncode != 0:
        return "", yosys_error_message(result.stdout, result.stderr, result.returncode)
    if expired:
        return "", f"exceeded the {budget.timeout_s}s budget while writing the log"
    return result.stdout, None


def _analyze(
    report_ctx: _SequentialReportContext,
    signals: tuple[str, ...],
    output_dir: str,
    paths: dict[str, str | None],
    blacklist_path: str | None,
    budget: Budget,
) -> tuple[str, ProofPlan | None, str | None]:
    """``(status, plan, reason)`` of the analysis: ``"ok"`` with the
    plan (and the export rewritten with what the plan refers to), else why
    there is nothing to prove."""

    script = os.path.join(output_dir, ANALYSIS_SCRIPT)
    design = os.path.join(output_dir, ANALYSIS_JSON)
    try:
        _write_lines(script, _analysis_lines(report_ctx, design, blacklist_path))
    except (OSError, EquivError) as exc:
        budget.spent("writing the analysis script")
        return "inconclusive", None, f"could not write the analysis script ({exc})"
    expired = budget.spent("writing the analysis script")
    if expired:
        return "inconclusive", None, expired
    stdout, failure = _run(
        report_ctx,
        script,
        budget,
        os.path.join(output_dir, ANALYSIS_LOG),
        option_path=blacklist_path or report_ctx.encfile,
    )
    if failure is not None:
        return "inconclusive", None, f"the analysis {failure}"
    return _plan_analysis(design, signals, stdout, paths, budget)


def _plan_analysis(
    design: str,
    signals: tuple[str, ...],
    stdout: str,
    paths: dict[str, str | None],
    budget: Budget,
) -> tuple[str, ProofPlan | None, str | None]:
    document = _load(design)
    expired = budget.spent("loading the analysis design JSON")
    if expired:
        return "inconclusive", None, expired
    if document is None:
        return "inconclusive", None, "the analysis produced no readable design JSON"
    paths["reset_design_path"] = design
    try:
        plan = plan_proof(document, signals, _ENCODER_RE.findall(stdout))
        expired = budget.spent("planning the reset proof")
        if expired:
            return "inconclusive", None, expired
        if not isinstance(plan, ProofPlan):
            return plan[0], None, plan[1]
        with open(design, "w", encoding="utf-8") as handle:
            json.dump(document, handle)
    except OSError as exc:
        budget.spent("writing the proof design JSON")
        return "inconclusive", None, f"the proof design was not written ({exc})"
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        budget.spent("preparing the proof design JSON")
        return (
            "inconclusive",
            None,
            f"the analysis export is not a Yosys design ({exc!r})",
        )
    expired = budget.spent("writing the proof design JSON")
    if expired:
        return "inconclusive", None, expired
    return "ok", plan, None


def _classify(stdout: str, base: str, implied: bool = False) -> tuple[str, str | None]:
    """``(status, reason)`` of the proof script's ``sat`` invocations: the
    faithfulness proof, the reset implication when ``implied``, then the model
    query and the proof of the ``base`` start."""

    sections = _SAT_PASS_RE.split(stdout)[1:]
    if len(sections) != 3 + implied:
        return "inconclusive", "the solver reported no verdict"
    faithful, query, proof = sections[0], sections[-2], sections[-1]
    status, diagnostics = _classify_sat_result(faithful)
    if status == "counterexample":
        return "unfaithful", _UNFAITHFUL
    if status == "equivalent" and implied:
        status, diagnostics = _classify_sat_result(sections[1])
        if status == "counterexample":
            return "inconclusive", _NOT_IMPLIED
    if status == "equivalent":
        if _SAT_NO_MODEL_RE.search(query):
            return "inconclusive", _NO_START[base]
        if not _SAT_MODEL_RE.search(query):
            return "inconclusive", "the solver gave no verdict on the start"
        status, diagnostics = _classify_sat_result(proof)
        if status == "counterexample":
            return "failed", _MISMATCH[base]
        if status == "equivalent":
            return "proven", None
    return "inconclusive", (
        "; ".join(d["message"] for d in diagnostics) or "the solver reported no verdict"
    )


def _prove(
    report_ctx: _SequentialReportContext,
    output_dir: str,
    paths: dict[str, str | None],
    plan: ProofPlan,
    budget: Budget,
) -> tuple[str, str | None]:
    """Run SAT with the budget left after analysis and proof setup."""

    script = os.path.join(output_dir, PROOF_SCRIPT)
    try:
        _write_lines(
            script,
            _proof_lines(
                os.path.join(output_dir, ANALYSIS_JSON),
                plan,
                report_ctx.induction_depth,
                max(1, round(budget.remaining)),
            ),
        )
    except OSError as exc:
        budget.spent("writing the proof script")
        return "inconclusive", f"could not write the proof script ({exc})"
    paths["reset_script_path"] = script
    expired = budget.spent("writing the proof script")
    if expired:
        return "inconclusive", expired
    log = os.path.join(output_dir, PROOF_LOG)
    stdout, failure = _run(report_ctx, script, budget, log)
    paths["reset_log_path"] = log
    if failure is not None:
        return "inconclusive", f"the proof {failure}"
    verdict = _classify(stdout, _base(plan), bool(plan.implied_nets))
    expired = budget.spent("classifying the reset proof")
    if expired:
        return (
            "inconclusive",
            f"exceeded the {budget.timeout_s}s budget classifying the proof",
        )
    return verdict


def run_reset_check(
    report_ctx: _SequentialReportContext, blacklist_path: str | None = None
) -> ResetOutcome:
    """Run the check for one map-based pair; never raises, since every
    failure is an outcome the caller reports. ``timeout_s`` is the check's
    own budget, shared by its two Yosys runs the way the register-transition
    check shares its own. ``blacklist_path`` is the one the proof being
    anchored used, ``None`` when it paired every wire."""

    paths: dict[str, str | None] = {
        "reset_design_path": None,
        "reset_script_path": None,
        "reset_log_path": None,
    }
    output_dir = report_ctx.output_dir or "."
    encoding = report_ctx.fsm_encoding
    assert encoding is not None and report_ctx.encfile is not None
    budget = Budget(report_ctx.timeout_s)
    status, plan, reason = _analyze(
        report_ctx, encoding.encoding.signals, output_dir, paths, blacklist_path, budget
    )
    signals, resets = None, None
    if plan is not None:
        signals, resets = plan.signals, plan.resets
        status, reason = _prove(report_ctx, output_dir, paths, plan, budget)
    return _outcome(
        status,
        round(budget.elapsed, 3),
        paths,
        reason=reason,
        signals=signals,
        resets=resets,
    )
