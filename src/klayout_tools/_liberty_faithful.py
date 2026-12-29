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

Both forms stay correct on a Yosys that handles the attributes itself. The
Liberty file is never edited: :func:`faithful_cells` returns the affected
cells alone, rewritten, as a library of their own.
"""

from __future__ import annotations

import gzip
import re
import zlib
from dataclasses import dataclass, field
from functools import lru_cache

# Unrolled: an alternation per character is several times slower on a full PDK.
_STRING = r'"[^"\\]*(?:\\.[^"\\]*)*"'
_COMMENT_OR_STRING = re.compile(rf"({_STRING})|/\*.*?\*/|//[^\n]*", re.DOTALL)
_STRUCTURE = re.compile(rf"{_STRING}|[{{}};]", re.DOTALL)
_GROUP_HEADER = re.compile(rf'([A-Za-z_]\w*)\s*\((?:{_STRING}|[^()"])*\)\s*$')
_VALUE = rf"\s*:\s*({_STRING}|[^;{{}}\n]+)[ \t]*;?"
_CONDITION = re.compile(rf"\b(clear|preset){_VALUE}")
_LATCH_INPUT = re.compile(rf"\b(clear|preset|data_in){_VALUE}")
_SIMULTANEOUS = re.compile(rf"\bclear_preset_var([12]){_VALUE}")
#: The groups inside a cell that a functional import reads. Timing and power
#: tables, and ``test_cell``'s own flip-flop, are left out of the result.
_FUNCTIONAL_GROUPS = frozenset({"pin", "bus", "bundle", "type", "ff", "latch"})
_OPPOSITE = {"L": "H", "H": "L"}


class LibertyModelError(ValueError):
    """A Liberty file that cannot be read, or a cell that cannot be modelled."""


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
    """The names between the parentheses of ``group``'s header."""
    header = text[group.start : group.body]
    inside = header[header.find("(") + 1 : header.rfind(")")]
    return [name.strip().strip('"') for name in inside.split(",")]


def _expression(value: str) -> str:
    """An attribute value as a bare boolean expression."""
    return value.strip().strip('"').replace("\\\n", " ").strip()


def _is_gated_ff(text: str, group: _Group) -> bool:
    """Whether Yosys gates this group's ``clear`` and ``preset`` together."""
    if group.name != "ff":
        return False
    body = text[group.body : group.end]
    return bool(_SIMULTANEOUS.search(body)) and {
        match[1] for match in _CONDITION.finditer(body)
    } == {"clear", "preset"}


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


def _faithful_latch(text: str, cell: str, group: _Group) -> str | None:
    """The replacement for a ``latch`` group Yosys would mis-import, or ``None``
    when its own reading (``preset`` wins, ``IQN`` is ``~IQ``) is right."""
    if group.name != "latch":
        return None
    body = text[group.body : group.end]
    found = {match[1]: _expression(match[2]) for match in _LATCH_INPUT.finditer(body)}
    declared = {
        match[1]: _expression(match[2]).upper()
        for match in _SIMULTANEOUS.finditer(body)
    }
    states = _arguments(text, group)
    if not declared or not {"clear", "preset"} <= found.keys() or len(states) != 2:
        return None
    unsupported = sorted({"N", "T"} & set(declared.values()))
    if unsupported:
        raise LibertyModelError(
            f"latch cell '{cell}' declares clear_preset_var '{unsupported[0]}' "
            "(no change or toggle while clear and preset both assert), which is "
            "not supported; remove the cell from this Liberty file"
        )
    # 'X' and an undeclared variable are unconstrained. One declared level
    # alone leaves the other variable as its inverse.
    first, second = (
        value if value in _OPPOSITE else None
        for value in (declared.get("1"), declared.get("2"))
    )
    level = first or _OPPOSITE.get(second or "")
    inverse_level = second or _OPPOSITE.get(first or "")
    if level is None or inverse_level is None:
        return None
    clear, preset = found["clear"], found["preset"]
    state, other = states
    if level != inverse_level:
        if level == "H":
            return None
        return _latch_group(f"{state}, {other}", body, _exclusive(clear, preset, level))
    # The second state is set by `clear` and cleared by `preset`.
    inverse = _exclusive(preset, clear, inverse_level)
    if "data_in" in found:
        inverse["data_in"] = f"!({found['data_in']})"
    return "\n".join(
        (
            _latch_group(
                f"{state}, klt_spare_{state}",
                body,
                _exclusive(clear, preset, level),
            ),
            _latch_group(f"{other}, klt_spare_{other}", body, inverse),
        )
    )


def _needs_rewrite(text: str, cell: _Group) -> bool:
    name = _arguments(text, cell)[0]
    return any(
        _is_gated_ff(text, child) or _faithful_latch(text, name, child) is not None
        for child in cell.children
    )


def _functional_text(text: str, group: _Group, cell: str) -> str:
    """``group`` without the groups a functional import ignores, each mis-read
    flip-flop or latch of cell ``cell`` rewritten."""
    latch = _faithful_latch(text, cell, group)
    if latch is not None:
        return latch
    parts = []
    cursor = group.start
    for child in group.children:
        parts.append(text[cursor : child.start])
        if child.name in _FUNCTIONAL_GROUPS:
            parts.append(_functional_text(text, child, cell))
        cursor = child.end
    parts.append(text[cursor : group.end])
    joined = "".join(parts)
    return _CONDITION.sub(_doubled, joined) if group.name == "ff" else joined


@lru_cache(maxsize=4)
def _rewritten_library(data: bytes) -> str | None:
    """The affected cells of one Liberty file's bytes, as a library of their
    own. Cached: every proof stage writes its own script from the same file."""
    if data.startswith(b"\x1f\x8b"):
        data = gzip.decompress(data)
    if b"clear_preset_var" not in data:
        return None
    # A comment becomes a space; a string is kept, a space after it being inert.
    text = _COMMENT_OR_STRING.sub(r"\1 ", data.decode("utf-8", errors="replace"))
    types: list[_Group] = []
    cells: list[_Group] = []
    for library in _parse_groups(text):
        for group in library.children:
            if group.end < 0:
                continue  # unterminated: the full read reports it
            if group.name == "type":
                types.append(group)
            elif group.name == "cell" and _needs_rewrite(text, group):
                cells.append(group)
    if not cells:
        return None
    body = "\n".join(
        _functional_text(text, group, _arguments(text, group)[0])
        for group in types + cells
    )
    return f"library (klt_faithful) {{\n{body}\n}}"


def faithful_cells(path: str) -> str | None:
    """The cells of Liberty ``path`` which Yosys would mis-import, rewritten, as
    a library of their own; ``None`` when there are none. A missing file is
    ``None`` too: the read of it reports that."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
        return _rewritten_library(data)
    except FileNotFoundError:
        return None
    except (OSError, EOFError, zlib.error) as exc:
        raise LibertyModelError(f"could not read liberty '{path}': {exc}") from exc
    except LibertyModelError as exc:
        raise LibertyModelError(f"liberty '{path}': {exc}") from exc
