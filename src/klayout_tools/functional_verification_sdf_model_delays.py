"""Zero the cell models' own ``specify`` module-path delays for
``options.sdf.entries: "interconnect"`` (issue #11383).

With every ``IOPATH`` entry removed from the SDF, nothing overrides the
placeholder delays a cell library's Verilog models carry in their ``specify``
blocks, and those placeholders are not zero everywhere. sky130's are
``(0:0:0,0:0:0)``, but the gf180mcu timing models give every arc
``(A1 => Z) = (1.0,1.0);`` and declare no `` `timescale ``, so an
interconnect-only run on that library simulated one compile-default unit of
delay per cell arc while its report described a net-delay-only annotation.
Measured live on Icarus 13.0: two such buffers in series with an all-zero
``INTERCONNECT`` switched 2.000 ns after the input, and at the input's own
time once the two placeholders were zeroed.

:func:`zero_model_path_delays` makes the mode mean what it says. Every
``request.sources`` file whose ``specify`` blocks carry a non-zero
module-path delay is rewritten into a build-dir copy with each of those
delays set to ``0``, and ``sources`` comes back with the copies swapped in.
The caller's files and the PDK are never written. Only the right-hand side
of a module-path assignment changes: ``specparam`` declarations, the
``$setup``/``$hold``/... timing checks and everything outside a ``specify``
block are byte-identical, so a copy can differ from its original in path
delay only. Runs without ``options.sdf`` and ``entries: "all"`` never come
here (criterion 3).

The rewrite is all-or-nothing per file and fails open to disclosure rather
than to a guess. A ``specify`` block the pass cannot read whole -- a
``case``-form state-dependent path, a preprocessor conditional inside a
delay operand, a path statement with no assignment -- leaves its file
untouched and that file is reported with the reason, as is a model reached
through `` `include `` whose own path delays are non-zero (the pass rewrites
``request.sources`` entries, not what they include). Those are the
"unannotated model path delays remain in force" cases; an empty
``remaining`` list means no cell arc compiled from ``request.sources`` added
a path delay of its own.

A leaf: it imports only ``_text`` and ``sdf_syntax``.
"""

from __future__ import annotations

import os
import re
from typing import Any, NamedTuple

from ._text import read_text
from .sdf_syntax import delay_is_zero

#: Build-dir subdirectory the rewritten copies go under, one ``<index>``
#: folder per ``sources`` entry -- the ``klt_sdf_renamed_sources`` layout.
_COPY_DIR = "klt_sdf_zeroed_model_delays"

#: Strings and comments, masked to whitespace of the same length so every
#: offset into the mask indexes the original text.
_HDL_LITERAL_RE = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.DOTALL)
_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
_SPECIFY_BLOCK_RE = re.compile(r"\bspecify\b(.*?)\bendspecify\b", re.DOTALL)
_INCLUDE_RE = re.compile(r'`include\s+"([^"]+)"')
_ARROW_RE = re.compile(r"=>|\*>")
_SPECPARAM_RE = re.compile(r"\s*specparam\b")
_IF_RE = re.compile(r"\s*if\s*\(")
#: Specify items that name a module path without assigning it a delay.
_PATH_WITHOUT_DELAY_RE = re.compile(
    r"\s*(?:pulsestyle_onevent|pulsestyle_ondetect|showcancelled|noshowcancelled)\b"
)
#: Compiler directives that change what later lines mean. One inside a delay
#: operand means a conditional splits the statement; removing the operand
#: would unbalance it, so such a block is left alone and disclosed.
_CONTROL_DIRECTIVE_RE = re.compile(
    r"`(?:if(?:n)?def|elsif|else|endif|include|timescale|resetall|define|undef|"
    r"line|pragma|begin_keywords|end_keywords|celldefine|endcelldefine|"
    r"default_nettype|(?:no)?unconnected_drive)\b"
)


class _Rewrite(NamedTuple):
    """What one file's ``specify`` blocks amount to: the text with every
    module-path delay zeroed (``None`` when there is nothing to zero or the
    file cannot be rewritten whole), how many delays that set to zero,
    whether a non-zero model path delay stays in force, and why the file was
    left untouched when it was."""

    text: str | None
    zeroed: int
    remains: bool
    reason: str | None


def _mask(text: str) -> str:
    return _HDL_LITERAL_RE.sub(lambda match: re.sub(r"[^\n]", " ", match[0]), text)


def _after_condition(statement: str) -> int:
    """Just past an optional leading ``if ( ... )`` in ``statement``."""
    opening = _IF_RE.match(statement)
    if opening is None:
        return 0
    depth = 0
    for index in range(opening.end() - 1, len(statement)):
        char = statement[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index + 1
    return len(statement)


def _path_statement(
    masked: str, start: int, end: int
) -> tuple[tuple[int, int] | None, bool, str | None]:
    """``(operand span, carries a delay, why it cannot be read)`` for the
    ``specify`` statement ``masked[start:end]``, the text up to its ``;``.

    The span is the delay operand to replace with ``0``; it is ``None`` for
    a statement that carries nothing to zero (a timing check, a
    ``specparam``, a path already at zero, a pulse-style item) and for one
    the pass cannot read, which instead names why. ``carries`` is whether a
    non-zero delay of the statement's own could reach the simulator.
    """
    body = masked[start:end]
    if re.search(r"\bcase\b", body):
        return None, bool(_ARROW_RE.search(body)), "case-form state-dependent path"
    depth = 0
    assign = None
    for index in range(start, end):
        char = masked[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "=" and depth == 0 and masked[index + 1 : index + 2] != ">":
            assign = index
            break
    lhs_end = len(body) if assign is None else assign - start
    arrow = _ARROW_RE.search(body, 0, lhs_end) is not None
    if assign is None:
        if not arrow:
            return None, False, None
        if _PATH_WITHOUT_DELAY_RE.match(body[_after_condition(body) :]):
            return None, False, None
        return None, True, "module path with no delay assignment"
    if not arrow:
        if _SPECPARAM_RE.match(body):
            return None, False, None
        return None, False, "assignment to something other than a module path"
    operand = body[assign - start + 1 :]
    if _CONTROL_DIRECTIVE_RE.search(operand):
        return None, True, "preprocessor conditional inside a path delay"
    if delay_is_zero(operand):
        return None, False, None
    return (assign + 1, end), True, None


def _specify_block(
    masked: str, start: int, end: int
) -> tuple[list[tuple[int, int]], bool, str | None]:
    """``(operand spans, carries a delay, why it cannot be read)`` over the
    ``specify`` block body ``masked[start:end]``, statement by statement."""
    spans: list[tuple[int, int]] = []
    carries = False
    reason = None
    statement_start = start
    depth = 0
    for index in range(start, end + 1):
        char = masked[index] if index < end else ";"
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == ";" and depth == 0:
            span, statement_carries, problem = _path_statement(
                masked, statement_start, index
            )
            if span is not None:
                spans.append(span)
            carries = carries or statement_carries
            reason = reason or problem
            statement_start = index + 1
    return spans, carries, reason


def rewrite_model_path_delays(text: str) -> _Rewrite:
    """What :func:`zero_model_path_delays` does with one file's ``text``:
    every module-path delay inside its ``specify`` blocks replaced by ``0``,
    with nothing else changed."""
    masked = _mask(text)
    blocks = [
        _specify_block(masked, block.start(1), block.end(1))
        for block in _SPECIFY_BLOCK_RE.finditer(masked)
    ]
    spans = [span for block_spans, _, _ in blocks for span in block_spans]
    reason = next((why for _, _, why in blocks if why is not None), None)
    if reason is not None:
        return _Rewrite(None, 0, any(carries for _, carries, _ in blocks), reason)
    if not spans:
        return _Rewrite(None, 0, False, None)
    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        parts += [text[cursor:start], " 0"]
        cursor = end
    parts.append(text[cursor:])
    return _Rewrite("".join(parts), len(spans), False, None)


def _resolve_include(name: str, include_dirs: list[str]) -> str | None:
    """The file an `` `include "name" `` names, searched the way Icarus
    searches a relative name -- through the ``-I`` directories, never the
    including file's own directory (measured on Icarus 13.0) -- with an
    absolute name taken as written; ``None`` when none holds it."""
    if os.path.isabs(name):
        return name if os.path.isfile(name) else None
    for directory in include_dirs:
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate):
            return candidate
    return None


def _keeps_path_delays(text: str) -> bool:
    """Whether compiling ``text`` as it stands applies a module-path delay
    of its own: one the pass would have zeroed, or one it cannot read."""
    rewrite = rewrite_model_path_delays(text)
    return rewrite.text is not None or rewrite.remains


def _remaining(path: str, reason: str) -> dict[str, Any]:
    """One ``remaining`` entry before its path becomes an envelope. The
    file name is kept beside it: a model outside the report's repo has a
    ``null`` envelope path, and the reason is useless without knowing
    which file it is about."""
    return {"path": path, "name": os.path.basename(path), "reason": reason}


def _disclose_included_models(
    path: str,
    text: str | None,
    include_dirs: list[str],
    seen: set[str],
    remaining: list[dict[str, Any]],
) -> None:
    """Report every model reached from ``path`` through `` `include `` whose
    own non-zero module-path delays stay in force. The pass rewrites
    ``request.sources`` entries only, and Icarus resolves a copy's include
    through the same ``-I`` directories as the original's, so an included
    model compiles from its own file whatever the including file became."""
    real = os.path.realpath(path)
    if real in seen or text is None:
        return
    seen.add(real)
    for name in _INCLUDE_RE.findall(_COMMENT_RE.sub(" ", text)):
        included = _resolve_include(name, include_dirs)
        if included is None:
            continue
        inner = read_text(included)
        if inner is not None and _keeps_path_delays(inner):
            remaining.append(_remaining(included, "reached through `include`"))
        _disclose_included_models(included, inner, include_dirs, seen, remaining)


def zero_model_path_delays(
    sources: list[str], output_dir: str, include_dirs: list[str]
) -> tuple[list[str], dict[str, Any]]:
    """``(sources, report)`` for an ``entries: "interconnect"`` build.

    Each readable ``sources`` entry whose ``specify`` blocks carry a
    non-zero module-path delay is swapped for a build-dir copy with those
    delays set to zero (``<output_dir>/klt_sdf_zeroed_model_delays/<index>/
    <basename>``); every other entry keeps its path. ``report`` is the
    ``environment.sdf.model_path_delays`` content before its paths become
    envelopes: ``zeroed_path_delays`` and ``zeroed_sources`` count what was
    rewritten, and ``remaining`` lists ``{path, name, reason}`` for every
    file whose own non-zero path delays the simulator still applies.
    """
    rewritten: list[str] = []
    remaining: list[dict[str, Any]] = []
    zeroed = sources_zeroed = 0
    for index, source in enumerate(sources):
        text = read_text(source)
        rewrite = (
            _Rewrite(None, 0, False, None)
            if text is None
            else rewrite_model_path_delays(text)
        )
        if rewrite.text is not None:
            copy_dir = os.path.join(output_dir, _COPY_DIR, str(index))
            os.makedirs(copy_dir, exist_ok=True)
            copy_path = os.path.join(copy_dir, os.path.basename(source))
            with open(copy_path, "w", encoding="utf-8") as handle:
                handle.write(rewrite.text)
            rewritten.append(copy_path)
            zeroed += rewrite.zeroed
            sources_zeroed += 1
        else:
            rewritten.append(source)
            if rewrite.remains:
                assert rewrite.reason is not None
                remaining.append(_remaining(source, rewrite.reason))
    seen: set[str] = set()
    for source in sources:
        _disclose_included_models(
            source, read_text(source), include_dirs, seen, remaining
        )
    return rewritten, {
        "zeroed_path_delays": zeroed,
        "zeroed_sources": sources_zeroed,
        "remaining": remaining,
    }
