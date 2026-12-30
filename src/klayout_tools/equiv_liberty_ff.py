"""Faithful flip-flop imports from Liberty for ``klt equiv`` (issue #12114).

Yosys ``read_liberty`` (0.67) applies ``clear_preset_var1``/``var2`` by gating
``clear`` and ``preset`` against each other, but it first strips a top-level
inversion from each condition and then gates the bare, active-low nets as if
they were active-high. A flop written ``clear : "!RN"; preset : "!SN"`` (the
usual standard-cell form) is then set or cleared with both controls released,
on both sides of a proof and in its counterexample replay.

Writing a condition ``E`` as ``(E) & (E)`` keeps its meaning and leaves Yosys no
top-level inversion to strip, so the gating applies to the conditions
themselves. That stays correct on a Yosys that handles the polarity.

Only the simultaneous values ``L`` and ``H`` are modelled. Yosys refuses
``N`` and ``T`` itself but reads ``X`` as "clear wins", so a cell declaring
``X`` becomes a stub which fails elaboration, naming the cell and the Liberty
file, where a design uses it.

The Liberty file is not edited. :func:`liberty_logic_reads` has the script
read the affected cells alone, rewritten, from a here-document first; the
file's own definitions of them are then ignored.
"""

from __future__ import annotations

import gzip
import re
import zlib
from dataclasses import dataclass, field
from functools import lru_cache

from .equiv_errors import EquivError

#: Closes the here-document. Yosys script lines after it are commands, ``!``
#: shell escapes included, so it must never occur inside the Liberty text.
_HEREDOC_END = "KLT_LIBERTY_EOT"

# Unrolled: an alternation per character is several times slower on a full PDK.
_STRING = r'"[^"\\]*(?:\\.[^"\\]*)*"'
#: A backslash at the end of a line, which Yosys's lexer skips altogether.
_CONTINUATION = r"\\\r?\n"
_COMMENT_OR_STRING = re.compile(
    rf"({_STRING})|/\*.*?\*/|//[^\n]*|{_CONTINUATION}", re.DOTALL
)
_STRUCTURE = re.compile(rf"{_STRING}|[{{}};]", re.DOTALL)
_GROUP_HEADER = re.compile(rf'([A-Za-z_]\w*)\s*\((?:{_STRING}|[^()"])*\)\s*$')
_CONDITION = re.compile(rf"\b(clear|preset)\s*:\s*({_STRING}|[^;{{}}\n]+)[ \t]*;?")
_SIMULTANEOUS = re.compile(r'\bclear_preset_var[12]\s*:\s*"?\s*([^\s";{}]*)')
_GROUP_ARGUMENT = re.compile(r"\(([^()]*)\)")
_DIRECTION = re.compile(r'\bdirection\s*:\s*"?(input|output|inout|internal)\b')
#: The groups inside a cell that a functional import reads. Timing and power
#: tables, and ``test_cell``'s own flip-flop, are left out of the script.
_FUNCTIONAL_GROUPS = frozenset({"pin", "bus", "bundle", "type", "ff", "latch"})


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


def _is_gated_ff(text: str, group: _Group) -> bool:
    """Whether Yosys gates this group's ``clear`` and ``preset`` together."""
    if group.name != "ff":
        return False
    body = text[group.body : group.end]
    return bool(_SIMULTANEOUS.search(body)) and {
        match[1] for match in _CONDITION.finditer(body)
    } == {"clear", "preset"}


def _doubled(match: re.Match[str]) -> str:
    condition = re.sub(_CONTINUATION, " ", match[2].strip().strip('"')).strip()
    return f'{match[1]} : "({condition}) & ({condition})";'


def _functional_text(text: str, group: _Group) -> str:
    """``group`` without the groups a functional import ignores, each flip-flop
    condition rewritten."""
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


def _unsupported_values(text: str, cell: _Group) -> str:
    """The simultaneous values of ``cell``'s gated flip-flops that are not
    modelled, comma-separated."""
    values = {
        value
        for child in cell.children
        if _is_gated_ff(text, child)
        for value in _SIMULTANEOUS.findall(text, child.body, child.end)
    }
    return ",".join(sorted(values - {"L", "H"}))


def _arguments(text: str, group: _Group) -> list[str]:
    """The names in ``group``'s parentheses."""
    match = _GROUP_ARGUMENT.search(text, group.start, group.body)
    names = match[1].split(",") if match else []
    return [name.strip().strip('"') for name in names if name.strip().strip('"')]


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
    """A used-only-to-be-refused cell: its name, values and ports."""

    name: str
    values: str
    ports: tuple[tuple[str, str], ...]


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
    unsupported: list[_Unsupported] = []
    for library in _parse_groups(text):
        for group in library.children:
            if group.end < 0:
                continue  # unterminated: the full read reports it
            if group.name == "type":
                types.append(group)
            elif group.name == "cell" and any(
                _is_gated_ff(text, child) for child in group.children
            ):
                values = _unsupported_values(text, group)
                names = _arguments(text, group)
                if values and names:
                    ports = tuple(_ports(text, group))
                    unsupported.append(_Unsupported(names[0], values, ports))
                else:
                    cells.append(group)
    if not cells:
        return None, tuple(unsupported)
    body = "\n".join(_functional_text(text, group) for group in types + cells)
    return f"library (klt_faithful_ff) {{\n{body}\n}}", tuple(unsupported)


def _unsupported_stubs(cells: tuple[_Unsupported, ...], path: str) -> str:
    """RTLIL for modules that instantiate a module nothing defines, so that
    ``hierarchy -check`` rejects a design which uses one and ignores the rest.
    The missing module's name is the diagnostic Yosys prints."""

    def token(text: str) -> str:
        return "\\" + re.sub(r"\s", "_", text)

    lines = []
    for cell in cells:
        reason = (
            f"klt_unsupported_liberty_ff:cell={cell.name}:"
            f"clear_preset_var={cell.values}:only_L_and_H_are_modelled:liberty={path}"
        )
        lines.append(f"module {token(cell.name)}")
        lines += [
            f"  wire {direction} {index} {token(name)}"
            for index, (direction, name) in enumerate(cell.ports, start=1)
        ]
        lines += [f"  cell {token(reason)} \\u", "  end", "end"]
    return "\n".join(lines)


def _heredoc(text: str, path: str) -> str:
    """``text``, from Liberty ``path``, as a here-document argument."""
    if _HEREDOC_END in text:
        raise EquivError(
            f"liberty '{path}' contains '{_HEREDOC_END}', which is reserved "
            "for the generated yosys script"
        )
    return f"<<{_HEREDOC_END}\n{text}\n{_HEREDOC_END}"


def _faithful_ff_reads(path: str, flags: str, ignore_redef: bool) -> list[str]:
    """The reads defining the flip-flop cells of Liberty ``path`` which Yosys
    would mis-import, ahead of the file itself. A missing file has none: the
    read of it reports that."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
        library, unsupported = _rewritten_library(data)
    except FileNotFoundError:
        return []
    except (OSError, EOFError, zlib.error) as exc:
        raise EquivError(f"could not read liberty '{path}': {exc}") from exc
    reads = []
    if library is not None:
        reads.append(f"read_liberty {flags} {_heredoc(library, path)}")
    if unsupported:
        stubs = _heredoc(_unsupported_stubs(unsupported, path), path)
        keep = "-nooverwrite " if ignore_redef else ""
        reads.append(f"read_rtlil {keep}{stubs}")
    return reads


def liberty_logic_reads(
    path: str, target: str, *, ignore_redef: bool = False
) -> list[str]:
    """The commands that load the logic of Liberty ``path``, which the script
    spells ``target``. ``ignore_redef`` keeps modules already defined."""
    flags = "-ignore_miss_func" + (" -ignore_redef" if ignore_redef else "")
    reads = _faithful_ff_reads(path, flags, ignore_redef)
    if not reads:
        return [f"read_liberty {flags} {target}"]
    return [*reads, f"read_liberty -ignore_miss_func -ignore_redef {target}"]
