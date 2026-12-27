"""The duplicate-register proofs of the ``"yosys-sequential"`` engine's
register-transition check (issue #11227).

Synthesis, and the engine's own ``opt -noff``, merge flip-flops whose inputs
are visibly identical and leave ``assign b = a`` behind: the RTL side keeps
two registers, the netlist side has one, and both names alias its Q. The
register map then sees N registers against 1 under one stable name. A plain
N-to-1 map is unsound -- two independent toggles ``a <= ~a; b <= ~b`` would
be proven against one flip-flop with ``b = a`` -- so before such a group
counts as one state bit, :func:`prove_duplicates` proves it: in a circuit
of that side alone, every flip-flop removed and every state bit a free
input of its own, each member's input ports are asserted equal to the
first member's. A group that proves joins the :class:`Sharing`; one that
does not stays ``ambiguous register map``.

Every candidate group of a side goes into one circuit, so one ``sat`` run
proves them all when it can. A found model names the members that differ:
those groups are given up for this round and the rest are asked again,
until a run proves its groups or none are left. The caller maps again once
anything merged, because a duplicated pipeline stage is provable only once
the stage before it is one state bit.

Every run and every post-processing phase is charged against the stage
budget (#10996) like the proof's own, and the circuit, its script and the
raw log stay beside the proof's artifacts for audit.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from ._yosys_error_messages import yosys_error_message
from .equiv_transition_budget import Budget
from .equiv_transition_miter import (
    DUPLICATE_MODULE,
    DuplicateGroup,
    Register,
    Sharing,
    build_duplicate_proof,
    classify,
)
from .equiv_yosys import _write_yosys_log

#: Artifact file names, all under the request's ``.klt/equiv/`` directory,
#: one set per side that had a group to prove.
DUPLICATE_STEM = "equiv_seq_transition_duplicate_{side}"

#: ``(status, note, elapsed)``: ``merged`` when a proof joined something
#: (``note`` empty), ``unsupported`` when nothing did (``note`` says which
#: registers are not proven duplicates), ``inconclusive`` for a timeout, a
#: spent budget or an error (``note`` is the reason).
_Result = tuple[str, str, float]


def _named(register: Register) -> str:
    """``register`` by its first stable name, or by its cell when it has
    no stable name."""

    key = min(register.keys, default=None)
    return register.cell if key is None else f"{key[0]}[{key[1]}]"


def _unproven(side: str, group: DuplicateGroup, failed: list[str]) -> str:
    """Why ``group`` is given up: its registers by stable name, and the
    input ports the solver's model found differing."""

    prefix = f"dup.{group.label}."
    ports = sorted(
        {label.rsplit(".", 1)[1] for label in failed if label.startswith(prefix)}
    )
    names = ", ".join(_named(member) for member in group.members)
    return f"{side} registers {names} are not proven duplicates" + (
        f" (differs at {', '.join(ports)})" if ports else ""
    )


def _write_circuit(
    design: dict[str, Any], design_path: str, script_path: str, timeout_s: int
) -> None:
    """Write one side's duplicate-proof circuit and the script that runs
    ``sat`` on it; raises ``OSError`` and nothing else."""

    with open(design_path, "w", encoding="utf-8") as handle:
        json.dump({"creator": "klt equiv transition", "modules": design}, handle)
    with open(script_path, "w", encoding="utf-8") as handle:
        handle.write(
            f"read_json {design_path}\n"
            "sat -set-def-inputs -prove-asserts -show-public "
            f"-timeout {timeout_s} {DUPLICATE_MODULE}\n"
        )


def _ask(
    document: dict[str, Any],
    side: str,
    groups: list[DuplicateGroup],
    sharing: Sharing,
    *,
    output_dir: str,
    yosys_binary: str,
    run_yosys: Callable[..., Any],
    budget: Budget,
) -> tuple[str, list[str] | None, str | None]:
    """Build, write and run ``side``'s duplicate-proof circuit for
    ``groups``: ``(status, failed, reason)``. ``equivalent`` proves them all,
    ``not_proven`` names the members that differ in ``failed``, and
    ``inconclusive`` is a spent budget, a timeout or an error, with its
    reason -- the check's own, never a verdict."""

    design, comparisons = build_duplicate_proof(
        document["modules"][side], side, sharing, groups
    )
    expired = budget.spent("building the duplicate-proof circuit")
    if expired:
        return "inconclusive", None, expired
    stem = os.path.join(output_dir, DUPLICATE_STEM.format(side=side))
    design_path, script_path, log_path = (
        stem + ".json",
        stem + ".ys",
        stem + ".log",
    )
    try:
        _write_circuit(
            design, design_path, script_path, max(1, round(budget.remaining))
        )
    except OSError as exc:
        return (
            "inconclusive",
            None,
            f"could not write the duplicate-proof artifacts ({exc})",
        )
    expired = budget.spent("writing the duplicate-proof artifacts")
    if expired:
        return "inconclusive", None, expired
    timeout = max(round(budget.remaining, 3), 0.001)
    run = run_yosys(script_path, timeout, yosys_binary)
    _write_yosys_log(log_path, run)
    budget.ran(run)
    if run.timed_out:
        return (
            "inconclusive",
            None,
            f"the duplicate proof did not complete within {timeout}s (process killed)",
        )
    if run.returncode != 0:
        return (
            "inconclusive",
            None,
            yosys_error_message(run.stdout, run.stderr, run.returncode),
        )
    return classify(run.stdout, comparisons)


def _refuted(pending: list[DuplicateGroup], failed: list[str]) -> list[DuplicateGroup]:
    """The groups a found model names a member of. A model naming none
    proves nothing either way about any of them, and asking again would
    find the same model: every group is given up then."""

    named = [
        group
        for group in pending
        if any(label.startswith(f"dup.{group.label}.") for label in failed)
    ]
    return named or pending


def prove_duplicates(
    document: dict[str, Any],
    candidates: dict[str, list[DuplicateGroup]],
    sharing: Sharing,
    *,
    output_dir: str,
    yosys_binary: str,
    run_yosys: Callable[..., Any],
    budget: Budget,
) -> _Result:
    """Prove the candidate ``candidates`` of each side duplicates and join
    each group that proves in ``sharing``; never raises, since every failure
    is an outcome the caller falls back from."""

    unproven: list[str] = []
    merged = False
    for side, groups in candidates.items():
        pending = list(groups)
        while pending:
            status, failed, reason = _ask(
                document,
                side,
                pending,
                sharing,
                output_dir=output_dir,
                yosys_binary=yosys_binary,
                run_yosys=run_yosys,
                budget=budget,
            )
            if status == "inconclusive":
                return status, reason or "", budget.elapsed
            if status == "equivalent":
                for group in pending:
                    sharing.merge(side, [member.q for member in group.members])
                merged = True
                break
            given_up = _refuted(pending, failed or [])
            unproven.extend(_unproven(side, group, failed or []) for group in given_up)
            pending = [group for group in pending if group not in given_up]
    if merged:
        return "merged", "", budget.elapsed
    return "unsupported", "; ".join(unproven), budget.elapsed
