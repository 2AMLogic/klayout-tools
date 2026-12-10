"""``klt pex``'s ``device_delta`` disclosure (issue #9409): the parameter
*value* comparison between the reference (schematic) and extracted netlists.

``model_mismatch`` compares device model names and instance counts, and
``instance_params_not_carried`` compares parameter *names*. Neither reads a
value, so two cards of one model whose parameters disagree under the compact
model -- drawn geometry and a schematic card that follow different
conventions, each well-formed on its own -- read as a match with
``model_mismatch: null`` and surface only as an unexplained ``delta[]`` row.
This module compares, per leaf model both netlists instantiate, the multiset
of each shared parameter's values on each side, and optionally compares a
model's cards *through* a caller-declared equivalence expression instead of
parameter by parameter. Reported, never enforced:
:func:`klayout_tools.pex.run_pex` states why once.

Scope and spelling are ``instance_params_not_carried``'s exactly -- the
same ``_DeviceHierarchy`` walk in :mod:`klayout_tools.pex_netlist_text`,
with a value-bearing leaf: leaf models present in both netlists, matched
case-insensitively and keyed by the reference's spelling, the reference's
``.include``\\ s read through, the extracted side expanded from its top.

**No card expression is ever evaluated.** A value that is not a plain SPICE
number once its outer ``{}``/``()``/quotes come off (a ``.param`` reference,
``int(...)``, a product) marks its entry ``"unevaluated"`` rather than
guessed. The one expression this module evaluates is the caller's own
``--device-equivalence`` one, with the restricted arithmetic evaluator below
-- numbers, parameter names, ``+ - * / **`` and parentheses, and nothing
else: no ``eval``, no attribute access, no calls.
"""

from __future__ import annotations

import math
import operator
import re
from collections.abc import Callable, Mapping, Sequence
from operator import add
from typing import Any

from ._spice_number import parse as _parse_spice_number
from ._text import read_text as _read_text
from .pex_errors import PexError
from .pex_netlist_text import (
    _Assignments,
    _DeviceHierarchy,
    _expand_reference_includes,
)

#: ``error.code`` of the usage error (exit 2) a malformed or non-arithmetic
#: ``--device-equivalence`` is.
DEVICE_EQUIVALENCE_CODE = "pex_device_equivalence_invalid"

#: ``status`` of a ``device_delta`` entry: the two sides' values agree,
#: disagree, or cannot be compared because a value is not a plain number.
STATUS_EQUAL = "equal"
STATUS_DIFFERS = "differs"
STATUS_UNEVALUATED = "unevaluated"

#: Two parsed numbers this close are one value: ``0.15u`` and ``150n`` parse
#: to doubles one ulp apart, and no geometry-vs-card convention difference is
#: anywhere near this small.
_REL_TOL = 1e-9
_ABS_TOL = 1e-18

#: One leaf card's call-site parameters: lowercased name, value as written.
_Card = dict[str, str]
#: ``{lowercased leaf model: (spelling, [card, ...])}`` -- what the
#: ``_DeviceHierarchy`` walk folds to with :func:`operator.add`.
_Cards = dict[str, tuple[str, list[_Card]]]
#: An evaluated value per card: a finite number, or ``None`` where the
#: inputs could not produce one.
_Values = list[float | None]
#: A restricted-expression node: ``("num", x)``, ``("var", name)`` or
#: ``("bin", op, left, right)``.
_Node = tuple[Any, ...]

_ARITHMETIC_HELP = (
    "(allowed: numbers with SPICE suffixes, parameter names, "
    "+ - * / ** and parentheses)"
)


class DeviceEquivalenceError(Exception):
    """A ``--device-equivalence`` spec that is malformed or not arithmetic:
    a usage error, never a traceback and never a partial run."""


# --------------------------------------------------------------------------- #
# The restricted arithmetic evaluator
# --------------------------------------------------------------------------- #

#: One token: a SPICE number literal, a parameter name, or an operator. A
#: literal takes only *known* suffixes, so ``2w`` is two adjacent atoms --
#: an error -- never ``2`` times ``w`` by accident.
_TOKEN_RE = re.compile(
    r"\s*(?:(?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?(?:meg|mil|[tgkmunpfa])?)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<op>\*\*|[+\-*/()]))",
    re.IGNORECASE,
)

#: The whole operator set. Every operand is a float, so ``pow`` overflows
#: with ``OverflowError`` instead of running long, and returns ``complex``
#: for a negative base and fractional exponent -- which :func:`_evaluate`
#: rejects.
_OPERATORS: dict[str, Any] = {
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
    "/": operator.truediv,
    "**": operator.pow,
}


def _malformed(text: str, problem: str) -> DeviceEquivalenceError:
    return DeviceEquivalenceError(
        f"--device-equivalence expression {text!r} is not plain arithmetic: "
        f"{problem} {_ARITHMETIC_HELP}"
    )


def _tokens(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN_RE.match(text, pos)
        if match is None:
            raise _malformed(text, f"unexpected character {text[pos]!r}")
        kind = match.lastgroup
        if kind is not None:
            tokens.append((kind, match.group(kind)))
        pos = match.end()
    return tokens


class _Parser:
    """Recursive descent over :func:`_tokens`, one method per precedence
    level: ``expr := term (('+'|'-') term)*``, ``term := factor (('*'|'/')
    factor)*``, ``factor := ('+'|'-') factor | atom ['**' factor]``,
    ``atom := number | name | '(' expr ')'`` -- so ``-w**2`` is ``-(w**2)``
    and ``2**3**2`` is ``2**9``, as in SPICE and Python alike."""

    def __init__(self, tokens: list[tuple[str, str]], text: str) -> None:
        self._tokens = tokens
        self._text = text
        self._index = 0

    def parse(self) -> _Node:
        node = self._expr()
        if self._index != len(self._tokens):
            raise _malformed(self._text, f"unexpected {self._tokens[self._index][1]!r}")
        return node

    def _peek(self) -> tuple[str | None, str | None]:
        if self._index < len(self._tokens):
            return self._tokens[self._index]
        return (None, None)

    def _expect(self, closing: str) -> None:
        kind, value = self._peek()
        if kind != "op" or value != closing:
            raise _malformed(self._text, f"expected {closing!r}")
        self._index += 1

    def _atom(self) -> _Node:
        kind, value = self._peek()
        if kind == "op" and value == "(":
            self._index += 1
            inner = self._expr()
            self._expect(")")
            return inner
        if kind == "name":
            self._index += 1
            return ("var", (value or "").lower())
        if kind != "number" or (number := _parse_spice_number(value or "")) is None:
            raise _malformed(self._text, "expected a number, a parameter name or '('")
        self._index += 1
        return ("num", number)

    def _factor(self) -> _Node:
        kind, value = self._peek()
        if kind == "op" and value in ("+", "-"):
            self._index += 1
            operand = self._factor()
            return operand if value == "+" else ("bin", "-", ("num", 0.0), operand)
        node = self._atom()
        if self._peek() == ("op", "**"):
            self._index += 1
            node = ("bin", "**", node, self._factor())
        return node

    def _chain(self, operators: tuple[str, ...], operand: Callable[[], _Node]) -> _Node:
        node = operand()
        while any(self._peek() == ("op", one) for one in operators):
            self._index += 1
            node = ("bin", self._tokens[self._index - 1][1], node, operand())
        return node

    def _term(self) -> _Node:
        return self._chain(("*", "/"), self._factor)

    def _expr(self) -> _Node:
        return self._chain(("+", "-"), self._term)


def _evaluate(node: _Node, values: Mapping[str, float | None]) -> float | None:
    """``node``'s value under ``values``: ``None`` when a parameter is
    missing or unevaluable, or when the arithmetic has no finite result
    (division by zero, overflow, a fractional power of a negative base)."""
    kind, *rest = node
    if kind == "num":
        return rest[0]
    if kind == "var":
        return values.get(rest[0])
    left, right = _evaluate(rest[1], values), _evaluate(rest[2], values)
    if left is None or right is None:
        return None
    try:
        result = _OPERATORS[rest[0]](left, right)
    except ArithmeticError:
        return None
    return result if isinstance(result, float) and math.isfinite(result) else None


def _number(raw: str) -> float | None:
    """A card value's number, once its outer ``{}``/``()``/quotes come off
    -- the rule ``device_multiplier_lint`` reads ``m=`` with -- or ``None``
    for anything else (an expression, a ``.param`` reference, a word)."""
    value = raw.strip()
    while len(value) >= 2 and (
        (value[0] == "{" and value[-1] == "}")
        or (value[0] == "(" and value[-1] == ")")
        or (value[0] == value[-1] and value[0] in "'\"")
    ):
        value = value[1:-1].strip()
    number = _parse_spice_number(value)
    return number if number is not None and math.isfinite(number) else None


class Equivalence:
    """One compiled ``--device-equivalence`` expression: the model-effective
    rule a model's cards are compared on instead of parameter by parameter."""

    def __init__(self, model: str, text: str, node: _Node) -> None:
        self.model = model
        self.text = text
        self._node = node

    def evaluate(self, card: Mapping[str, str]) -> float | None:
        """The expression's value for one card, or ``None`` when the card's
        parameters cannot produce one."""
        try:
            return _evaluate(
                self._node, {name: _number(value) for name, value in card.items()}
            )
        except RecursionError:
            return None


def compile_equivalence(model: str, expression: str) -> Equivalence:
    """:class:`Equivalence` for one model's ``expression``, or
    :class:`DeviceEquivalenceError` when it is empty, is not plain
    arithmetic, or nests too deeply to parse."""
    text = expression.strip()
    if not text:
        raise DeviceEquivalenceError(
            f"--device-equivalence model {model!r}: the expression is empty"
        )
    try:
        return Equivalence(model, text, _Parser(_tokens(text), text).parse())
    except RecursionError:
        raise _malformed(text, "nested too deeply") from None


def compile_device_equivalence(
    device_equivalence: Mapping[str, str] | None,
) -> dict[str, Equivalence]:
    """``{lowercased model: Equivalence}`` for ``run_pex``'s own keyword.

    Compiling here, before any I/O, is what makes a library caller's bad
    expression the same ``PexError`` a CLI caller's is a usage error."""
    compiled: dict[str, Equivalence] = {}
    for model, expression in (device_equivalence or {}).items():
        key = model.strip().lower()
        if not key:
            raise DeviceEquivalenceError("--device-equivalence: a model name is empty")
        if key in compiled:
            raise DeviceEquivalenceError(
                f"--device-equivalence names model {model!r} twice"
            )
        compiled[key] = compile_equivalence(model, expression)
    return compiled


def require_device_equivalence(
    device_equivalence: Mapping[str, str] | None,
) -> dict[str, Equivalence]:
    """:func:`compile_device_equivalence` as ``run_pex`` and
    ``run_pex_dry_run`` call it: a malformed or non-arithmetic expression is
    the command's own :class:`~klayout_tools.pex_errors.PexError`, refused
    before any file is read."""
    try:
        return compile_device_equivalence(device_equivalence)
    except DeviceEquivalenceError as exc:
        raise PexError(str(exc), code=DEVICE_EQUIVALENCE_CODE) from exc


def parse_device_equivalence(specs: Sequence[str] | None) -> dict[str, str]:
    """The CLI's repeatable ``--device-equivalence <model>:<expression>``
    strings as ``run_pex``'s ``{lowercased model: expression}`` keyword,
    every expression validated (compiled) so a malformed one is refused
    here, before the run."""
    parsed: dict[str, str] = {}
    for spec in specs or ():
        model, sep, expression = spec.strip().partition(":")
        model = model.strip()
        if not sep or not model or any(char.isspace() for char in model):
            raise DeviceEquivalenceError(
                f"--device-equivalence expects <model>:<expression>, got {spec!r}"
            )
        if model.lower() in parsed:
            raise DeviceEquivalenceError(
                f"--device-equivalence names model {model!r} twice"
            )
        parsed[model.lower()] = compile_equivalence(model, expression).text
    return parsed


# --------------------------------------------------------------------------- #
# The comparison
# --------------------------------------------------------------------------- #


def _leaf_values(netlist_text: str, top: str | None) -> _Cards:
    """The value-bearing :func:`klayout_tools.pex_netlist_text._leaf_params_of`:
    every leaf card's parameters, once per instantiation from ``top`` -- one
    single-card list per card, which ``operator.add`` concatenates."""

    def card_values(assignments: _Assignments) -> list[_Card]:
        return [{name.lower(): value for name, value in assignments}]

    return _DeviceHierarchy(netlist_text, top, card_values).collect(add)


def _combined_leaf_values(netlist_text: str, tops: Sequence[str]) -> _Cards:
    """Multi-top: the devices instantiated from each ``--top``, concatenated
    in ``--top`` order -- the combined netlist's, with no top privileged."""
    combined: _Cards = {}
    for top in tops:
        for key, (shown, cards) in _leaf_values(netlist_text, top).items():
            prior_shown, prior_cards = combined.get(key, (shown, []))
            combined[key] = (prior_shown, prior_cards + cards)
    return combined


def _status(reference: _Values, extracted: _Values) -> str:
    """Compare two sides' per-card values as multisets, sorted."""
    left = [value for value in reference if value is not None]
    right = [value for value in extracted if value is not None]
    if len(left) != len(reference) or len(right) != len(extracted):
        return STATUS_UNEVALUATED
    if len(left) != len(right):
        return STATUS_DIFFERS
    same = all(
        math.isclose(a, b, rel_tol=_REL_TOL, abs_tol=_ABS_TOL)
        for a, b in zip(sorted(left), sorted(right), strict=True)
    )
    return STATUS_EQUAL if same else STATUS_DIFFERS


def _entry(
    shown: str,
    parameter: str,
    status: str,
    reference: list[Any],
    extracted: list[Any],
) -> dict[str, Any]:
    return {
        "model": shown,
        "parameter": parameter,
        "reference": reference,
        "extracted": extracted,
        "status": status,
    }


def _listed(sides: list[list[tuple[str, float | None]]]) -> list[list[str]]:
    """Each side's values as written, numerics first in ascending order, so
    two identical multisets always list identically."""

    def as_written(side: list[tuple[str, float | None]]) -> list[str]:
        ordered = sorted(
            side, key=lambda pair: (pair[1] is None, pair[1] or 0.0, pair[0])
        )
        return [raw for raw, _ in ordered]

    return [as_written(side) for side in sides]


def _parameter_entries(
    shown: str, reference_cards: list[_Card], extracted_cards: list[_Card]
) -> list[dict[str, Any]]:
    """One entry per parameter both sides carry whose values do not agree,
    each value listed as written on its card."""
    reference_names = {name for card in reference_cards for name in card}
    extracted_names = {name for card in extracted_cards for name in card}
    entries: list[dict[str, Any]] = []
    for name in sorted(reference_names & extracted_names):
        sides = [
            [(card[name], _number(card[name])) for card in cards if name in card]
            for cards in (reference_cards, extracted_cards)
        ]
        status = _status(
            [number for _, number in sides[0]],
            [number for _, number in sides[1]],
        )
        if status != STATUS_EQUAL:
            entries.append(_entry(shown, name, status, *_listed(sides)))
    return entries


def _hooked_entry(
    shown: str,
    hook: Equivalence,
    reference_cards: list[_Card],
    extracted_cards: list[_Card],
) -> dict[str, Any]:
    """The one entry a hooked model gets: its cards' expression values,
    ``None`` where a card's parameters could not evaluate it."""

    def ordered(cards: list[_Card]) -> _Values:
        return sorted(
            (hook.evaluate(card) for card in cards),
            key=lambda value: (value is None, value or 0.0),
        )

    reference, extracted = ordered(reference_cards), ordered(extracted_cards)
    return _entry(shown, hook.text, _status(reference, extracted), reference, extracted)


def _device_delta(
    *,
    reference_netlist: str | None,
    extracted_netlist: str,
    extracted_top: str | None = None,
    extracted_tops: Sequence[str] | None = None,
    device_equivalence: Mapping[str, Equivalence] | None = None,
) -> list[dict[str, Any]] | None:
    """The ``device_delta`` field (issue #9409), or ``None`` when no
    reference netlist was supplied.

    For every leaf device model *both* netlists instantiate -- the same
    scope as ``instance_params_not_carried`` -- one entry per parameter
    both sides carry whose value multiset does not agree, and for a model
    with an equivalence expression exactly one entry, comparing the cards
    through it instead. ``[]`` when nothing differs. Nothing here is
    enforced: no ``status`` or exit code reads it.

    ``extracted_tops`` (a multi-top run) replaces ``extracted_top``: every
    named top's devices are the extracted side, so a second top's cards are
    never left out of a comparison that counts values.
    """
    if not reference_netlist:
        return None
    hooks = device_equivalence or {}
    reference = _leaf_values(
        _expand_reference_includes(
            _read_text(reference_netlist) or "", reference_netlist
        ),
        None,
    )
    extracted_text = _read_text(extracted_netlist) or ""
    extracted = (
        _combined_leaf_values(extracted_text, extracted_tops)
        if extracted_tops
        else _leaf_values(extracted_text, extracted_top)
    )
    entries: list[dict[str, Any]] = []
    for key, (shown, reference_cards) in reference.items():
        extracted_entry = extracted.get(key)
        if extracted_entry is None:
            continue
        extracted_cards = extracted_entry[1]
        if key in hooks:
            entries.append(
                _hooked_entry(shown, hooks[key], reference_cards, extracted_cards)
            )
        else:
            entries.extend(_parameter_entries(shown, reference_cards, extracted_cards))
    return sorted(
        entries, key=lambda entry: (entry["model"].lower(), entry["parameter"].lower())
    )
