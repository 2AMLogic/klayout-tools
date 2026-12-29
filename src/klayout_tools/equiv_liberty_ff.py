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
_COMMENT_OR_STRING = re.compile(rf"({_STRING})|/\*.*?\*/|//[^\n]*", re.DOTALL)
_STRUCTURE = re.compile(rf"{_STRING}|[{{}};]", re.DOTALL)
_GROUP_HEADER = re.compile(rf'([A-Za-z_]\w*)\s*\((?:{_STRING}|[^()"])*\)\s*$')
_CONDITION = re.compile(rf"\b(clear|preset)\s*:\s*({_STRING}|[^;{{}}\n]+)[ \t]*;?")
_SIMULTANEOUS = re.compile(r"\bclear_preset_var[12]\s*:")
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
    condition = match[2].strip().strip('"').replace("\\\n", " ").strip()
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
            elif group.name == "cell" and any(
                _is_gated_ff(text, child) for child in group.children
            ):
                cells.append(group)
    if not cells:
        return None
    body = "\n".join(_functional_text(text, group) for group in types + cells)
    return f"library (klt_faithful_ff) {{\n{body}\n}}"


def _faithful_ff_heredoc(path: str) -> str | None:
    """The here-document argument defining the flip-flop cells of Liberty
    ``path`` which Yosys would mis-import, or ``None`` when it has none. A
    missing file is ``None`` too: the read of it reports that."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
        library = _rewritten_library(data)
    except FileNotFoundError:
        return None
    except (OSError, EOFError, zlib.error) as exc:
        raise EquivError(f"could not read liberty '{path}': {exc}") from exc
    if library is None:
        return None
    if _HEREDOC_END in library:
        raise EquivError(
            f"liberty '{path}' contains '{_HEREDOC_END}', which is reserved "
            "for the generated yosys script"
        )
    return f"<<{_HEREDOC_END}\n{library}\n{_HEREDOC_END}"


def liberty_logic_reads(
    path: str, target: str, *, ignore_redef: bool = False
) -> list[str]:
    """The ``read_liberty`` commands that load the logic of Liberty ``path``,
    which the script spells ``target``. ``ignore_redef`` keeps modules already
    defined."""
    flags = "-ignore_miss_func" + (" -ignore_redef" if ignore_redef else "")
    heredoc = _faithful_ff_heredoc(path)
    if heredoc is None:
        return [f"read_liberty {flags} {target}"]
    return [
        f"read_liberty {flags} {heredoc}",
        f"read_liberty -ignore_miss_func -ignore_redef {target}",
    ]
