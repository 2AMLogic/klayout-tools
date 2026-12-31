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
2. **Map.** (:mod:`klayout_tools.equiv_transition_map`.) Registers are
   paired as ``request.register_map`` states (issue #12115), and otherwise two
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
   taken to be 0 or 1. A register no name pairs -- one stored inverted keeps
   no name on its Q (issue #12065) -- is paired by simulation
   (:mod:`klayout_tools.equiv_transition_inversion`), also only as a hint.
   What is not established, and anything else the map cannot handle, is
   unsupported and the existing fallback (stage 2) runs unchanged.
   With ``fsm_encoding`` and ``register_map`` both given, gold's state
   registers are first re-encoded per the map (issue #12355,
   :mod:`klayout_tools.equiv_transition_fsm`).
3. **Prove.** Remove every flip-flop or latch (:mod:`.equiv_transition_latch`),
   make each pair's Q one shared input and assert case-equality of every output
   bit and input bit (D, C, R, E) of each. ``sat -set-def-inputs
   -prove-asserts`` then proves them equal for *every* state and input. With
   matching types, equal inputs preserve the correspondence at the next clock
   edge, so by induction the designs are equivalent from every corresponding
   initial state -- the claim
   stage 1's ``equiv_induct`` makes, established without relying on names.
   For a pair differing in reset value alone, gate's Q and D are complemented
   instead, so the same induction preserves ``gate == ~gold``.
   For an uninitialized group the shared bit can take the initial value of
   its sole reader-visible member. Every unread member can then differ from
   the shared bit without affecting outputs or any flip-flop's inputs.
   A circuit too hard to prove in one query is asked in groups
   (:mod:`klayout_tools.equiv_transition_groups`, issue #12078).

Soundness: the map is only a *hint*; the SAT proof is the evidence, and a
wrong or incomplete hint can only fail to prove. A joined group is not a
hint: it rests on its own duplicate proof, which quantifies over the
members' states independently. A found model (a state and input where some
compared bit differs) is **not** a mismatch verdict -- it is
reported as ``not_proven`` and the bounded stage-2 search decides as before.
Unsupported state (set/reset latches, memories, formal cells), a timeout or a
Yosys error all fall back the same way. The proof is two-valued like the rest of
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
from .equiv_reset_start import check_reset_port
from .equiv_transition_budget import Budget
from .equiv_transition_duplicate import prove_duplicates
from .equiv_transition_fsm import Recoder
from .equiv_transition_groups import progress, proof_summary, prove
from .equiv_transition_inversion import SimulatedPairing
from .equiv_transition_latch import input_kind, model_latches
from .equiv_transition_map import Plan, duplicate_groups, plan
from .equiv_transition_miter import Sharing, build_miter
from .equiv_transition_outcome import (
    TransitionOutcome,
    _details,
    _diagnostic,
    _fallback,
    _outcome,
    proven_block,
    proven_message,
)
from .equiv_transition_scripts import _write_analysis_script, _write_proof_script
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


def _model(
    document: dict[str, Any], recoder: Recoder | None, stdout: str, json_path: str
) -> str | None:
    """Rewrite the export's latches, then its re-encoded state registers;
    returns why the pair is unsupported, or ``None``."""

    refusal = model_latches(document)
    if refusal or recoder is None:
        return refusal
    return recoder.apply(document, stdout, json_path)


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
    recoder: Recoder | None = None,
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
            keep_counter=recoder is not None,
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
    if refusal := reset or _model(document, recoder, analysis.stdout, json_path):
        return "unsupported", refusal, budget.elapsed
    return "planned", document, budget.elapsed


def _map(
    document: dict[str, Any],
    *,
    output_dir: str,
    yosys_binary: str,
    run_yosys: Callable[..., Any],
    budget: Budget,
    read_stored: Callable[[], _Outcome],
    register_map: dict[str, str] | None = None,
    recoder: Recoder | None = None,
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
    proven and checked on the registers as the designs store them. A map with
    no duplicate to prove is last tried with registers paired by simulation."""

    sharing = Sharing()
    stated: dict[str, Any] = {"register_map": register_map} if register_map else {}
    attempts: Counter[str] = Counter()
    stored = False
    while True:
        mapped = plan(document, sharing, **stated)
        readings = (
            duplicate_groups(document, sharing, **stated)
            if isinstance(mapped, str)
            else []
        )
        if isinstance(mapped, str) and not readings:  # no duplicate proof left
            export = os.path.join(output_dir, STORED_JSON if stored else ANALYSIS_JSON)
            pairer = SimulatedPairing(
                (recoder and recoder.recoded_path) or export,
                output_dir=output_dir,
                yosys_binary=yosys_binary,
                run_yosys=run_yosys,
                budget=budget,
            )
            mapped = plan(document, sharing, pairer, **stated)
        problem = mapped if isinstance(mapped, str) else startup_problem(mapped)
        if problem is None and not isinstance(mapped, str):
            return "planned", mapped._replace(as_stored=stored), budget.elapsed
        mapped = str(problem)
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
    recoder: Recoder | None = None,
) -> TransitionOutcome:
    """Write the comparison circuit and script and have :func:`prove` ask
    ``sat``, in groups if the whole circuit is too much (issue #12078). A
    circuit with nothing to assert proves nothing, so an empty comparison list
    is ``unsupported`` before any proof artifact is written. Building and
    writing the circuit are charged against ``budget``, and the proof runs get
    only what is left: with none left they do not start. Never raises: every
    failure is an outcome to fall back from. The proven message names the
    separator normalisation when it mapped (issue #11218)."""

    gold, gate, pairs, normalised, as_stored, stated = mapped
    expired = budget.spent("mapping the registers")
    if expired:
        details = _details(pairs, None)
        return _fallback("inconclusive", expired, budget.elapsed, paths, details)
    miter, comparisons = build_miter(gold, gate, pairs)
    if as_stored:
        require_defined(miter, comparisons)
    if recoder is not None:
        recoder.restrict(miter, comparisons, pairs)
    expired = budget.spent("building the comparison circuit")
    if not comparisons:
        return _fallback(
            "unsupported",
            "the comparison circuit asserts nothing",
            budget.elapsed,
            paths,
        )
    compared = {
        "output_bits": sum(c.label.startswith("out.") for c in comparisons),
        "register_input_bits": sum(c.label.startswith("reg.") for c in comparisons),
    }
    details = _details(pairs, compared) | progress(comparisons, frozenset())
    if expired:
        return _fallback("inconclusive", expired, budget.elapsed, paths, details)
    miter_path = os.path.join(output_dir, MITER_JSON)
    script_path = os.path.join(output_dir, PROOF_SCRIPT)
    paths["miter_path"], paths["script_path"] = miter_path, script_path

    def write_script(path: str, circuit_path: str, sat_timeout_s: int) -> None:
        _write_proof_script(
            path,
            miter_path=circuit_path,
            sat_timeout_s=sat_timeout_s,
            merge_cells=as_stored,
        )

    verdict = prove(
        miter,
        comparisons,
        miter_path=miter_path,
        script_path=script_path,
        log_path=os.path.join(output_dir, PROOF_LOG),
        output_dir=output_dir,
        yosys_binary=yosys_binary,
        run_yosys=run_yosys,
        budget=budget,
        write_script=write_script,
    )
    paths["log_path"], elapsed = verdict.log_path, budget.elapsed
    status, violations, reason = verdict.status, verdict.violations, verdict.reason
    details |= progress(comparisons, verdict.proven)
    if status == "equivalent":
        message = proven_message(pairs, details, normalised=normalised, stated=stated)
        return _outcome(
            "proven",
            elapsed,
            proven_block(pairs, details),
            _diagnostic("info", "equiv_transition_proven", message),
            paths,
        )
    reason = undefined_reason(violations) or reason
    if status == "inconclusive" and verdict.log_path:
        reason = f"{reason}; {proof_summary(details, input_kind(pairs))}"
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
    reset: dict[str, Any] | None = None,
    register_map: dict[str, str] | None = None,
    recoder: Recoder | None = None,
) -> TransitionOutcome:
    """Try the register-transition proof within its own wall-clock budget.
    When this check runs first, validate the requested reset against the
    analyzed ports before a proof can skip stage 1's netlist validation."""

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
        recoder=recoder,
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
        register_map=register_map,
        recoder=recoder,
    )
    if status != "planned":
        return _fallback(status, mapped, elapsed, paths)
    if reset is not None:
        decls = {
            name: (port["direction"], len(port["bits"]))
            for name, port in mapped.gold["ports"].items()
        }
        check_reset_port(decls, reset)
    outcome = _prove(
        mapped,
        output_dir=output_dir,
        yosys_binary=yosys_binary,
        run_yosys=run_yosys,
        budget=budget,
        paths=paths,
        recoder=recoder,
    )
    outcome.block["hierarchy_separator_normalised"] = mapped.separator_normalised
    if recoder is not None:
        outcome = recoder.finish(outcome, mapped.pairs)
    return outcome
