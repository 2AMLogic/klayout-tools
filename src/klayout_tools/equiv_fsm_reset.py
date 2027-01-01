"""A mapped sequential proof needs faithful re-encoding and a corresponding
start in addition to induction (issue #10176).

1. Analyze the same pairs as stage 1 with ``equiv_make -make_assert -encfile``
   and its blacklist; export JSON for :mod:`klayout_tools.equiv_fsm_design`.
2. Prove that each defined bit of the decoded and re-encoded register equals
   the gate's own bit (``sat -prove-x``). Unmapped codes re-encode to ``x``;
   the induction's ``-undef`` treats them as proving nothing.
3. Using ``clk2fflogic``, establish correspondence for one step more than
   the induction depth. Inputs are defined Boolean values, registers are
   undefined except for declared initial values, and the gold's external
   reset inputs are held active for the start. Prove any other resets are
   implied by those inputs. For synchronous resets (#10270), search for a
   window of ticking clocks under reset. Query for a defined start and rule
   out any undefined start, excluding vacuous proofs and starts defined for
   only some inputs. After that start, induction covers every input.

An absent, unfaithful or unanchored mapping, a reset that does not reach the
mapped registers, contradictory constraints, unsupported state, timeout or
Yosys failure cannot establish equivalence.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import equiv_fsm_sync
from ._yosys_error_messages import yosys_error_message
from ._yosys_script import read_json_lines, write_json_lines
from .equiv_coverage import imported_asserts
from .equiv_elaboration import paired_design_lines
from .equiv_errors import EquivError
from .equiv_fsm_design import MAP_MODULE, MODULE, STATES, ProofPlan, plan_from_analysis
from .equiv_fsm_encoding import _equiv_make_options
from .equiv_paths import engine_run_kwargs
from .equiv_transition_budget import Budget
from .equiv_yosys import (
    _SAT_MODEL_RE,
    _SAT_NO_MODEL_RE,
    _SAT_PASS_RE,
    _classify_sat_result,
    _write_yosys_log,
)

if TYPE_CHECKING:
    from .equiv_seq_stage1 import _SequentialReportContext

#: A Yosys run reads ``<stem>.ys`` and leaves ``<stem>.log`` in its run directory.
ANALYSIS = "equiv_seq_reset_analysis"
ANALYSIS_SCRIPT = f"{ANALYSIS}.ys"
ANALYSIS_LOG = f"{ANALYSIS}.log"
ANALYSIS_JSON = "equiv_seq_reset_design.json"
PROOF = "equiv_seq_reset"
PROOF_SCRIPT = f"{PROOF}.ys"
PROOF_LOG = f"{PROOF}.log"

#: Why each start could not be established, why a start the first query found
#: is not defined for every initial state, and what a failed proof means.
_NO_START = {
    "reset": "no start has every mapped state register defined at the end of "
    "the reset's hold (one cycle under an asynchronous reset, the window of "
    "a synchronous one), where it reaches the state machine later or not at "
    "all, or the assumptions contradict",
    "initial": "no start has every mapped state register defined by the "
    "declared initial values, or those values contradict",
}
_NOT_FORCED = {
    "reset": "at the end of the reset's hold some initial state leaves a "
    "mapped state register undefined: the reset does not drive it, or does "
    "so only for some ordinary inputs",
    "initial": "some bit of a mapped state register declares no initial value",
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
    ``inconclusive``; ``block`` is the report's ``reset_check`` object;
    ``diagnostic`` is the entry it contributes (``None`` when it proved);
    ``artifacts`` holds a path for what it wrote."""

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
    same pairs: a wire stage 1 stopped pairing is not compared here either.
    ``named_design`` is the re-encoded proof's own pairing (issue #12355)."""

    lines = (
        read_json_lines(*report_ctx.named_design)
        if report_ctx.named_design
        else paired_design_lines(
            report_ctx.inputs.gold,
            report_ctx.inputs.gate,
            report_ctx.port_map or {},
            report_ctx.elaborated_path,
        )
    )
    options = _equiv_make_options(blacklist_path, report_ctx.encfile)
    lines.append(f"equiv_make -make_assert{options} gold gate {MODULE}")
    return [*lines, f"hierarchy -top {MODULE}", *write_json_lines(json_path)]


def _proof_lines(
    json_path: str, plan: ProofPlan, induction_depth: int, sat_timeout_s: int
) -> list[str]:
    """The faithfulness proof, the reset implication when the pair has resets
    the contract does not hold, then two model queries and a proof of the
    start, which covers one step more than the induction depth past
    :attr:`ProofPlan.start_step`, so the induction has that many equal steps
    with defined state to stand on. Every module input is a defined Boolean
    (``-set-def-inputs``: with undef modelling on, an ``x`` input would
    violate every comparison for free); ``sat`` applies declared initial
    values with or without a reset held.

    The first query asks for a start with every mapped gold register defined
    -- without one the proof would hold on ``x === x`` alone -- and the
    second for one with a bit undefined, which must find none. A synchronous
    reset is held, and every clock ticked, only through the window ending at
    that step; the comparisons are claimed from there on, with the reset
    released and the clock free."""

    timeout = f"-timeout {sat_timeout_s}"
    faithful = " ".join(f"-prove-x {new} {old}" for new, old in plan.faithful)
    active = "".join(
        f" -prove {net} 1'b{level}" for net, level in plan.implied_nets.items()
    )
    at = plan.start_step
    if plan.edges:
        held = equiv_fsm_sync.window(plan, at)
        skip, depth = f" -prove-skip {at - 1}", at + max(2, induction_depth)
    else:
        held = "".join(
            f" -set {net} 1'b{level}" for net, level in plan.reset_nets.items()
        )
        skip, depth = "", max(2, induction_depth) + 1
    start = f"sat -seq {depth} -set-init-undef -enable_undef -set-def-inputs{held}"
    implication = (
        [f"{start} -prove-skip 1{active} {timeout} {MODULE}"] if active else []
    )
    return [
        *read_json_lines(json_path, plan.autoidx),
        f"sat -enable_undef -set-def-inputs {faithful} {timeout} {MAP_MODULE}",
        "clk2fflogic",
        *implication,
        f"{start} -set-def-at {at} {STATES} -show-ports {MODULE}",
        f"{start} -set-any-undef-at {at} {STATES} -show-ports {MODULE}",
        f"{start}{skip} -prove-asserts {timeout} {MODULE}",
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
    plan: ProofPlan | None,
    imports: int | None,
) -> ResetOutcome:
    """The outcome for ``status``; ``unfaithful`` is a failed check under its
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
    coverage = {**plan.coverage, "imported_asserts": imports} if plan else None
    return ResetOutcome(
        status,
        elapsed_s,
        {
            "status": status,
            "signals": plan.signals if plan else [],
            "resets": plan.resets if plan else None,
            "coverage": coverage,
            "reason": reason,
            "elapsed_s": elapsed_s,
        },
        diagnostic,
        paths,
    )


def _run(
    report_ctx: _SequentialReportContext,
    output_dir: str,
    stem: str,
    lines: list[str],
    budget: Budget,
    what: str,
    paths: dict[str, str | None] | None = None,
    *,
    option_path: str | None = None,
) -> tuple[str, str | None]:
    """Write ``lines`` to ``<output_dir>/<stem>.ys`` and run Yosys on it, one
    budgeted run of the ``what`` stage leaving ``<stem>.log`` beside it:
    ``(stdout, failure)``, the failure naming the stage. ``paths``, when
    given, records the proof's script and log as attempted."""

    script = os.path.join(output_dir, f"{stem}.ys")
    log = f"{script[:-3]}.log"
    try:
        _write_lines(script, lines)
    except OSError as exc:
        budget.spent(f"writing the {what} script")
        return "", f"could not write the {what} script ({exc})"
    if paths is not None:
        paths["reset_script_path"] = script
    expired = budget.spent(f"writing the {what} script")
    if expired:
        return "", expired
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
    if paths is not None:
        paths["reset_log_path"] = log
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
    """``(status, plan, reason)`` of the analysis: ``"ok"`` with the plan
    (and the export rewritten with what it refers to), else why there is
    nothing to prove."""

    design = os.path.join(output_dir, ANALYSIS_JSON)
    try:
        lines = _analysis_lines(report_ctx, design, blacklist_path)
    except (OSError, EquivError) as exc:
        budget.spent("writing the analysis script")
        return "inconclusive", None, f"could not write the analysis script ({exc})"
    stdout, failure = _run(
        report_ctx,
        output_dir,
        ANALYSIS,
        lines,
        budget,
        "analysis",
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
        plan = plan_from_analysis(document, signals, stdout)
        expired = budget.spent("planning the reset proof")
        if expired:
            return "inconclusive", None, expired
        if isinstance(plan, ProofPlan) and plan.synchronous:
            plan = equiv_fsm_sync.plan(document, plan)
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


def _queried(section: str, wanted: bool, short: str) -> str | None:
    """Why the model query in ``section`` falls short: no model where one
    was ``wanted``, one where none was, or no verdict (``short`` names it)."""

    if _SAT_MODEL_RE.search(section):
        return None if wanted else short
    if _SAT_NO_MODEL_RE.search(section):
        return short if wanted else None
    return "the solver gave no verdict on the start"


def _classify(
    stdout: str, base: str, implied: bool = False
) -> tuple[str, str | None, int | None]:
    """``(status, reason, imports)`` of the proof script's ``sat`` invocations: the
    faithfulness proof, the reset implication when ``implied``, the queries
    for a defined ``base`` start and for one defined for every initial
    state, then the proof of the start."""

    sections = _SAT_PASS_RE.split(stdout)[1:]
    if len(sections) != 4 + implied:
        return "inconclusive", "the solver reported no verdict", None
    status, reason = _verdict(sections, base, implied)
    return status, reason, imported_asserts(sections[-1])


def _verdict(sections: list[str], base: str, implied: bool) -> tuple[str, str | None]:
    query, forced, proof = sections[-3:]
    status, diagnostics = _classify_sat_result(sections[0])
    if status == "counterexample":
        return "unfaithful", _UNFAITHFUL
    if status == "equivalent" and implied:
        status, diagnostics = _classify_sat_result(sections[1])
        if status == "counterexample":
            return "inconclusive", _NOT_IMPLIED
    if status == "equivalent":
        reason = _queried(query, True, _NO_START[base]) or _queried(
            forced, False, _NOT_FORCED[base]
        )
        if reason is not None:
            return "inconclusive", reason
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
) -> tuple[str, str | None, int | None]:
    """Run SAT with the budget left after analysis and proof setup."""

    stdout, failure = _run(
        report_ctx,
        output_dir,
        PROOF,
        _proof_lines(
            os.path.join(output_dir, ANALYSIS_JSON),
            plan,
            report_ctx.induction_depth,
            max(1, round(budget.remaining)),
        ),
        budget,
        "proof",
        paths,
    )
    if failure is not None:
        return "inconclusive", f"the proof {failure}", None
    base = "reset" if plan.reset_nets else "initial"
    verdict = _classify(stdout, base, bool(plan.implied_nets))
    expired = budget.spent("classifying the reset proof")
    if expired:
        return (
            "inconclusive",
            f"exceeded the {budget.timeout_s}s budget classifying the proof",
            None,
        )
    return verdict


def run_reset_check(
    report_ctx: _SequentialReportContext, blacklist_path: str | None = None
) -> ResetOutcome:
    """Run the check for one map-based pair; never raises, since every
    failure is an outcome the caller reports. ``timeout_s`` is the budget
    its Yosys runs share; ``blacklist_path`` is the anchored proof's own."""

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
    if plan is not None and plan.synchronous:
        status, plan, reason = equiv_fsm_sync.run_search(
            report_ctx,
            output_dir,
            os.path.join(output_dir, ANALYSIS_JSON),
            plan,
            budget,
            _run,
        )
    imports = None
    if plan is not None:
        status, reason, imports = _prove(report_ctx, output_dir, paths, plan, budget)
    return _outcome(
        status,
        round(budget.elapsed, 3),
        paths,
        reason=reason,
        plan=plan,
        imports=imports,
    )
