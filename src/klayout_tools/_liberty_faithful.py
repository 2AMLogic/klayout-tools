"""Rewrite the Liberty cells Yosys ``read_liberty`` would mis-import (issues
#12114, #12155).

``clear_preset_var1``/``var2`` give the level of each state variable while
``clear`` and ``preset`` both assert. Yosys (0.67) gets them wrong two ways:

* ``ff`` groups: it gates ``clear`` and ``preset`` against each other, but
  first strips a top-level inversion from each condition and then gates the
  bare, active-low nets as if they were active-high. A flop written
  ``clear : "!RN"; preset : "!SN"`` (the usual standard-cell form) is then set
  or cleared with both controls released. Writing a condition ``E`` as
  ``(E) & (E)`` keeps its meaning and leaves no inversion to strip.
* ``latch`` groups: it ignores both attributes and lets ``preset`` win. The two
  conditions are made mutually exclusive instead, so only the declared winner
  asserts and the priority no longer matters. Where both state variables take
  the *same* level, the second is not the inverse of the first, so it becomes a
  latch of its own.

Both forms stay correct on a Yosys that handles the attributes itself. Only the
values ``L`` and ``H`` are modelled: a cell declaring any other becomes a stub
which fails elaboration, naming the cell and the Liberty file, where a design
uses it. (Yosys itself refuses an ``N`` or ``T`` flip-flop when it reads the
file, used or not.)

Shared by ``klt equiv`` (:mod:`.equiv_liberty_ff`) and ``klt formal``
(:mod:`.formal_liberty`). The Liberty file is never edited:
:func:`faithful_cells` returns the affected cells alone.
"""

from __future__ import annotations

import gzip
import re
import zlib
from dataclasses import dataclass, field
from functools import lru_cache

# Unrolled: an alternation per character is several times slower on a full PDK.
_STRING = r'"[^"\\]*(?:\\.[^"\\]*)*"'
#: A backslash at the end of a line, which Yosys's lexer skips altogether.
_CONTINUATION = r"\\\r?\n"
_COMMENT_OR_STRING = re.compile(
    rf"({_STRING})|/\*.*?\*/|//[^\n]*|{_CONTINUATION}", re.DOTALL
)
_STRUCTURE = re.compile(rf"{_STRING}|[{{}};]", re.DOTALL)
_GROUP_HEADER = re.compile(rf'([A-Za-z_]\w*)\s*\((?:{_STRING}|[^()"])*\)\s*$')
# DOTALL lets a quoted value carry a line continuation.
_VALUE = rf"\s*:\s*({_STRING}|[^;{{}}\n]+)[ \t]*;?"
_CONDITION = re.compile(rf"\b(clear|preset){_VALUE}", re.DOTALL)
_LATCH_INPUT = re.compile(rf"\b(clear|preset|data_in){_VALUE}", re.DOTALL)
_SIMULTANEOUS = re.compile(
    r'\bclear_preset_var([12])\s*:\s*"?\s*([^\s";{}]*)\s*"?[ \t]*;?'
)
_GROUP_ARGUMENT = re.compile(r"\(([^()]*)\)")
_DIRECTION = re.compile(r'\bdirection\s*:\s*"?(input|output|inout|internal)\b')
#: The groups inside a cell that a functional import reads. Timing and power
#: tables, and ``test_cell``'s own flip-flop, are left out of the result.
_FUNCTIONAL_GROUPS = frozenset({"pin", "bus", "bundle", "type", "ff", "latch"})
_OPPOSITE = {"L": "H", "H": "L"}


class LibertyModelError(ValueError):
    """A Liberty file that cannot be read."""


@dataclass(frozen=True)
class FaithfulCells:
    """The cells of one Liberty file to define over Yosys's own reading of it."""

    #: A Liberty library of the rewritten cells.
    library: str | None = None
    #: RTLIL stubs of the cells which cannot be modelled.
    stubs: str | None = None


@dataclass
class _Group:
    """``name (...) { ... }``, as offsets into the comment-free text."""

    name: str
    start: int
    body: int
    end: int = -1
    children: list[_Group] = field(default_factory=list)


def _parse_groups(text: str) -> list[_Group]:
    roots: list[_Group] = []
    stack: list[_Group] = []
    boundary = 0
    for match in _STRUCTURE.finditer(text):
        token = match.group()
        if token.startswith('"'):
            continue
        if token == "{":
            header = _GROUP_HEADER.search(text, boundary, match.start())
            group = _Group(
                header[1] if header else "",
                header.start() if header else match.start(),
                match.end(),
            )
            (stack[-1].children if stack else roots).append(group)
            stack.append(group)
        elif token == "}" and stack:
            stack.pop().end = match.end()
        boundary = match.end()
    return roots


def _arguments(text: str, group: _Group) -> list[str]:
    """The names in ``group``'s parentheses."""
    match = _GROUP_ARGUMENT.search(text, group.start, group.body)
    names = match[1].split(",") if match else []
    return [name.strip().strip('"') for name in names if name.strip().strip('"')]


def _expression(value: str) -> str:
    """An attribute value as a bare boolean expression."""
    return re.sub(_CONTINUATION, " ", value.strip().strip('"')).strip()


def _declared(text: str, group: _Group) -> dict[str, str]:
    """``{"1": value, "2": value}`` for the ``clear_preset_var*`` of ``group``."""
    return dict(_SIMULTANEOUS.findall(text, group.body, group.end))


def _declares_both_controls(text: str, group: _Group) -> bool:
    """Whether ``group`` says what happens while ``clear`` and ``preset`` both
    assert."""
    body = text[group.body : group.end]
    return bool(_SIMULTANEOUS.search(body)) and {
        match[1] for match in _CONDITION.finditer(body)
    } == {"clear", "preset"}


def _levels(declared: dict[str, str]) -> tuple[str, str]:
    """The level of each state variable while both controls assert. One declared
    alone leaves the other as its inverse."""
    first, second = declared.get("1", ""), declared.get("2", "")
    return (
        first or _OPPOSITE.get(second, second),
        second or _OPPOSITE.get(first, first),
    )


def _is_gated_ff(text: str, group: _Group) -> bool:
    """Whether Yosys gates this group's ``clear`` and ``preset`` together."""
    return group.name == "ff" and _declares_both_controls(text, group)


def _is_misread_latch(text: str, group: _Group) -> bool:
    """Whether Yosys's own reading of this latch -- ``preset`` wins and ``IQN``
    is ``~IQ`` -- differs from what it declares."""
    return (
        group.name == "latch"
        and _declares_both_controls(text, group)
        and len(_arguments(text, group)) == 2
        and _levels(_declared(text, group)) != ("H", "L")
    )


def _doubled(match: re.Match[str]) -> str:
    condition = _expression(match[2])
    return f'{match[1]} : "({condition}) & ({condition})";'


def _exclusive(clear: str, preset: str, level: str) -> dict[str, str]:
    """``clear`` and ``preset`` for a latch whose state is ``level`` while both
    assert: the loser is gated off by the winner."""
    if level == "L":
        return {"clear": clear, "preset": f"({preset}) & !({clear})"}
    return {"clear": f"({clear}) & !({preset})", "preset": preset}


def _latch_group(states: str, body: str, inputs: dict[str, str]) -> str:
    """A ``latch (states)`` group: ``body`` with ``inputs`` replacing its
    attributes of the same name and no ``clear_preset_var*``."""
    body = _LATCH_INPUT.sub(
        lambda match: (
            f'{match[1]} : "{inputs[match[1]]}";' if match[1] in inputs else match[0]
        ),
        _SIMULTANEOUS.sub("", body),
    )
    return f"latch ({states}) {{{body}"


def _faithful_latch(text: str, group: _Group) -> str:
    """The replacement for a misread ``latch`` group with ``L``/``H`` values."""
    body = text[group.body : group.end]
    found = {match[1]: _expression(match[2]) for match in _LATCH_INPUT.finditer(body)}
    state, other = _arguments(text, group)
    level, other_level = _levels(_declared(text, group))
    clear, preset = found["clear"], found["preset"]
    forward = _exclusive(clear, preset, level)
    if level != other_level:
        return _latch_group(f"{state}, {other}", body, forward)
    # The second state is set by `clear` and cleared by `preset`.
    inverse = _exclusive(preset, clear, other_level)
    if "data_in" in found:
        inverse["data_in"] = f"!({found['data_in']})"
    return "\n".join(
        (
            _latch_group(f"{state}, klt_spare_{state}", body, forward),
            _latch_group(f"{other}, klt_spare_{other}", body, inverse),
        )
    )


def _functional_text(text: str, group: _Group) -> str:
    """``group`` without the groups a functional import ignores, each misread
    flip-flop or latch rewritten."""
    if _is_misread_latch(text, group):
        return _faithful_latch(text, group)
    parts = []
    cursor = group.start
    for child in group.children:
        parts.append(text[cursor : child.start])
        if child.name in _FUNCTIONAL_GROUPS:
            parts.append(_functional_text(text, child))
        cursor = child.end
    parts.append(text[cursor : group.end])
    joined = "".join(parts)
    return _CONDITION.sub(_doubled, joined) if group.name == "ff" else joined


def _affected_groups(text: str, cell: _Group) -> list[_Group]:
    """The flip-flop and latch groups of ``cell`` which Yosys would mis-import."""
    return [
        child
        for child in cell.children
        if _is_gated_ff(text, child) or _is_misread_latch(text, child)
    ]


def _ports(text: str, group: _Group, direction: str = "input") -> list[tuple[str, str]]:
    """``(direction, name)`` of each port of a cell, or of a bundle in it."""
    ports = []
    for child in group.children:
        if child.name not in ("pin", "bus", "bundle"):
            continue
        declared = _DIRECTION.search(text, child.body, child.end)
        found = declared[1] if declared else direction
        if child.name == "bundle":
            ports += _ports(text, child, found)
        elif found != "internal":
            ports += [(found, name) for name in _arguments(text, child)]
    return ports


@dataclass(frozen=True)
class _Unsupported:
    """A used-only-to-be-refused cell: its name, what it is, values and ports."""

    name: str
    kind: str
    values: str
    ports: tuple[tuple[str, str], ...]


def _unsupported(text: str, cell: _Group, groups: list[_Group]) -> _Unsupported | None:
    """``cell`` as a cell to refuse, when its mis-imported ``groups`` declare a
    value that is not modelled."""
    values = {value for group in groups for value in _declared(text, group).values()}
    names = _arguments(text, cell)
    if not values - _OPPOSITE.keys() or not names:
        return None
    return _Unsupported(
        names[0],
        "latch" if any(group.name == "latch" for group in groups) else "ff",
        ",".join(sorted(values - _OPPOSITE.keys())),
        tuple(_ports(text, cell)),
    )


@lru_cache(maxsize=4)
def _rewritten_library(data: bytes) -> tuple[str | None, tuple[_Unsupported, ...]]:
    """The affected cells of one Liberty file's bytes: those with modelled
    values as a library of their own, and the others. Cached: every proof
    stage writes its own script from the same file."""
    if data.startswith(b"\x1f\x8b"):
        data = gzip.decompress(data)
    if b"clear_preset_var" not in data:
        return None, ()
    # A comment becomes a space; a string is kept, a space after it being inert.
    text = _COMMENT_OR_STRING.sub(r"\1 ", data.decode("utf-8", errors="replace"))
    types: list[_Group] = []
    cells: list[_Group] = []
    refused: list[_Unsupported] = []
    for library in _parse_groups(text):
        for group in library.children:
            if group.end < 0:
                continue  # unterminated: the full read reports it
            if group.name == "type":
                types.append(group)
            elif group.name == "cell" and (affected := _affected_groups(text, group)):
                unsupported = _unsupported(text, group, affected)
                if unsupported:
                    refused.append(unsupported)
                else:
                    cells.append(group)
    if not cells:
        return None, tuple(refused)
    body = "\n".join(_functional_text(text, group) for group in types + cells)
    return f"library (klt_faithful) {{\n{body}\n}}", tuple(refused)


def _unsupported_stubs(cells: tuple[_Unsupported, ...], path: str) -> str:
    """RTLIL for modules that instantiate a module nothing defines, so that
    ``hierarchy -check`` rejects a design which uses one and ignores the rest.
    The missing module's name is the diagnostic Yosys prints."""

    def token(text: str) -> str:
        return "\\" + re.sub(r"\s", "_", text)

    lines = []
    for cell in cells:
        reason = (
            f"klt_unsupported_liberty_{cell.kind}:cell={cell.name}:"
            f"clear_preset_var={cell.values}:only_L_and_H_are_modelled:liberty={path}"
        )
        lines.append(f"module {token(cell.name)}")
        lines += [
            f"  wire {direction} {index} {token(name)}"
            for index, (direction, name) in enumerate(cell.ports, start=1)
        ]
        lines += [f"  cell {token(reason)} \\u", "  end", "end"]
    return "\n".join(lines)


def faithful_cells(path: str) -> FaithfulCells:
    """The cells of Liberty ``path`` which Yosys would mis-import. A missing
    file has none: the read of it reports that."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
        library, refused = _rewritten_library(data)
    except FileNotFoundError:
        return FaithfulCells()
    except (OSError, EOFError, zlib.error) as exc:
        raise LibertyModelError(f"could not read liberty '{path}': {exc}") from exc
    stubs = _unsupported_stubs(refused, path) if refused else None
    return FaithfulCells(library, stubs)
