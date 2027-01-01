"""Device-wrapper reading for ``klt sim``'s ``mismatch_sensitivity`` (issue #10179).

A probe perturbs one *primitive* MOS input of one instance -- ``delvto`` (V,
nominal ``0``) or ``mulu0`` (dimensionless, nominal ``1``). gf180mcu reaches
those inputs through a per-device wrapper subcircuit (``fets_mm``)::

    .subckt pfet_06v0 d g s b w=1e-5 l=5.5e-7 ... par=1 ...
    .param par_k=0.00517
    .param var_k='0.7071*par_k*1e-06/p_sqrtarea'
    .param mis_k='agauss(0,var_k,1)'
    m0 d g s b pfet_06v0 ... mulu0='1-mis_k*sw_stat_mismatch' ...
    .ends pfet_06v0

so the wrapper is where both halves of a first-order budget live: the line a
deterministic offset has to reach, and the one-device sigma the model assigns
that input at the instance's geometry. This module reads the wrapper **as the
selected model library defines it** -- klt keeps no device-name or coefficient
table, so a PDK pin bump needs no change here -- and

- builds the copy a probed instance is re-pointed at (:func:`generated_lines`):
  every wrapper line verbatim except the primitive's two inputs, which become
  ``delvto='klt_delvto'`` and ``mulu0='1+klt_mulu0'`` (both formals default to
  ``0``, i.e. the nominal device); and
- resolves the sigma (:func:`resolve_sigma`) by evaluating the wrapper's own
  ``agauss(0, <variation>, <level>)`` term with the instance's parameters. A
  coefficient the model states as zero yields ``sigma: 0.0`` (*modelled*); a
  term the wrapper does not carry, or one klt cannot evaluate, yields
  ``sigma: null`` (*unavailable*) with the reason -- never a guessed number.
"""

from __future__ import annotations

import ast
import math
import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import _spice_number
from ._spice_tokens import split_spice_tokens
from .sim_mismatch_declarations import deck_regions, merge_equals

#: Primitive inputs a probe may perturb -> ``(units, nominal, default step)``.
#: The steps are the ones the reference measurement in issue #10179 used.
PARAMETERS: dict[str, tuple[str, float, float]] = {
    "delvto": ("V", 0.0, 1e-3),
    "mulu0": ("1", 1.0, 1e-2),
}

#: The formal each generated wrapper adds per input (the *offset* from nominal).
OFFSET_FORMAL = {"delvto": "klt_delvto", "mulu0": "klt_mulu0"}

#: What the primitive line reads instead of the model's random term. A
#: positive ``klt_mulu0`` raises the primitive multiplier, whatever sign the
#: wrapper gave its own random draw.
_PRIMITIVE_INPUT = {"delvto": "'klt_delvto'", "mulu0": "'1+klt_mulu0'"}

#: Name prefix of a generated wrapper (``klt_msens_pfet_06v0``).
GENERATED_PREFIX = "klt_msens_"

#: The wrapper's random term per input, whitespace removed: ``<draw>*<switch>``
#: around ``0`` for ``delvto``, ``1 +/- <draw>*<switch>`` for ``mulu0`` (the
#: sign does not change the sigma). Anything else is not read.
_DRAW = r"(?:(?P<a>[a-z_]\w*)\*sw_stat_mismatch|sw_stat_mismatch\*(?P<b>[a-z_]\w*))"
_TERM_RE = {
    "delvto": re.compile(rf"^{_DRAW}$"),
    "mulu0": re.compile(rf"^1[+-]{_DRAW}$"),
}
_AGAUSS_RE = re.compile(r"^agauss\(\s*0(?:\.0*)?\s*,(?P<var>.+),(?P<level>[^,]+)\)$")

_BINARY: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: math.pow,
}
_FUNCTIONS: dict[str, Callable[..., float]] = {
    "sqrt": math.sqrt,
    "abs": abs,
    "pow": math.pow,
}


class ModelError(ValueError):
    """The selected model does not offer a wrapper klt can probe."""


class _Unavailable(Exception):
    """A sigma klt cannot resolve; the message is the reported reason."""


def _unquote(text: str) -> str:
    cleaned = text.strip()
    if len(cleaned) >= 2 and cleaned[0] + cleaned[-1] in ("''", '""', "{}"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def _assignments(tokens: list[str]) -> dict[str, str]:
    """Lower-cased ``name -> value text`` of the ``name=value`` tokens."""
    return {
        name.strip().lower(): value
        for name, _, value in (t.partition("=") for t in tokens if "=" in t[1:])
    }


class _Collector:
    """Keeps the first definition of each wanted subcircuit, as its
    comment-free logical lines. Called once per card of a deck region; only
    the card's folded, comment-free ``code`` is read."""

    def __init__(self, wanted: set[str]) -> None:
        self.wanted = wanted
        self.found: dict[str, list[str]] = {}
        self._open: tuple[str, list[str]] | None = None
        self._depth = 0

    def __call__(
        self, _path: str, _raw: list[str], _first: int, _last: int, code: str
    ) -> None:
        stripped = code.strip()
        low = stripped.lower()
        if not stripped or stripped[0] == "*":
            return
        if low.startswith(".subckt"):
            self._depth += 1
            tokens = split_spice_tokens(stripped)
            name = tokens[1].lower() if len(tokens) > 1 else ""
            if self._depth == 1 and name in self.wanted and name not in self.found:
                self._open = (name, [])
        if self._open is not None:
            self._open[1].append(stripped)
        if low.startswith(".ends"):
            self._depth = max(0, self._depth - 1)
            if self._depth == 0 and self._open is not None:
                self.found[self._open[0]] = self._open[1]
                self._open = None


def read_wrappers(
    netlist_path: str | None,
    param_file: str | None,
    decks: list[list[tuple[str, str]]],
    wanted: set[str],
) -> dict[str, list[str]]:
    """The definition of each ``wanted`` subcircuit (lower-cased names) as the
    run's decks see it: each of ``decks`` is one corner's ``(library,
    section)`` cards, read after ``param_file`` and ``netlist_path`` and in
    deck order, each with its ``.include``/``.lib`` closure
    (:func:`~klayout_tools.sim_mismatch_declarations.deck_regions`).

    Corners may select different sections; a subcircuit they define differently is
    refused, because one generated copy runs at every point."""
    found: dict[str, list[str]] = {}
    for sections in decks or [[]]:
        for cards in deck_regions(netlist_path, param_file, sections):
            collector = _Collector(wanted)
            for card in cards:
                if card.kind != "section" and card.raw:
                    collector(card.path, card.raw, card.first, card.last, card.code)
            for name, lines in collector.found.items():
                if found.setdefault(name, lines) != lines:
                    raise ModelError(
                        f"subcircuit {name!r} is defined differently by the model "
                        "sections this request's corners select; "
                        "mismatch_sensitivity runs one generated copy of it at "
                        "every point, so probe those corners in separate requests"
                    )
    return found


@dataclass(frozen=True)
class Wrapper:
    """One device wrapper: its logical lines and the single MOS primitive."""

    name: str
    lines: list[str]
    header: list[str]
    primitive_at: int
    primitive: list[str]
    formals: dict[str, str]
    body_params: dict[str, str]


def parse_wrapper(name: str, lines: list[str]) -> Wrapper:
    """Read a wrapper definition; refuse a shape with anything but exactly one
    MOS primitive, where "the primitive input" would be ambiguous."""
    header = merge_equals(split_spice_tokens(lines[0]))
    body_params: dict[str, str] = {}
    elements: list[int] = []
    for index, line in enumerate(lines[1:-1], start=1):
        if line.lower().startswith(".param"):
            body_params.update(_assignments(merge_equals(split_spice_tokens(line))[1:]))
        elif line[0] != ".":
            elements.append(index)
    if len(elements) != 1 or lines[elements[0]][0] not in "mM":
        raise ModelError(
            f"subcircuit {name!r} is not a single-MOS device wrapper "
            f"({len(elements)} element line(s) in its body); mismatch_sensitivity "
            "perturbs the one primitive a PDK wrapper instantiates"
        )
    return Wrapper(
        name=name,
        lines=lines,
        header=header,
        primitive_at=elements[0],
        primitive=merge_equals(split_spice_tokens(lines[elements[0]])),
        formals=_assignments(header[2:]),
        body_params=body_params,
    )


def generated_name(wrapper: Wrapper) -> str:
    return GENERATED_PREFIX + re.sub(r"[^a-z0-9_]", "_", wrapper.name)


def generated_lines(wrapper: Wrapper) -> list[str]:
    """The probe copy of ``wrapper``: renamed, two offset formals added, and
    the primitive's ``delvto``/``mulu0`` driven by them. With both offsets at
    their default ``0`` the primitive sees ``delvto=0`` and ``mulu0=1`` --
    what the original gives it with random variation switched off."""
    name = generated_name(wrapper)
    header = [".subckt", name, *wrapper.header[2:]]
    header += [f"{formal}=0" for formal in OFFSET_FORMAL.values()]
    primitive = [
        token
        for token in wrapper.primitive
        if "=" not in token or token.partition("=")[0].strip().lower() not in PARAMETERS
    ]
    primitive += [f"{key}={value}" for key, value in _PRIMITIVE_INPUT.items()]
    body = list(wrapper.lines[1:-1])
    body[wrapper.primitive_at - 1] = " ".join(primitive)
    return [" ".join(header), *body, f".ends {name}"]


class _Scope:
    """Numeric evaluation of the wrapper's ``.param`` chain for one instance:
    an instance-line value beats a body ``.param``, which beats a formal's
    default. Plain arithmetic only; anything else is :class:`_Unavailable`."""

    def __init__(self, wrapper: Wrapper, instance: dict[str, str]) -> None:
        self._wrapper = wrapper
        self._instance = instance
        self.inputs: dict[str, float] = {}

    def value(self, name: str, stack: tuple[str, ...] = ()) -> float:
        if name in stack:
            raise _Unavailable(f"parameter {name!r} is defined in terms of itself")
        for source in (
            self._instance,
            self._wrapper.body_params,
            self._wrapper.formals,
        ):
            if name in source:
                text = _unquote(source[name])
                break
        else:
            raise _Unavailable(f"the wrapper defines no parameter {name!r}")
        number = _spice_number.parse(text)
        if number is not None:
            self.inputs[name] = number
            return number
        if source is self._instance:
            raise _Unavailable(
                f"the instance sets {name}={source[name]}, which is not a numeric "
                "literal klt can read from the netlist"
            )
        return self.evaluate(text, (*stack, name))

    def evaluate(self, text: str, stack: tuple[str, ...] = ()) -> float:
        expression = _unquote(text).lower().replace("^", "**")
        try:
            tree = ast.parse(expression, mode="eval")
            return float(self._node(tree.body, stack))
        except SyntaxError:
            raise _Unavailable(
                f"expression {expression!r} is not plain arithmetic"
            ) from None
        except (ArithmeticError, ValueError, TypeError) as exc:
            raise _Unavailable(
                f"expression {expression!r} could not be evaluated ({exc})"
            ) from None

    @staticmethod
    def _constant(value: object) -> float:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise _Unavailable("the expression uses a construct klt does not evaluate")
        return float(value)

    def _node(self, node: ast.AST, stack: tuple[str, ...]) -> float:
        if isinstance(node, ast.Constant):
            return self._constant(node.value)
        if isinstance(node, ast.Name):
            return self.value(node.id, stack)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
            operand = self._node(node.operand, stack)
            return -operand if isinstance(node.op, ast.USub) else operand
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            return float(
                _BINARY[type(node.op)](
                    self._node(node.left, stack), self._node(node.right, stack)
                )
            )
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCTIONS
            and not node.keywords
        ):
            args = [self._node(arg, stack) for arg in node.args]
            return float(_FUNCTIONS[node.func.id](*args))
        raise _Unavailable("the expression uses a construct klt does not evaluate")


def _draw_term(wrapper: Wrapper, parameter: str) -> tuple[str, str, str]:
    """``(draw, variation, level)`` texts of the wrapper's random term for
    ``parameter``, or :class:`_Unavailable` naming what is missing."""
    assigned = _assignments(wrapper.primitive).get(parameter)
    if assigned is None:
        raise _Unavailable(
            f"the {wrapper.name} wrapper passes no {parameter} to its "
            "primitive, so the model defines no mismatch for this input"
        )
    term = _TERM_RE[parameter].match(_unquote(assigned).lower().replace(" ", ""))
    if term is None:
        raise _Unavailable(
            f"the wrapper's {parameter}={assigned} is not the "
            "'<draw>*sw_stat_mismatch' term klt reads a sigma from"
        )
    draw = term.group("a") or term.group("b")
    definition = wrapper.body_params.get(draw)
    if definition is None:
        raise _Unavailable(f"the wrapper never defines the draw {draw!r}")
    call = _AGAUSS_RE.match(_unquote(definition).lower().replace(" ", ""))
    if call is None:
        raise _Unavailable(
            f"the draw {draw}={definition} is not an "
            "'agauss(0, <variation>, <level>)' term"
        )
    return draw, call.group("var"), call.group("level")


def resolve_sigma(
    wrapper: Wrapper, parameter: str, instance_tokens: list[str]
) -> dict[str, Any]:
    """The model's one-device sigma of ``parameter`` for one instance.

    ``{"sigma": <number>, "sigma_status": "modelled", "sigma_model": {...}}``
    when the wrapper's own ``agauss(0, variation, level)`` term evaluates
    (``sigma = |variation / level|``, so a coefficient the model sets to zero
    gives exactly ``0.0``); otherwise ``{"sigma": None, "sigma_status":
    "unavailable", "sigma_reason": <why>}``."""
    try:
        draw, variation, level = _draw_term(wrapper, parameter)
        scope = _Scope(wrapper, _assignments(instance_tokens))
        level_value = scope.evaluate(level)
        if level_value == 0:
            raise _Unavailable(f"the draw {draw!r} has a zero sigma level")
        sigma = abs(scope.evaluate(variation) / level_value)
        if not math.isfinite(sigma):
            raise _Unavailable(f"the sigma of {draw!r} is not finite")
    except _Unavailable as exc:
        return {"sigma": None, "sigma_status": "unavailable", "sigma_reason": str(exc)}
    return {
        "sigma": sigma,
        "sigma_status": "modelled",
        "sigma_model": {
            "draw": draw,
            "variation": variation,
            "sigma_level": level_value,
            "inputs": dict(sorted(scope.inputs.items())),
        },
    }
