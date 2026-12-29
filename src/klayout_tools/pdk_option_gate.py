"""The ``if``/``unless`` blocks of a rule deck gated on an option constant (#10341).

gf180mcu gates some of its extractions by ``unless METAL_LEVEL == '3LM' || ...``
rather than switching them by a ``case``. A top-level block whose condition is
one shape of literal comparisons of a bound option constant is read, with its
``else``; any other condition naming one, and an ``elsif``, leaves every option
it depends on unknown rather than guessed at.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from .pdk_option_closure import open_blocks
from .pdk_option_family import Family, Gate
from .pdk_option_ruby import COMPUTED_RE

# `unless METAL_LEVEL == '4LM' || METAL_LEVEL == '3LM'` -- a block gated on an
# option constant; its `else`/`elsif` lines bound its branches.
_GATE_RE = re.compile(r"^\s*(?P<keyword>if|unless)\s+(?P<condition>.+?)\s*$")
_ELSIF_ELSE_RE = re.compile(r"^\s*(?P<keyword>elsif|else)\b")
_THEN_RE = re.compile(r"\s+then$")
_GATE_ATOM_RE = re.compile(
    r"""(?P<join>&&|\|\|)?\s*(?P<name>[A-Z][A-Z0-9_]*)\s*(?P<compare>==|!=)\s*"""
    r"""(?P<quote>['"])(?P<value>(?:(?!\#\{)[^'"])*)(?P=quote)\s*"""
)
_CONSTANT_WORD_RE = re.compile(r"\b[A-Z][A-Z0-9_]*\b")


@dataclass
class Chain:
    """One top-level ``if``/``unless`` block on a bound option constant being
    read, with the branch of it being read."""

    #: ``(constant, family)`` for each option the condition depends on: one for
    #: a read condition, every one it names for an unread one. They share the
    #: branch, since what it declares may depend on each.
    options: list[tuple[str, Family]]
    gate: Gate

    def record(self, model: str, deck_file: str, plain: bool) -> None:
        for _, family in self.options:
            family.files.add(deck_file)
        self.gate.models.setdefault(model, Counter())[deck_file] += 1
        if plain:
            self.gate.plain.add(model.lower())

    def branch(self, keyword: str) -> None:
        """Start the block's ``else``/``elsif`` branch: the ``else`` of a
        condition that was read runs under exactly the values it excludes."""
        if keyword == "else" and self.gate.listed is not None:
            self.gate = Gate(self.gate.listed, not self.gate.when_listed)
        else:
            # An `elsif` condition is not read, nor is the `else` of a branch
            # whose own was not.
            self.gate = Gate(None)
        self.open()

    def open(self) -> None:
        """Give the branch to every option of the block."""
        for subject, family in self.options:
            family.subjects.add(subject)
            family.ambiguous = family.ambiguous or self.gate.listed is None
            family.gates.append(self.gate)


def option_gates(
    text: str,
    masked: str,
    lines: list[str],
    starts: list[int],
    families: dict[str, Family],
    constants: dict[str, str],
) -> dict[int, Chain]:
    """The top-level ``if``/``unless`` blocks of a deck that gate a bound
    option constant, by the offset of their opener."""
    gates: dict[int, Chain] = {}
    for number, opening in _gate_headers(lines, starts).items():
        if open_blocks(masked[: starts[number]]):
            # Inside a `case` arm or another block the gate is that branch's
            # own code: what it declares may or may not run there.
            continue
        read = _gate(
            text[opening.start : opening.end],
            masked[opening.start : opening.end],
            constants,
        )
        if read is None:
            continue
        names, listed, when_listed = read
        # Once per option, however often the condition names it.
        named = {constants[name]: name for name in names}
        chain = Chain(
            [(name, families.setdefault(key, Family())) for key, name in named.items()],
            Gate(listed, when_listed != (opening.keyword == "unless")),
        )
        chain.open()
        gates[starts[number]] = chain
    return gates


def rebranches(before: str, line: str, gates: dict[int, Chain]) -> bool:
    """Whether ``line`` is the ``else``/``elsif`` of an option gate -- found by
    the block still open before it, ``before`` being the deck up to the line --
    in which case the gate starts its next branch."""
    keyword = _ELSIF_ELSE_RE.match(line)
    if keyword is None:
        return False
    stack = open_blocks(before)
    chain = gates.get(stack[-1][0]) if stack else None
    if chain is None:
        return False
    chain.branch(keyword["keyword"])
    return True


@dataclass
class _Header:
    """An ``if``/``unless`` line of a deck, with the span of its condition."""

    keyword: str
    start: int
    end: int


def _gate_headers(lines: list[str], starts: list[int]) -> dict[int, _Header]:
    """``{line: header}`` over the ``if``/``unless`` lines of a deck: a
    condition ending in ``||`` or ``&&`` carries on into the next line."""
    headers: dict[int, _Header] = {}
    number = 0
    while number < len(lines):
        header = _GATE_RE.match(lines[number])
        if header is None:
            number += 1
            continue
        first = number
        start = starts[number] + header.start("condition")
        while lines[number].rstrip().endswith(("||", "&&")) and number + 1 < len(lines):
            number += 1
        headers[first] = _Header(header["keyword"], start, starts[number + 1] - 1)
        number += 1
    return headers


def _gate(
    condition: str, masked: str, constants: dict[str, str]
) -> tuple[list[str], frozenset[str] | None, bool] | None:
    """``(constants, literals, whether the block runs when the constant is one
    of them)`` for an ``if``/``unless`` condition on a bound option constant:
    the one a read condition compares, or every one an unread condition names
    (``literals`` is then ``None``). ``None`` for a condition on anything
    else, which gates no option. ``masked`` is ``condition`` with its literals
    blanked."""
    if (then := _THEN_RE.search(condition)) is not None:
        condition, masked = condition[: then.start()], masked[: then.start()]
    test = _gate_test(condition, masked)
    if test is not None:
        constant, listed, when_listed = test
        return ([constant], listed, when_listed) if constant in constants else None
    named = [name for name in _CONSTANT_WORD_RE.findall(masked) if name in constants]
    return (named, None, False) if named else None


def _gate_test(condition: str, masked: str) -> tuple[str, frozenset[str], bool] | None:
    """``(constant, literals, whether the block runs when the constant is one
    of them)`` for a condition of the shape ``C == 'a' || C == 'b'`` or
    ``C != 'a' && C != 'b'``; ``None`` for any other, so nothing is presumed
    about when it runs."""
    atoms: list[re.Match[str]] = []
    at = 0
    while (atom := _GATE_ATOM_RE.match(masked, at)) is not None:
        if bool(atoms) != (atom["join"] is not None):
            return None
        atoms.append(atom)
        at = atom.end()
    if not atoms or at != len(masked) or len({a["name"] for a in atoms}) > 1:
        return None
    joins = {a["join"] for a in atoms[1:]}
    if len({a["compare"] for a in atoms}) > 1 or len(joins) > 1:
        return None
    # `==` names the values that run and `!=` the ones that do not; the other
    # pairings are always true or always false.
    join, compare = atoms[-1]["join"], atoms[0]["compare"]
    if join is not None and (join == "&&") != (compare == "!="):
        return None
    values = [condition[a.start("value") : a.end("value")] for a in atoms]
    computed = any(
        a["quote"] == '"' and COMPUTED_RE.search(value)
        for a, value in zip(atoms, values, strict=True)
    )
    if computed:
        return None
    return atoms[0]["name"], frozenset(values), compare == "=="
