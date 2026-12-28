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
   only if that yields a map. The map must be total, with identical cell
   types, identical input ports and compatible ``init`` values on each pair,
   and the primary interfaces identical. It is one-to-one unless a stable
   name covers several flip-flops on one side only -- synthesis, or the
   preparation's own ``opt -noff``, merges flip-flops with visibly identical
   inputs (issue #11227). Such a group counts as one state bit once a SAT
   check of that side alone, every state bit free and independent, proves
   each of its input ports equal across the members; a duplicated pipeline
   stage is proven once the stage before it is one state bit. Members without
   a shared declared ``init`` value may also start apart, so the join is kept
   only when at most one member feeds a primary output or cell input
   (:mod:`klayout_tools.equiv_transition_startup`). ``opt -noff`` hides such
   members, so a map that needs a join is made on a second export of both
   sides without it, holding the registers as stored. A proof on such a map
   also asserts that no flip-flop input can be ``x``, since its states are
   taken to be 0 or 1. What is not
   established, and anything else the map cannot handle, is unsupported and the
   existing fallback (stage 2) runs unchanged.
3. **Prove.** Remove every flip-flop, make each pair's Q one shared input
   and assert case-equality of every primary output bit and every flip-flop
   input bit (D, C, R, E, ...). ``sat -set-def-inputs -prove-asserts`` then proves
   them equal for *every* state and input. With matching types, equal inputs
   preserve the correspondence at the next clock edge, so by induction the
   designs are equivalent from every corresponding initial state -- the claim
   stage 1's ``equiv_induct`` makes, established without relying on names.
   For an uninitialized group the shared bit can take the initial value of
   its sole reader-visible member. Every unread member can then differ from
   the shared bit without affecting outputs or any flip-flop's inputs.

Soundness: the map is only a *hint*; the SAT proof is the evidence, and a
wrong or incomplete hint can only fail to prove. A joined group is not a
hint: it rests on its own duplicate proof, which quantifies over the
members' states independently. A found model (a state and input where some
compared bit differs) is **not** a mismatch verdict -- it is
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
from functools import partial
from typing import Any

from ._yosys_error_messages import yosys_error_message
from ._yosys_script import yosys_path_token
from .equiv_elaboration import paired_design_lines
from .equiv_transition_budget import Budget
from .equiv_transition_duplicate import prove_duplicates
from .equiv_transition_map import duplicate_groups, plan
from .equiv_transition_miter import MODULE, Plan, Sharing, build_miter
from .equiv_transition_outcome import (
    TransitionOutcome,
    _block,
    _details,
    _diagnostic,
    _fallback,
    _outcome,
    classify,
)
from .equiv_transition_startup import (
    require_defined,
    reset_problem,
    startup_problem,
    undefined_reason,
    unmapped_path,
)
from .equiv_yosys import _run_yosys_subprocess

#: Artifact file names, all under the request's ``.klt/equiv/`` directory.
ANALYSIS_SCRIPT = "equiv_seq_transition_analysis.ys"
ANALYSIS_LOG = "equiv_seq_transition_analysis.log"
ANALYSIS_JSON = "equiv_seq_transition_design.json"
#: The second analysis a join needs (issue #11227): the registers as the
#: designs store them, before ``opt -noff`` merged any.
STORED_SCRIPT = "equiv_seq_transition_stored.ys"
STORED_LOG = "equiv_seq_transition_stored.log"
STORED_JSON = "equiv_seq_transition_stored_design.json"
MITER_JSON = "equiv_seq_transition_miter.json"
PROOF_SCRIPT = "equiv_seq_transition.ys"
PROOF_LOG = "equiv_seq_transition.log"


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
    coalesce: bool = True,
) -> None:
    """Stage 1's own preparation of both sides, then ``simplemap`` (one-bit
    flip-flop cells), ``check -assert`` (no combinational loop, no conflicting
    driver, no used-but-undriven wire: a circuit whose functions are not well
    defined is unsupported, never proven) and the JSON export the mapping is
    computed from. Every path is absolute, like stage 1's own scripts. The
    stored analysis also exports the cells before ``simplemap``."""

    lines = paired_design_lines(
        gold, gate, port_map, elaborated_path, coalesce=coalesce
    )
    if not coalesce:
        lines.append(f"write_json {yosys_path_token(unmapped_path(json_path))}")
    lines += ["simplemap", "check -assert", f"write_json {yosys_path_token(json_path)}"]
    _write_lines(path, lines)


def _write_proof_script(
    path: str, *, miter_path: str, sat_timeout_s: int, merge_cells: bool = False
) -> None:
    """``-set-def-inputs`` makes every module input -- the shared primary
    inputs *and* the shared state bits -- a defined Boolean, so the proof
    covers every state; ``-show-public`` lists the comparison wires so a found
    model names exactly which bits differ. ``merge_cells`` shares identical
    combinational cells across the sides first, assertions excepted: without
    ``opt -noff`` nothing has, and a wide operator then dominates the run."""

    lines = [f"read_json {yosys_path_token(miter_path)}"]
    if merge_cells:
        lines.append("opt_merge * t:$assert %d")
    lines.append(
        "sat -set-def-inputs -prove-asserts -show-public "
        f"-timeout {sat_timeout_s} {MODULE}"
    )
    _write_lines(path, lines)


# --------------------------------------------------------------------------- #
# Driver
# --------------------------------------------------------------------------- #

#: ``(status, payload, elapsed)``: ``payload`` is the analysis export after
#: ``_analyze``, the plan once mapped, or the reason on any other status.
_Outcome = tuple[str, Any, float]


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
    stored_path: str | None,
    stored: bool = False,
) -> _Outcome:
    """Run the analysis script and load its design export:
    ``("planned", document, elapsed)`` or ``(status, reason, elapsed)``.
    The design JSON load is charged against ``budget`` as it ends.
    ``stored`` exports the registers before ``opt -noff``, using the stored
    RTLIL when elaboration prepared one."""

    if stored and stored_path is None and elaborated_path is not None:
        reason = "a pre-elaborated design no longer holds them"
        return "unsupported", reason, budget.elapsed
    script_name, log_name, json_name = (
        (STORED_SCRIPT, STORED_LOG, STORED_JSON)
        if stored
        else (ANALYSIS_SCRIPT, ANALYSIS_LOG, ANALYSIS_JSON)
    )
    script = os.path.join(output_dir, script_name)
    json_path = os.path.join(output_dir, json_name)
    try:
        _write_analysis_script(
            script,
            gold=gold,
            gate=gate,
            port_map=port_map,
            json_path=json_path,
            elaborated_path=stored_path if stored else elaborated_path,
            coalesce=not stored,
        )
    except OSError as exc:
        return "inconclusive", f"could not write the analysis script ({exc})", 0.0
    expired = budget.spent("writing the analysis script")
    if expired:
        return "inconclusive", expired, budget.elapsed
    analysis = run_yosys(script, max(round(budget.remaining, 3), 0.001), yosys_binary)
    budget.record_run(analysis, os.path.join(output_dir, log_name))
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
    expired = budget.spent("writing the analysis log")
    if expired:
        return "inconclusive", expired, budget.elapsed
    document, problem = _load_analysis(json_path)
    reset = None
    if stored and not problem:
        unmapped, problem = _load_analysis(unmapped_path(json_path))
        reset = reset_problem(unmapped)
    expired = budget.spent("loading the analysis design JSON")
    problem = problem or expired
    if problem:
        return "inconclusive", problem, budget.elapsed
    if reset:
        return "unsupported", reset, budget.elapsed
    return "planned", document, budget.elapsed


def _map(
    document: dict[str, Any],
    *,
    output_dir: str,
    yosys_binary: str,
    run_yosys: Callable[..., Any],
    budget: Budget,
    read_stored: Callable[[], _Outcome],
) -> _Outcome:
    """Map the registers, proving duplicates where one stable name covers
    several flip-flops on a side (issue #11227): ``("planned", plan,
    elapsed)`` or ``(status, reason, elapsed)``. A map with nothing left to
    prove -- every one-to-one design -- runs no solver. Otherwise each round
    proves what it can with the duplicates joined so far and the map is
    tried again once anything joined: a duplicated pipeline stage is provable
    only once the stage before it is one state bit. A failed register map and
    its candidate scan are charged against ``budget`` as they end;
    :func:`_prove` charges an established one. Before the first join,
    ``document`` is replaced by ``read_stored``'s: ``opt -noff`` merges
    registers which may start apart, so a map that needs a join is made,
    proven and checked on the registers as the designs store them."""

    sharing = Sharing()
    attempts: Counter[str] = Counter()
    stored = False
    while True:
        mapped = plan(document, sharing)
        if not isinstance(mapped, str):
            problem = startup_problem(mapped)
            if problem is None:
                return "planned", mapped._replace(as_stored=stored), budget.elapsed
            mapped, readings = problem, []
        else:
            readings = duplicate_groups(document, sharing)
        expired = budget.spent("mapping the registers")
        if expired:
            return "inconclusive", expired, budget.elapsed
        if not readings:
            return "unsupported", mapped, budget.elapsed
        if not stored:
            status, found, _ = read_stored()
            if status == "unsupported":
                found = f"{mapped}; the stored registers were not read: {found}"
            if status != "planned":
                return status, found, budget.elapsed
            document, stored = found, True
            continue
        status, note, _ = prove_duplicates(
            document,
            readings,
            sharing,
            output_dir=output_dir,
            yosys_binary=yosys_binary,
            run_yosys=run_yosys,
            budget=budget,
            attempts=attempts,
        )
        if status == "merged":
            continue
        return (
            status,
            note if status == "inconclusive" else f"{mapped}; {note}",
            budget.elapsed,
        )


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

    gold, gate, pairs, normalised, as_stored = mapped
    expired = budget.spent("mapping the registers")
    if expired:
        return _fallback("inconclusive", expired, budget.elapsed, paths)
    miter, comparisons = build_miter(gold, gate, pairs)
    if as_stored:
        require_defined(miter, comparisons)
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
            merge_cells=as_stored,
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
    budget.record_run(proof, log_path)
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
    status, violations, reason = classify(proof.stdout, comparisons)
    compared = {
        "output_bits": sum(c.label.startswith("out.") for c in comparisons),
        "register_input_bits": sum(c.label.startswith("reg.") for c in comparisons),
    }
    details = _details(pairs, compared)
    if status == "equivalent":
        joined = sum(
            len(left.members) > 1 or len(right.members) > 1 for left, right, _ in pairs
        )
        names = "stable RTL names" + (" with '/' read as '.'" if normalised else "")
        how = (
            f"mapped one-to-one by {names}"
            if not joined
            else f"mapped by {names}, {joined} of them joining flip-flops "
            f"proven duplicates ({details['registers']['gold']} gold and "
            f"{details['registers']['gate']} gate flip-flops)"
        )
        message = (
            f"register-transition correspondence proof succeeded: {len(pairs)} "
            f"register pair(s) {how}; all {compared['output_bits']} primary output "
            f"bit(s) and {compared['register_input_bits']} flip-flop input bit(s) "
            "proven equal for every state and input"
        )
        return _outcome(
            "proven",
            elapsed,
            _block("proven", details, None, []),
            _diagnostic("info", "equiv_transition_proven", message),
            paths,
        )
    reason = undefined_reason(violations) or reason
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
    stored_path: str | None = None,
) -> TransitionOutcome:
    """Run the register-transition correspondence proof for one pair; never
    raises, since every failure is an outcome the caller falls back from.
    ``timeout_s`` is the stage's own budget (#10996): each Yosys run is
    bounded by what is left of it, and the post-processing between the runs
    -- the design JSON load, the register map, the duplicate-proof and
    comparison circuit builds and writes -- is charged against it too, so a
    large design ends ``inconclusive`` with a report instead of running past
    the budget. The budget is checked between phases, so one uninterruptible
    phase can overshoot it. Once a map is established, its block records
    whether it came from separator normalisation (issue #11218)."""

    paths: dict[str, str | None] = {
        "miter_path": None,
        "script_path": None,
        "log_path": None,
    }
    budget = Budget(timeout_s)
    analyze = partial(
        _analyze,
        gold=gold,
        gate=gate,
        port_map=port_map,
        output_dir=output_dir,
        timeout_s=timeout_s,
        yosys_binary=yosys_binary,
        run_yosys=run_yosys,
        budget=budget,
        elaborated_path=elaborated_path,
        stored_path=stored_path,
    )
    status, document, elapsed = analyze()
    if status != "planned":
        return _fallback(status, document, elapsed, paths)
    status, mapped, elapsed = _map(
        document,
        output_dir=output_dir,
        yosys_binary=yosys_binary,
        run_yosys=run_yosys,
        budget=budget,
        read_stored=partial(analyze, stored=True),
    )
    if status != "planned":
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
