"""Locate one top-level ``.subckt`` definition in a SPICE deck (``klt netlist
--check --subckt``, issue #10851).

``klt netlist --check`` compares a committed file whole, which cannot verify
a deck that concatenates several independently exported ``--block`` cells:
checked against any one of those schematics it reports ``drifted``, because
the file holds the other cells too. ``--subckt NAME`` narrows the check to
the one definition the regenerated schematic stands for, and this module is
the part that finds it, on both sides, by the same rules.

The scan is lexical, not a SPICE parser. Which lines and tokens it reads
follows what ngspice does with them, because a definition ngspice reads and
the scan misses can turn into a ``match`` for a cell the simulator does not
use. Each rule is load-bearing for the verdict:

* **whole tokens, case-insensitively.** ``.SUBCKT CELL`` is what
  ``--subckt cell`` selects; ``.subckt cellx`` is not, and neither is the
  ``**.subckt`` comment xschem writes above the card.
* **comments are dropped first.** A whole line opening with ``*``, ``;``,
  ``$``, ``#`` or ``//``; inline, everything from ``;``, ``//`` or a ``$``
  that begins a token. A ``$`` *inside* a token is part of the name
  (``cell$1``).
* ``+`` **continuation lines belong to the card above them**, across comment
  and blank lines, and a token glued to the ``+`` is read. A ``+ .ends``
  continuation closes nothing.
* ``.macro`` ... ``.eom`` **defines a subcircuit too**, so it is a definition
  of its name like ``.subckt`` ... ``.ends``.
* **nesting is followed.** A definition nested inside another is scoped to
  its parent, so it is part of the parent's body: never what a deck-level
  name selects, and never a second definition that makes a name ambiguous.

``.include`` and ``.lib`` files are not followed.

Whatever leaves no single closed definition to compare -- absent, duplicate,
unterminated, or hiding behind an unclosed ``.control`` block -- is reported
as one of :data:`SELECTION_PROBLEMS` rather than guessed at: a definition
that cannot be located on both sides cannot be shown to match.
"""

from __future__ import annotations

import codecs
import re
from collections.abc import Sequence
from typing import Any, NamedTuple

from .netlist_export import NetlistError
from .netlist_inputs import split_inputs_record

#: How a whole-line comment starts, after indentation.
_COMMENT_LINE_STARTS = (b"*", b";", b"$", b"#", b"//")

#: Where an inline comment starts: ``;`` or ``//`` anywhere, or a ``$`` that
#: begins a token. The package's shared rule
#: (:func:`klayout_tools._spice_text.strip_spice_inline_comment`) keeps a
#: ``$VAR`` path for ``.include``; this scan reads only directives and names,
#: so ngspice's own default reading applies.
_INLINE_COMMENT = re.compile(rb";|//|(?<![^\s,])\$")

#: ``drift.selection.scope``: a ``--subckt`` check compares only the named
#: ``.subckt`` definition, never the whole deck.
SCOPE_SUBCKT = "subckt"

#: Every value ``drift.selection.<side>.problem`` takes (issue #10851), so a
#: consumer branches on why a definition could not be compared without
#: parsing ``reason``. A verdict carrying one is always ``"drifted"``: a
#: definition that cannot be located on both sides cannot be shown to match.
SELECTION_PROBLEMS = (
    "missing_file",  # no file at --output
    "not_found",  # no top-level .subckt with that name
    "duplicate",  # more than one top-level .subckt with that name
    "unterminated",  # no .ends closed it before the end of the text
    "malformed",  # an unclosed .control block inside it hides the .ends
)

#: A selected definition: its ``[first, last]`` line indexes (0-based,
#: inclusive), or the :data:`SELECTION_PROBLEMS` entry that left none.
Selected = tuple[int, int] | str


class _Definition(NamedTuple):
    """A top-level definition as :func:`_top_level_subckts` reads it:
    ``(name, first line index, last line index or None when never closed,
    whether an unclosed ``.control`` block is why, the directive that closes
    it)``."""

    name: bytes | None
    start: int
    end: int | None
    control_open: bool
    closer: bytes


def _card_tokens(raw: bytes) -> list[bytes]:
    """The tokens SPICE reads on one physical line, inline comment dropped;
    ``[]`` for a blank line or a whole-line comment."""
    line = raw.removeprefix(codecs.BOM_UTF8).lstrip()
    if line.startswith(_COMMENT_LINE_STARTS):
        return []
    return _INLINE_COMMENT.split(line, maxsplit=1)[0].split()


def _logical_cards(lines: list[bytes]) -> list[tuple[int, int, list[bytes]]]:
    """``(first line, last line, tokens)`` of each card of ``lines``.

    Blank and comment lines are no card and end none: a ``+`` line below them
    still continues the card above.
    """
    cards: list[tuple[int, int, list[bytes]]] = []
    for index, raw in enumerate(lines):
        tokens = _card_tokens(raw)
        if not tokens:
            continue
        if cards and tokens[0].startswith(b"+"):
            first, _, head = cards[-1]
            glued = [tokens[0][1:]] if len(tokens[0]) > 1 else []
            cards[-1] = (first, index, head + glued + tokens[1:])
        else:
            cards.append((index, index, tokens))
    return cards


def _outside_control_blocks(
    lines: list[bytes],
) -> tuple[list[tuple[int, int, list[bytes]]], bool]:
    """``(cards, open)``: the cards of ``lines`` outside every ``.control``
    ... ``.endc`` block, and whether one was still open at the end.

    The convention :func:`klayout_tools._spice_text.circuit_lines` applies to
    device cards: a control block's lines are interpreter commands, not
    directives, so an ``.ends`` inside one closes nothing, and an unclosed
    block swallows the rest of the text.
    """
    kept: list[tuple[int, int, list[bytes]]] = []
    in_control = False
    for first, last, tokens in _logical_cards(lines):
        keyword = tokens[0].lower()
        if in_control:
            in_control = keyword != b".endc"
        else:
            in_control = keyword == b".control"
            kept.append((first, last, tokens))
    return kept, in_control


def _closer_of(keyword: bytes) -> bytes | None:
    """The directive that ends the definition ``keyword`` opens, or ``None``
    when it opens none. ngspice reads ``.macro`` by prefix."""
    if keyword == b".subckt":
        return b".ends"
    return b".eom" if keyword.startswith(b".macro") else None


def _top_level_subckts(lines: list[bytes]) -> list[_Definition]:
    """The top-level ``.subckt`` and ``.macro`` definitions of ``lines``, in
    file order.

    A definition nothing closed before the end of the text is reported with
    ``end=None``. Only its own kind of directive closes it, matched by prefix
    as ngspice does (``.endsx`` closes a ``.subckt``). A stray closer outside
    every definition is ignored rather than counted against a later one.
    """
    cards, control_open = _outside_control_blocks(lines)
    found: list[_Definition] = []
    stack: list[_Definition] = []
    for first, last, tokens in cards:
        keyword = tokens[0].lower()
        closer = _closer_of(keyword)
        if closer is not None:
            name = tokens[1].lower() if len(tokens) > 1 else None
            stack.append(_Definition(name, first, None, False, closer))
        elif stack and keyword.startswith(stack[-1].closer):
            definition = stack.pop()
            if not stack:
                found.append(definition._replace(end=last))
    if stack:
        found.append(stack[0]._replace(control_open=control_open))
    return found


def _expansion_start(lines: list[bytes], header: int) -> int:
    """Include xschem's source-path comments belonging to this definition."""
    start = header
    for prefix in (b"** sch_path:", b"** sym_path:"):
        if start and lines[start - 1].startswith(prefix):
            start -= 1
    if start and re.match(rb"^\*\s+expanding\s+symbol:", lines[start - 1]):
        start -= 1
    return start


def omit_black_box_definitions(data: bytes, names: Sequence[str]) -> bytes:
    """Remove the named deck-level definitions, preserving all other SPICE bytes."""
    if not names:
        return data
    wanted = {name.lower() for name in names}
    lines = data.split(b"\n")
    kept: list[bytes] = []
    start = 0
    for definition in _top_level_subckts(lines):
        if definition.name is None:
            continue
        name = definition.name.decode("utf-8", errors="surrogateescape").lower()
        if name not in wanted:
            continue
        if definition.end is None:
            raise NetlistError(
                f"--black-box cannot omit unterminated definition {name!r}"
            )
        kept.extend(lines[start : _expansion_start(lines, definition.start)])
        start = definition.end + 1
    kept.extend(lines[start:])
    return b"\n".join(kept)


def _named_definitions(data: bytes, name: str) -> list[_Definition]:
    """The top-level ``.subckt name`` / ``.macro name`` definitions of
    ``data``.

    The name is matched as a whole token, case-insensitively, the way SPICE
    reads both the directive and the name.
    """
    wanted = name.encode("utf-8").lower()
    return [d for d in _top_level_subckts(data.split(b"\n")) if d.name == wanted]


def _selected_span(definitions: list[_Definition]) -> tuple[int, int] | str:
    """``[first, last]`` of the one closed definition among ``definitions``,
    or the :data:`SELECTION_PROBLEMS` entry that left nothing to compare."""
    if not definitions:
        return "not_found"
    if len(definitions) > 1:
        return "duplicate"
    definition = definitions[0]
    if definition.end is None:
        return "malformed" if definition.control_open else "unterminated"
    return definition.start, definition.end


def _span_bytes(data: bytes, span: tuple[int, int]) -> bytes:
    """The lines ``[span[0], span[1]]`` of ``data``, joined as they were."""
    lines = data.split(b"\n")
    return b"\n".join(lines[span[0] : span[1] + 1])


def _selection_side(selected: tuple[int, int] | str) -> dict[str, Any]:
    """One side of ``drift.selection``: the definition's 1-based inclusive
    line span, or the problem that left nothing to compare."""
    if isinstance(selected, str):
        return {"lines": None, "problem": selected}
    return {"lines": [selected[0] + 1, selected[1] + 1], "problem": None}


def _selection_block(
    name: str, committed: Selected, regenerated: Selected
) -> dict[str, Any]:
    """``drift.selection``: which definition was compared, on which lines,
    and what stopped either side when something did."""
    return {
        "subckt": name,
        "scope": SCOPE_SUBCKT,
        "committed": _selection_side(committed),
        "regenerated": _selection_side(regenerated),
    }


def _preceding_record(
    data: bytes, definitions: list[_Definition]
) -> dict[str, Any] | None:
    """The inputs record of the comment run directly above the first of
    ``definitions``, or ``None``.

    A concatenated deck carries one ``** klt-netlist-inputs:`` line per cell,
    so under ``--subckt`` the deck's first record may describe another cell.
    The record that describes the selected definition is the one in the
    comment run klt writes directly above its header, the nearest first.
    """
    if not definitions:
        return None
    lines = data.split(b"\n")
    prelude: list[bytes] = []
    for line in reversed(lines[: definitions[0].start]):
        if _card_tokens(line):
            break
        prelude.append(line)
    return split_inputs_record(b"\n".join(prelude) + b"\n")[1]


def _selection_reason(
    side: str, problem: str, name: str, definitions: list[_Definition]
) -> str:
    """``drift.reason`` for a side whose definition could not be selected.
    ``side`` is ``"committed"`` or ``"regenerated"``."""
    if problem == "missing_file":
        return "no committed netlist at the output path"
    where = "the committed deck" if side == "committed" else "the regenerated export"
    quoted = f"'.subckt {name}'"
    if problem == "not_found":
        return f"{where} has no top-level {quoted} definition to compare"
    if problem == "duplicate":
        starts = ", ".join(str(d.start + 1) for d in definitions)
        return (
            f"{where} defines {quoted} more than once at the top level "
            f"(lines {starts}), so there is no single definition to compare"
        )
    closer = definitions[0].closer.decode() if definitions else ".ends"
    if problem == "malformed":
        return (
            f"a '.control' block inside {where}'s {quoted} definition is "
            f"never closed, so its {closer} cannot be found"
        )
    return f"{where}'s {quoted} definition has no matching {closer}"
