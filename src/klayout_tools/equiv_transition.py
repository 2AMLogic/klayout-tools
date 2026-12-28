"""The register-transition correspondence proof of the ``"yosys-sequential"``
engine (issue #8185).

Stage 1 of :mod:`klayout_tools.equiv_sequential` pairs gold/gate wires *by
name* (``equiv_make``). A synthesis or mapping step that renumbers instances
leaves same-named wires meaning different things -- and registers under
different auto-generated instance names -- so the name-based register
correspondence never forms and the proof stops at ``"inconclusive"`` even for
a pair that is equivalent. This stage proves such a pair from the
**transition relation** instead of from names:

1. **Analyze.** Load the same designs as stage 1, lower every flip-flop with
   ``simplemap`` to a one-bit cell and ``check -assert`` both modules, then
   export them as Yosys JSON (:mod:`klayout_tools.equiv_transition_miter`
   explains why an alias is a shared bit id there).
2. **Map.** (:mod:`klayout_tools.equiv_transition_map`.) Two registers
   correspond when a *stable* public name (no auto-generated ``_<n>_``
   hierarchy component) aliases both Q nets -- or, failing that, with every
   ``/`` of a name read as ``.`` (``u_c/q`` is ``u_c.q``, issue #11218), used
   only if that yields a map. The map must be total and one-to-one on both
   sides, with identical cell types, identical input ports and compatible
   ``init`` values; anything else is unsupported and the fallback runs on.
3. **Prove.** Remove every flip-flop, make each pair's Q one shared input and
   assert case-equality of every primary output bit and every flip-flop input
   bit (D, C, R, E, ...). ``sat -set-def-inputs -prove-asserts`` then proves
   them equal for *every* state and input. With matching types, equal inputs
   preserve the correspondence at the next clock edge, so by induction the
   designs are equivalent from every corresponding initial state -- the claim
   stage 1's ``equiv_induct`` makes, established without relying on names.

Soundness: the map is only a *hint*; the SAT proof is the evidence, and a
wrong or incomplete hint can only fail to prove. A found model (a state and
input where some compared bit differs) is **not** a mismatch verdict -- it is
reported as ``not_proven`` and the bounded stage-2 search decides as before.
Unsupported state (latches, memories, formal cells), a timeout or a Yosys
error all fall back the same way. The proof is two-valued like the rest of
``klt equiv``, except that ``x`` constants are modelled (``-set-def-inputs``
implies undef modelling), so two sides that resolve an ``x`` differently do
not prove.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ._yosys_error_messages import yosys_error_message
from ._yosys_script import yosys_path_token
from .equiv_elaboration import paired_design_lines
from .equiv_transition_budget import Budget
from .equiv_transition_map import plan
from .equiv_transition_miter import MODULE, Comparison, Plan, Register, build_miter
from .equiv_yosys import (
    _classify_sat_result,
    _parse_signal_table,
    _run_yosys_subprocess,
    _write_yosys_log,
)

#: Artifact file names, all under the request's ``.klt/equiv/`` directory.
ANALYSIS_SCRIPT = "equiv_seq_transition_analysis.ys"
ANALYSIS_LOG = "equiv_seq_transition_analysis.log"
ANALYSIS_JSON = "equiv_seq_transition_design.json"
MITER_JSON = "equiv_seq_transition_miter.json"
PROOF_SCRIPT = "equiv_seq_transition.ys"
PROOF_LOG = "equiv_seq_transition.log"


@dataclass(frozen=True)
class TransitionOutcome:
    """What the transition stage established. ``status`` is ``proven``,
    ``not_proven``, ``unsupported`` or ``inconclusive``; ``block`` is the
    report's ``transition_check`` object, carrying ``elapsed_s`` as well
    (#8204); ``diagnostic`` is the one ``diagnostics`` entry the stage
    contributes; a path is ``None`` for whatever the stage never wrote."""

    status: str
    elapsed_s: float
    block: dict[str, Any]
    diagnostic: dict[str, str]
    miter_path: str | None = None
    script_path: str | None = None
    log_path: str | None = None

    def terminal_diagnostic(self) -> dict[str, str]:
        """Explain a fallback when the stage-1 timeout rules out stage 2; a
        proven outcome has nothing to explain and keeps its own diagnostic."""
        if self.status == "proven":
            return dict(self.diagnostic)
        summary = _fallback_summary(self.status, self.block["reason"])
        return {
            **self.diagnostic,
            "message": f"{summary}. Stage 2 was skipped after the stage 1 timeout.",
        }


# --------------------------------------------------------------------------- #
# Yosys scripts
# --------------------------------------------------------------------------- #


def _write_lines(path: str, lines: list[str]) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _write_analysis_script(
    path: str,
    *,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    json_path: str,
    elaborated_path: str | None = None,
) -> None:
    """Stage 1's own preparation of both sides, then ``simplemap`` (one-bit
    flip-flop cells), ``check -assert`` (no combinational loop, no conflicting
    driver, no used-but-undriven wire: a circuit whose functions are not well
    defined is unsupported, never proven) and the JSON export the mapping is
    computed from. Every path is absolute, like stage 1's own scripts."""

    lines = paired_design_lines(gold, gate, port_map, elaborated_path)
    lines += ["simplemap", "check -assert", f"write_json {yosys_path_token(json_path)}"]
    _write_lines(path, lines)


def _write_proof_script(path: str, *, miter_path: str, sat_timeout_s: int) -> None:
    """``-set-def-inputs`` makes every module input -- the shared primary
    inputs *and* the shared state bits -- a defined Boolean, so the proof
    covers every state; ``-show-public`` lists the comparison wires so a found
    model names exactly which bits differ."""

    _write_lines(
        path,
        [
            f"read_json {yosys_path_token(miter_path)}",
            "sat -set-def-inputs -prove-asserts -show-public "
            f"-timeout {sat_timeout_s} {MODULE}",
        ],
    )


# --------------------------------------------------------------------------- #
# Driver
# --------------------------------------------------------------------------- #

_Outcome = tuple[str, Plan | str, float]


def _diagnostic(severity: str, code: str, message: str) -> dict[str, str]:
    return {"severity": severity, "code": code, "message": message}


def _details(
    pairs: list[tuple[Register, Register, str]], compared: dict[str, int]
) -> dict[str, Any]:
    """The ``transition_check`` fields that describe an established map:
    register counts, flip-flop types, compared bit counts and the stable
    names identifying every pair."""

    types = Counter(left.type for left, _, _ in pairs)
    return {
        "registers": {"gold": len(pairs), "gate": len(pairs), "mapped": len(pairs)},
        "register_types": dict(sorted(types.items())),
        "compared": compared,
        "mapping": [
            {
                "names": [
                    f"{name}[{index}]" for name, index in sorted(left.keys & right.keys)
                ],
                "type": left.type,
            }
            for left, right, _ in pairs
        ],
    }


def _block(
    status: str,
    details: dict[str, Any],
    reason: str | None,
    violations: list[str] | None,
) -> dict[str, Any]:
    block: dict[str, Any] = {
        "status": status,
        "registers": None,
        "register_types": None,
        "compared": None,
        "mapping": None,
        "violations": violations,
        "reason": reason,
        "hierarchy_separator_normalised": False,
    }
    block.update(details)
    return block


def _outcome(
    status: str,
    elapsed_s: float,
    block: dict[str, Any],
    diagnostic: dict[str, str],
    paths: dict[str, str | None],
) -> TransitionOutcome:
    # The stage's own elapsed time rides on every block (#8204), so a report
    # can be split between its stages: the envelope's `elapsed_s` is the sum.
    elapsed_s = round(elapsed_s, 3)
    block["elapsed_s"] = elapsed_s
    return TransitionOutcome(
        status,
        elapsed_s,
        block,
        diagnostic,
        paths["miter_path"],
        paths["script_path"],
        paths["log_path"],
    )


def _fallback_summary(status: str, reason: str) -> str:
    return (
        f"register-transition check {status.replace('_', ' ')}: {reason} -- "
        "not a mismatch verdict by itself"
    )


def _fallback(
    status: str,
    reason: str,
    elapsed_s: float,
    paths: dict[str, str | None],
    details: dict[str, Any] | None = None,
    violations: list[str] | None = None,
) -> TransitionOutcome:
    severity, code = {
        "not_proven": ("info", "equiv_transition_not_proven"),
        "unsupported": ("info", "equiv_transition_unsupported"),
    }.get(status, ("warning", "equiv_transition_inconclusive"))
    summary = _fallback_summary(status, reason)
    message = f"{summary}; the bounded counterexample search (stage 2) decides"
    return _outcome(
        status,
        elapsed_s,
        _block(status, details or {}, reason, violations),
        _diagnostic(severity, code, message),
        paths,
    )


def _load_analysis(path: str) -> tuple[dict[str, Any], str | None]:
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError) as exc:
        return {}, f"the analysis produced no readable design JSON ({exc})"
    if not isinstance(document, dict):
        return {}, "the analysis produced no readable design JSON"
    return document, None


def _analyze(
    *,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
    run_yosys: Callable[..., Any],
    budget: Budget,
    elaborated_path: str | None,
) -> _Outcome:
    """Run the analysis script and map the registers:
    ``("planned", plan, elapsed)`` or ``(status, reason, elapsed)``. The
    design JSON load and a failed register map are charged against
    ``budget`` as they end; :func:`_prove` charges an established one."""

    script = os.path.join(output_dir, ANALYSIS_SCRIPT)
    try:
        _write_analysis_script(
            script,
            gold=gold,
            gate=gate,
            port_map=port_map,
            json_path=os.path.join(output_dir, ANALYSIS_JSON),
            elaborated_path=elaborated_path,
        )
    except OSError as exc:
        return "inconclusive", f"could not write the analysis script ({exc})", 0.0
    analysis = run_yosys(script, timeout_s, yosys_binary)
    _write_yosys_log(os.path.join(output_dir, ANALYSIS_LOG), analysis)
    budget.ran(analysis)
    if analysis.timed_out:
        return (
            "inconclusive",
            f"the analysis did not complete within {timeout_s}s (process killed)",
            budget.elapsed,
        )
    if analysis.returncode != 0:
        return (
            "unsupported",
            yosys_error_message(analysis.stdout, analysis.stderr, analysis.returncode),
            budget.elapsed,
        )
    document, problem = _load_analysis(os.path.join(output_dir, ANALYSIS_JSON))
    expired = budget.spent("loading the analysis design JSON")
    problem = problem or expired
    if problem:
        return "inconclusive", problem, budget.elapsed
    mapped = plan(document)
    if isinstance(mapped, str):
        budget.spent("mapping the registers")
        return "unsupported", mapped, budget.elapsed
    return "planned", mapped, budget.elapsed


def _classify(
    stdout: str, comparisons: list[Comparison]
) -> tuple[str, list[str] | None, str | None]:
    """Map the solver's verdict to ``(status, violations, reason)``. A found
    model is ``not_proven``, naming the differing bits -- never a mismatch."""

    status, diagnostics = _classify_sat_result(stdout)
    if status == "equivalent":
        return status, None, None
    if status == "counterexample":
        signals = _parse_signal_table(stdout)
        failed = [c.label for c in comparisons if signals.get(c.wire) == "0"]
        return (
            "not_proven",
            failed,
            "found a state and input where compared bits differ: "
            + (", ".join(failed) or "the solver did not report which"),
        )
    return (
        "inconclusive",
        None,
        "; ".join(d["message"] for d in diagnostics)
        or "the solver reported no verdict",
    )


def _compared_counts(comparisons: list[Comparison]) -> dict[str, int]:
    return {
        "output_bits": sum(c.label.startswith("out.") for c in comparisons),
        "register_input_bits": sum(c.label.startswith("reg.") for c in comparisons),
    }


def _prove(
    mapped: Plan,
    *,
    output_dir: str,
    yosys_binary: str,
    run_yosys: Callable[..., Any],
    budget: Budget,
    paths: dict[str, str | None],
) -> TransitionOutcome:
    """Write the comparison circuit and script, run ``sat`` and classify its
    verdict. A circuit with nothing to assert proves nothing, so an empty
    comparison list is ``unsupported`` before any proof artifact is written.
    Building and writing the circuit are charged against ``budget``, and the
    proof run gets only what is left: with none left it does not start.
    Never raises: every failure is an outcome to fall back from. The proven
    message names the separator normalisation when it mapped (issue #11218)."""

    gold, gate, pairs, normalised = mapped
    expired = budget.spent("mapping the registers")
    if expired:
        return _fallback("inconclusive", expired, budget.elapsed, paths)
    miter, comparisons = build_miter(gold, gate, pairs)
    expired = budget.spent("building the comparison circuit")
    if not comparisons:
        return _fallback(
            "unsupported",
            "the comparison circuit asserts nothing",
            budget.elapsed,
            paths,
        )
    if expired:
        return _fallback("inconclusive", expired, budget.elapsed, paths)
    miter_path = os.path.join(output_dir, MITER_JSON)
    script_path = os.path.join(output_dir, PROOF_SCRIPT)
    paths["miter_path"], paths["script_path"] = miter_path, script_path
    try:
        with open(miter_path, "w", encoding="utf-8") as handle:
            json.dump({"creator": "klt equiv transition", "modules": miter}, handle)
        _write_proof_script(
            script_path,
            miter_path=miter_path,
            sat_timeout_s=max(1, round(budget.remaining)),
        )
    except OSError as exc:
        return _fallback(
            "inconclusive",
            f"could not write the proof artifacts ({exc})",
            budget.elapsed,
            paths,
        )
    expired = budget.spent("writing the proof artifacts")
    if expired:
        return _fallback("inconclusive", expired, budget.elapsed, paths)
    proof_timeout = max(round(budget.remaining, 3), 0.001)
    proof = run_yosys(script_path, proof_timeout, yosys_binary)
    log_path = os.path.join(output_dir, PROOF_LOG)
    paths["log_path"] = log_path
    _write_yosys_log(log_path, proof)
    budget.ran(proof)
    elapsed = budget.elapsed
    if proof.timed_out:
        return _fallback(
            "inconclusive",
            f"the proof did not complete within {proof_timeout}s (process killed)",
            elapsed,
            paths,
        )
    if proof.returncode != 0:
        return _fallback(
            "inconclusive",
            yosys_error_message(proof.stdout, proof.stderr, proof.returncode),
            elapsed,
            paths,
        )
    status, violations, reason = _classify(proof.stdout, comparisons)
    details = _details(pairs, _compared_counts(comparisons))
    if status == "equivalent":
        compared = details["compared"]
        names = "stable RTL names" + (" with '/' read as '.'" if normalised else "")
        message = (
            f"register-transition correspondence proof succeeded: {len(pairs)} "
            f"register pair(s) mapped one-to-one by {names}; all "
            f"{compared['output_bits']} primary output bit(s) and "
            f"{compared['register_input_bits']} flip-flop input bit(s) proven "
            "equal for every state and input"
        )
        return _outcome(
            "proven",
            elapsed,
            _block("proven", details, None, []),
            _diagnostic("info", "equiv_transition_proven", message),
            paths,
        )
    return _fallback(status, reason or "", elapsed, paths, details, violations)


def run_transition_check(
    *,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str],
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
    run_yosys: Callable[..., Any] = _run_yosys_subprocess,
    elaborated_path: str | None = None,
) -> TransitionOutcome:
    """Run the register-transition correspondence proof for one pair; never
    raises, since every failure is an outcome the caller falls back from.
    ``timeout_s`` is the stage's own budget (#10996): each Yosys run is
    bounded by what is left of it, and the post-processing between the runs
    -- the design JSON load, the register map, the comparison circuit build
    and write -- is charged against it too, so a large design ends
    ``inconclusive`` with a report instead of running past the budget. The
    budget is checked between phases, so one uninterruptible phase can
    overshoot it. Once a map is established, its block records whether it
    came from separator normalisation (issue #11218)."""

    paths: dict[str, str | None] = {
        "miter_path": None,
        "script_path": None,
        "log_path": None,
    }
    budget = Budget(timeout_s)
    status, mapped, elapsed = _analyze(
        gold=gold,
        gate=gate,
        port_map=port_map,
        output_dir=output_dir,
        timeout_s=timeout_s,
        yosys_binary=yosys_binary,
        run_yosys=run_yosys,
        budget=budget,
        elaborated_path=elaborated_path,
    )
    if isinstance(mapped, str):
        return _fallback(status, mapped, elapsed, paths)
    outcome = _prove(
        mapped,
        output_dir=output_dir,
        yosys_binary=yosys_binary,
        run_yosys=run_yosys,
        budget=budget,
        paths=paths,
    )
    outcome.block["hierarchy_separator_normalised"] = mapped.separator_normalised
    return outcome
