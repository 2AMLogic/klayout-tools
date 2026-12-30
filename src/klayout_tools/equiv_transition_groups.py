"""The ``sat`` queries of the ``"yosys-sequential"`` engine's
register-transition proof, in groups when one query is not enough (issue
#12078).

The comparison circuit is first asked about as a whole. That query gets the
whole budget when nothing could be told apart by splitting it -- one group, or
every comparison a net against itself -- and half of it otherwise. If it runs
out of time, the comparisons are asked again in groups, each on the part of
the circuit that drives its own assertions: the ones that need no search
first, together, then the others ordered by the depth of their logic. A group
is a set of whole :class:`Bit` records (one output bit, or every input of one
register pair). Each query gets its share of what is left, and a group that
runs out of time is halved and queued again, so one hard cone cannot hide the
bits that do not depend on it.

A bit is proven only by a successful query that asserted all of its
comparisons. A killed, failed or never started query proves nothing. A found
model ends the search: it is reported as before. Removing the cells outside a
cone only frees nets, so a proof on the part is a proof on the whole.

Each group's circuit, script and raw log stay beside the whole query's as
``equiv_seq_transition_group_<n>.*``, ``<n>`` counting from 1.
"""

from __future__ import annotations

import json
import os
import re
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from ._yosys_error_messages import yosys_error_message
from .equiv_transition_budget import Budget
from .equiv_transition_miter import MODULE, Comparison, _name_unused
from .equiv_transition_outcome import classify
from .equiv_transition_startup import _DEFINED
from .equiv_yosys import _SAT_TIMEOUT_RE

#: Artifact stem of one group's query, all under the request's ``.klt/equiv/``.
GROUP_STEM = "equiv_seq_transition_group"

#: The most output bits and register pairs one query of the ordered
#: comparisons starts with.
GROUP_BITS = 256

#: The least time a group's query is given while that much is left: the
#: granularity of the solver's own ``-timeout``.
MIN_SLICE_S = 1.0

#: How many unproven labels a reason names; ``unproven`` lists them all.
_NAMED = 8

#: ``(path, miter_path, sat_timeout_s)`` writes the proof script.
ScriptWriter = Callable[[str, str, int], None]


@dataclass(frozen=True)
class Bit:
    """What is proven or not as one: an output bit, or one register pair with
    every comparison of its flip-flop inputs."""

    name: str
    comparisons: tuple[Comparison, ...]


@dataclass
class Verdict:
    """``status`` is ``equivalent``, ``not_proven`` or ``inconclusive``.
    ``proven`` holds the labels a successful query asserted. ``log_path`` is
    the whole query's log, ``None`` when it never ran."""

    status: str
    proven: frozenset[str] = frozenset()
    violations: list[str] | None = None
    reason: str | None = None
    log_path: str | None = None


def bits_of(comparisons: list[Comparison]) -> list[Bit]:
    """``comparisons`` by the bit they establish, in circuit order: the
    ``reg.`` and ``defined.`` comparisons of a register pair share its name."""

    grouped: dict[str, list[Comparison]] = {}
    for comparison in comparisons:
        kind, _, rest = comparison.label.partition(".")
        if kind == "out":
            name = comparison.label
        else:
            name = "reg." + rest.rpartition(".")[0]
        grouped.setdefault(name, []).append(comparison)
    return [Bit(name, tuple(found)) for name, found in grouped.items()]


class Cones:
    """The part of a comparison circuit that drives a set of assertions."""

    def __init__(self, module: dict[str, Any]) -> None:
        self._module = module
        self._inputs: dict[str, list[int]] = {}
        self._drivers: dict[int, list[str]] = {}
        for name, cell in module["cells"].items():
            directions = cell.get("port_directions", {})
            for port, bits in cell["connections"].items():
                nets = [bit for bit in bits if isinstance(bit, int)]
                # A port of unknown direction counts both ways: a larger cone
                # is still the same proof.
                if directions.get(port) != "output":
                    self._inputs.setdefault(name, []).extend(nets)
                if directions.get(port) != "input":
                    for net in nets:
                        self._drivers.setdefault(net, []).append(name)

    def _fan_in(self, cell: str) -> Iterable[str]:
        for net in self._inputs.get(cell, ()):
            yield from self._drivers.get(net, ())

    def needs_search(self, bit: Bit) -> bool:
        """Whether some compared pair is two different nets with logic behind
        one of them. A net against itself cannot differ, two nets no cell
        drives leave the solver nothing to search, and a ``defined.``
        assertion follows from the inputs being defined unless an ``x``
        constant reaches it."""

        return any(
            c.left != c.right and (c.left in self._drivers or c.right in self._drivers)
            for c in bit.comparisons
            if not c.label.startswith(_DEFINED)
        )

    def depths(self, roots: Iterable[int]) -> dict[int, int]:
        """The number of cells on the longest path into each of ``roots``."""

        level: dict[str, int] = {}
        found: dict[int, int] = {}
        for root in roots:
            stack = [(cell, False) for cell in self._drivers.get(root, ())]
            while stack:
                cell, ready = stack.pop()
                if ready:
                    below = (level.get(c, 0) for c in self._fan_in(cell))
                    level[cell] = 1 + max(below, default=0)
                elif cell not in level:
                    level[cell] = 0
                    stack.append((cell, True))
                    stack += [(c, False) for c in self._fan_in(cell) if c not in level]
            found[root] = max(
                (level[c] for c in self._drivers.get(root, ())), default=0
            )
        return found

    def circuit(self, comparisons: list[Comparison]) -> dict[str, Any]:
        """``comparisons``' assertions and everything that drives them, with
        every input of the whole circuit."""

        cells = self._module["cells"]
        stack = [f"klt_assert.{c.label}" for c in comparisons]
        kept = set(stack)
        while stack:
            for name in self._fan_in(stack.pop()):
                if name not in kept:
                    kept.add(name)
                    stack.append(name)
        chosen = {name: cell for name, cell in cells.items() if name in kept}
        netnames = {c.wire: self._module["netnames"][c.wire] for c in comparisons}
        _name_unused(chosen, netnames)
        ports = self._module["ports"]
        part = {"ports": ports, "cells": chosen, "netnames": netnames}
        return {MODULE: part}


def _nets(bit: Bit) -> list[int]:
    return [
        net
        for c in bit.comparisons
        for net in (c.left, c.right)
        if isinstance(net, int)
    ]


def _index(bit: Bit) -> int:
    """The bit's position in its word, ``0`` for a name that states none."""

    found = re.search(r"\[(\d+)\]$", bit.name)
    return int(found.group(1)) if found else 0


def solver_limit(seconds: float) -> int:
    """``sat -timeout`` takes whole seconds, at least one."""

    return max(1, round(seconds))


def progress(comparisons: list[Comparison], proven: frozenset[str]) -> dict[str, Any]:
    """The ``transition_check`` fields ``proven`` (how many register pairs,
    output bits and flip-flop input bits a successful query covered) and
    ``unproven`` (the labels none did, in circuit order)."""

    pairs = [
        bit
        for bit in bits_of(comparisons)
        if bit.name.startswith("reg.")
        and all(c.label in proven for c in bit.comparisons)
    ]
    return {
        "proven": {
            "registers": len(pairs),
            "output_bits": sum(label.startswith("out.") for label in proven),
            "register_input_bits": sum(label.startswith("reg.") for label in proven),
        },
        "unproven": [c.label for c in comparisons if c.label not in proven],
    }


def proof_summary(details: dict[str, Any], kind: str) -> str:
    """How far an unfinished proof got, from an established map's fields;
    ``kind`` names whose input bits they are."""

    done, total = details["proven"], details["compared"]
    unproven = details["unproven"]
    names = ", ".join(unproven[:_NAMED])
    if len(unproven) > _NAMED:
        names += f" and {len(unproven) - _NAMED} more"
    return (
        f"proven {done['registers']} of {details['registers']['mapped']} register "
        f"pair(s), {done['output_bits']} of {total['output_bits']} primary output "
        f"bit(s) and {done['register_input_bits']} of "
        f"{total['register_input_bits']} {kind} input bit(s); not proven: {names}"
    )


class _Prover:
    """The queries of one proof."""

    def __init__(
        self,
        module: dict[str, Any],
        comparisons: list[Comparison],
        *,
        output_dir: str,
        yosys_binary: str,
        run_yosys: Callable[..., Any],
        budget: Budget,
        write_script: ScriptWriter,
    ) -> None:
        self.cones = Cones(module)
        self.comparisons = comparisons
        self.bits = bits_of(comparisons)
        self.output_dir = output_dir
        self.yosys_binary = yosys_binary
        self.run_yosys = run_yosys
        self.budget = budget
        self.write_script = write_script
        self.queries = 0

    def ask(
        self,
        script_path: str,
        log_path: str,
        asked: list[Comparison],
        seconds: float,
    ) -> Verdict:
        """Run one written query within ``seconds``. ``timed_out`` marks the
        one outcome worth asking again in smaller parts."""

        run = self.run_yosys(script_path, seconds, self.yosys_binary)
        self.budget.record_run(run, log_path)
        if run.timed_out:
            reason = f"the proof did not complete within {seconds}s (process killed)"
            return Verdict("timed_out", reason=reason)
        if run.returncode != 0:
            reason = yosys_error_message(run.stdout, run.stderr, run.returncode)
            return Verdict("inconclusive", reason=reason)
        status, violations, why = classify(run.stdout, asked)
        if status == "equivalent":
            return Verdict(status, frozenset(c.label for c in asked))
        if status == "inconclusive" and _SAT_TIMEOUT_RE.search(run.stdout):
            status = "timed_out"
        return Verdict(status, violations=violations, reason=why)

    def splittable(self) -> bool:
        """Whether asking in parts could prove one bit without another."""

        return len(self.bits) > 1 and any(map(self.cones.needs_search, self.bits))

    def _first_groups(self) -> deque[list[Bit]]:
        """The bits that need no search, together, then the others, at least
        halved: the whole circuit has just run out of time. Those are ordered
        by the depth of their logic and then by bit position, since a word
        operator is one cell for every bit while its carries grow with the
        position."""

        easy = [bit for bit in self.bits if not self.cones.needs_search(bit)]
        hard = [bit for bit in self.bits if self.cones.needs_search(bit)]
        depths = self.cones.depths(net for bit in hard for net in _nets(bit))
        hard.sort(
            key=lambda bit: (
                max((depths[net] for net in _nets(bit)), default=0),
                _index(bit),
            )
        )
        size = max(1, min((len(hard) + 1) // 2, GROUP_BITS))
        groups = [hard[at : at + size] for at in range(0, len(hard), size)]
        return deque(([easy] if easy else []) + groups)

    def _slice(self, group: list[Bit], queued: int) -> float:
        """An equal share of what is left with the ``queued`` groups; a group
        that can still be halved leaves at least half for its halves."""

        shares = queued + 1
        if len(group) > 1:
            shares = max(shares, 2)
        left = self.budget.remaining
        return max(left / shares, min(MIN_SLICE_S, left))

    def _group(self, group: list[Bit], queued: int) -> Verdict:
        """Write and run one group's own circuit."""

        asked = [c for bit in group for c in bit.comparisons]
        self.queries += 1
        stem = os.path.join(self.output_dir, f"{GROUP_STEM}_{self.queries}")
        miter_path, script_path = stem + ".json", stem + ".ys"
        try:
            with open(miter_path, "w", encoding="utf-8") as handle:
                design = self.cones.circuit(asked)
                json.dump(
                    {"creator": "klt equiv transition", "modules": design}, handle
                )
            limit = solver_limit(self._slice(group, queued))
            self.write_script(script_path, miter_path, limit)
        except OSError as exc:
            reason = f"could not write the proof artifacts ({exc})"
            return Verdict("unwritable", reason=reason)
        expired = self.budget.spent("writing a group's proof artifacts")
        if expired:
            return Verdict("timed_out", reason=expired)
        seconds = max(round(self._slice(group, queued), 3), 0.001)
        return self.ask(script_path, stem + ".log", asked, seconds)

    def in_groups(self) -> Verdict:
        """Ask every group, halving the ones that run out of time, until all
        bits are settled, a model is found or the budget is spent."""

        queue = self._first_groups()
        proven: set[str] = set()
        failures: list[str] = []
        while queue and self.budget.spent("proving the groups") is None:
            group = queue.popleft()
            verdict = self._group(group, len(queue))
            proven |= verdict.proven
            if verdict.status == "not_proven":
                verdict.proven = frozenset(proven)
                return verdict
            if verdict.status in ("inconclusive", "unwritable"):
                failures.append(verdict.reason or "")
            if verdict.status == "unwritable":
                break
            if verdict.status == "timed_out" and len(group) > 1:
                middle = len(group) // 2
                queue += [group[:middle], group[middle:]]
        if proven >= {c.label for c in self.comparisons}:
            return Verdict("equivalent", frozenset(proven))
        reason = (
            f"the proof did not complete within the check's {self.budget.timeout_s}s "
            "budget, asked as a whole and then in groups"
        )
        if failures:
            reason += f" ({failures[0]})"
        return Verdict("inconclusive", frozenset(proven), reason=reason)


def prove(
    miter: dict[str, Any],
    comparisons: list[Comparison],
    *,
    miter_path: str,
    script_path: str,
    log_path: str,
    output_dir: str,
    yosys_binary: str,
    run_yosys: Callable[..., Any],
    budget: Budget,
    write_script: ScriptWriter,
) -> Verdict:
    """Write the comparison circuit ``miter`` and its script and prove it
    within ``budget``: the whole circuit in one query first, then
    :meth:`_Prover.in_groups` if that ran out of time and splitting can help.
    Never raises ``OSError``: every failure is a verdict."""

    prover = _Prover(
        miter[MODULE],
        comparisons,
        output_dir=output_dir,
        yosys_binary=yosys_binary,
        run_yosys=run_yosys,
        budget=budget,
        write_script=write_script,
    )
    # The whole query gets half when the other half could tell bits apart.
    shares = 2 if prover.splittable() else 1
    try:
        with open(miter_path, "w", encoding="utf-8") as handle:
            json.dump({"creator": "klt equiv transition", "modules": miter}, handle)
        limit = solver_limit(budget.remaining / shares)
        write_script(script_path, miter_path, limit)
    except OSError as exc:
        reason = f"could not write the proof artifacts ({exc})"
        return Verdict("inconclusive", reason=reason)
    expired = budget.spent("writing the proof artifacts")
    if expired:
        return Verdict("inconclusive", reason=expired)
    seconds = max(round(budget.remaining / shares, 3), 0.001)
    verdict = prover.ask(script_path, log_path, comparisons, seconds)
    if verdict.status == "timed_out":
        if shares > 1 and budget.remaining > 0:
            verdict = prover.in_groups()
        else:
            verdict.status = "inconclusive"
    verdict.log_path = log_path
    return verdict
