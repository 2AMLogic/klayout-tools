"""Which device model each instance card of a netlist names (issue #10314).

The lexical half of :mod:`klayout_tools.sim_pdk_option_check`; its docstring
states the scope. A bare identifier on a passive card may be a value given by
parameter rather than a model, so it is resolved against the parameters in
scope at that card, and left ambiguous when the netlist alone cannot tell.
"""

from __future__ import annotations

import re
from collections.abc import Container, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

from ._spice_text import circuit_lines
from ._spice_tokens import split_card_assignments, split_spice_tokens
from .sim_alter_scan import _PARAM_DECL_EXPR_RE, _PARAM_DECL_NAME_RE
from .sim_mismatch_declarations import logical_lines_with_comments, split_eol_comment

#: Where a primitive card names its model: an index into the card's
#: positional tokens (the card name is index 0), by the card's type letter.
#: ``M d g s b model``, ``D a c model``, ``J``/``Z d g s model``. ``Q`` takes
#: the slot after three or four nodes (``Q c b e [s] model``) and is read on
#: its own. A card of any other letter names no model position.
_PRIMITIVE_MODEL_INDEX = {"m": 5, "d": 3, "j": 4, "z": 4}

#: How many nodes lead each primitive card (``Q`` may add a fourth). A netlist
#: may wrap them in parentheses (``R1 (in 0) model``).
_NODE_COUNT = {"r": 2, "c": 2, "l": 2, "d": 2, "j": 3, "z": 3, "m": 4, "q": 3}
_NODE_SEPARATORS_RE = re.compile(r"[\s(),]+")

#: The passives whose card may carry a model: ``R a b model [value]`` or the
#: value-first ``R a b value model``.
_PASSIVE_KINDS = ("r", "c", "l")

# A numeric literal with its optional scale/unit suffix (`4k`, `1meg`, `2u`);
# `2N2222` is a name.
_NUMBER_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?[a-z]*$", re.I)
_CONDITIONAL_RE = re.compile(r"\.(?P<directive>if|endif)\b", re.I)


class Scan(NamedTuple):
    """The instance cards of a netlist that name a model, in file order."""

    #: ``(instance name, model)`` outside every ``.if``/``.endif`` block.
    active: list[tuple[str, str]]
    #: The same, inside one.
    conditional: list[tuple[str, str]]
    #: ``(instance name, identifiers)`` of a card whose identifiers may each
    #: be its model or a parameter giving its value.
    ambiguous: list[tuple[str, list[str]]]


@dataclass
class _Scope:
    """The names one ``.subckt`` body (or the top level) declares."""

    parent: _Scope | None = None
    params: set[str] = field(default_factory=set)
    #: ``.model`` names, visible here and in nested bodies only.
    models: set[str] = field(default_factory=set)
    #: Declared only inside ``.if``, so perhaps not at all.
    maybe: set[str] = field(default_factory=set)

    def chain(self) -> list[_Scope]:
        outer = [] if self.parent is None else self.parent.chain()
        return [self, *outer]


@dataclass
class _Names:
    """What decides, beside the scopes, what an identifier is."""

    #: An ``.include``/``.lib`` file, not followed, may declare parameters.
    includes: bool = False
    #: Parameters the deck composed around the netlist declares.
    outer: Container[str] = ()

    def reading(self, token: str, scope: _Scope, *, value_given: bool) -> str:
        """``value``, ``model`` or ``ambiguous`` for a bare identifier."""
        name = token.lower()
        chain = scope.chain()
        if any(name in outer.params for outer in chain):
            declared = any(name in outer.models for outer in chain)
            return "ambiguous" if declared else "value"
        # ngspice takes a parameter over a model of the same name, so a
        # visible `.model` does not settle what may be declared unseen.
        if any(name in outer.maybe for outer in chain):
            return "ambiguous"
        if name in self.outer and not value_given:
            return "ambiguous"
        return "ambiguous" if self.includes and not value_given else "model"


def instance_models(text: str) -> list[tuple[str, str]]:
    """``(instance name, model)`` for every instance card of ``text`` that
    names a model, in file order.

    Lexical, through the shared SPICE handling: :func:`element_lines` drops
    comments and folds ``+`` and trailing-backslash continuations,
    :func:`circuit_lines` skips ``.control`` blocks, and a card whose first
    token does not start with a letter (every dot-card: ``.subckt``,
    ``.model``, ``.param``, ...) is not an instance. Tokens come from
    :func:`split_spice_tokens`, and the parameter tail of an ``X`` call is
    found by :func:`split_card_assignments` -- so ``w = 1`` and a quoted
    expression are one token, and the model is the token before the tail (the
    last positional token of the card).
    """
    return scan_instances(text).active


def scan_instances(text: str, outer: Container[str] = ()) -> Scan:
    """:func:`instance_models` with the cards it leaves out: those inside an
    ``.if`` block and those whose model cannot be told from a value.
    ``outer`` holds the names that may be parameters declared around
    ``text``."""
    names = _Names(outer=outer)
    cards = _scoped_cards(text, names)
    scan = Scan([], [], [])
    for tokens, scope, depth in cards:
        name = tokens[0]
        model, unsure = _card_model(name, tokens[1:], names, scope)
        if unsure:
            scan.ambiguous.append((name, unsure))
        elif model is not None:
            (scan.conditional if depth else scan.active).append((name, model))
    return scan


def _scoped_cards(text: str, names: _Names) -> list[tuple[list[str], _Scope, int]]:
    """``(tokens, scope, .if depth)`` per instance card, filling ``names`` and
    the scopes' declarations -- all of them before any card is judged, since a
    declaration may follow its use."""
    cards = []
    scope = _Scope()
    depth = 0
    for card in circuit_lines([code for _, code in element_lines(text)]):
        tokens = split_spice_tokens(card)
        head = tokens[0].lower()
        directive = _CONDITIONAL_RE.match(head)
        if directive is not None:
            opens = directive["directive"] == "if"
            depth = depth + 1 if opens else max(depth - 1, 0)
        elif head == ".subckt":
            scope = _Scope(scope)
            _declare(scope, card, depth)
        elif head == ".ends":
            scope = scope.parent or scope
        elif head == ".param":  # not `.csparam`, which no card reads
            _declare(scope, card, depth)
        elif head == ".model" and len(tokens) > 1:
            model = tokens[1].lower()
            scope.models.update((model, model.split(".")[0]))  # binned `name.N`
        elif head in (".include", ".inc") or (head == ".lib" and len(tokens) > 2):
            names.includes = True
        elif head[0].isalpha():
            cards.append((tokens, scope, depth))
    return cards


def declared_names(card: str) -> list[str]:
    """The lower-cased ``name=`` assignments of a ``.param``/``.subckt``
    card."""
    parts = card.lower().split(None, 1)
    if len(parts) < 2:
        return []
    return _PARAM_DECL_NAME_RE.findall(_PARAM_DECL_EXPR_RE.sub(" 0 ", parts[1]))


def _declare(scope: _Scope, card: str, depth: int) -> None:
    """Record the assignments of a ``.param``/``.subckt`` card in ``scope``."""
    (scope.maybe if depth else scope.params).update(declared_names(card))


def _join_backslashes(text: str) -> str:
    """``text`` with each line ending in two backslashes joined to the next
    non-blank one, as ngspice does (measured on ngspice-47): an end-of-line
    comment before them does not stop it, and a ``*`` line never continues.
    A joined line stays where it began, with blank lines in place of those it
    took, so every other line keeps its number."""
    lines: list[str] = []
    head: str | None = None
    taken = 0
    for line in text.split("\n"):
        if head is not None:
            if not line.strip():
                taken += 1
                continue
            line, head = f"{head} {line}", None
        stripped = line.rstrip()
        if stripped.endswith("\\\\") and not stripped.lstrip().startswith("*"):
            head = split_eol_comment(stripped[:-2])[0]
            taken += 1
        else:
            lines += [line, *[""] * taken]
            taken = 0
    if head is not None:
        lines.append(head)
    return "\n".join(lines)


def element_lines(text: str) -> list[tuple[int, str]]:
    """``(first physical line, card)`` for each folded, comment-free logical
    line, as ngspice reads element and declaration cards. The design and the
    model libraries around it are both read through this."""
    text = _join_backslashes(text)
    raw = text.split("\n")
    return [
        (first, code)
        for first, _, code, *_ in logical_lines_with_comments(text)
        # A line that is only a `;` comment ends the element above it, and
        # ngspice discards the continuations that follow.
        if split_eol_comment(raw[first])[0].strip()
    ]


def _positional(tokens: Sequence[str]) -> list[str]:
    """``tokens`` up to the optional ``PARAMS:`` separator or first
    ``name=value`` -- the same boundary :func:`split_card_assignments` uses."""
    kept: list[str] = []
    for token in tokens:
        if token.lower() == "params:" or "=" in token:
            break
        kept.append(token)
    return kept


def _plain_nodes(tokens: Sequence[str], count: int) -> list[str]:
    """``tokens`` with the parentheses and commas around the leading ``count``
    nodes removed, so the model keeps its position."""
    nodes: list[str] = []
    for index, token in enumerate(tokens):
        if len(nodes) >= count:
            return [*nodes, *tokens[index:]]
        nodes.extend(part for part in _NODE_SEPARATORS_RE.split(token) if part)
    return nodes


def _card_model(
    name: str, tokens: Sequence[str], names: _Names, scope: _Scope
) -> tuple[str | None, list[str]]:
    """``(model, [])`` for one instance card (``tokens`` follow the card
    ``name``), ``model`` being ``None`` when the card has none at its model
    position; ``(None, identifiers)`` when a passive's cannot be told."""
    kind = name[0].lower()
    if kind == "x":
        assignments, model = split_card_assignments(list(tokens))
        if not assignments and model is None:
            model = next(reversed(_positional(tokens)), None)
        # `(a b)model`: the closing parenthesis ends the node list.
        return (model.rsplit(")", 1)[-1] or None if model else None), []
    positional = [name, *_positional(_plain_nodes(tokens, _NODE_COUNT.get(kind, 0)))]
    if kind == "q":
        return _bjt_model(positional, names, scope), []
    if kind in _PASSIVE_KINDS:
        return _passive_model(positional[3:5], names, scope)
    return _at(positional, _PRIMITIVE_MODEL_INDEX.get(kind, -1)), []


def _passive_model(
    slots: Sequence[str], names: _Names, scope: _Scope
) -> tuple[str | None, list[str]]:
    """The model among the two slots after a passive's nodes."""
    unsure: list[str] = []
    value_given = False
    for token in slots:
        if not _is_value(token):
            reading = names.reading(token, scope, value_given=value_given)
            if reading == "model" and not unsure:
                return token, []
            if reading != "value":
                unsure.append(token)
                continue
        value_given = True
    return None, unsure


def _is_value(token: str) -> bool:
    """A number or an expression (or a card keyword), never a model name."""
    return (
        token[0] in "{'\"("
        or token.lower() in ("ac", "off")
        or _NUMBER_RE.match(token) is not None
    )


def _bjt_model(positional: list[str], names: _Names, scope: _Scope) -> str | None:
    """``Q c b e [s] model [area ...] [off]``: the last token that is not a
    value (literal or parameter), after at least three nodes."""
    end = len(positional)
    while end > 5 and (
        _is_value(positional[end - 1])
        or names.reading(positional[end - 1], scope, value_given=True) == "value"
    ):
        end -= 1
    return positional[end - 1] if end >= 5 else None


def _at(positional: list[str], index: int) -> str | None:
    return positional[index] if 0 <= index < len(positional) else None
