"""The include closure of an LVS runset as KLayout would execute it (#10314).

:func:`klayout_tools.drc_deck_includes._deck_script_files` is a best-effort
scan: it also follows a commented-out ``require_relative`` and drops a file it
cannot find or read. Neither is safe under the option check, which turns "the
deck declares this class only there" into a verdict. So this walk follows the
include directives that run whenever their file does, and says whether every
one was read. Ruby conditions are not evaluated: a load inside a block or
behind a modifier may or may not happen, so the closure is then incomplete.
"""

from __future__ import annotations

import os
import re

from .drc_deck_includes import (
    _DECK_SCAN_MAX_FILES,
    _KLAYOUT_INCLUDE_RE,
    _RUBY_DIR_GLOB_RE,
    _klayout_include_path,
    _resolve_include,
    _ruby_dir_glob_targets,
)
from .pdk_option_ruby import ruby_code, strings_masked, without_block_comments

# A `require`/`require_relative`/`load` call and how its argument starts.
_LOAD_CALL_RE = re.compile(
    r"(?<![\w.:$@])(?:Kernel\.)?(?P<verb>require_relative|require|load)\b"
    r"""[ \t]*\(?[ \t]*(?P<argument>['"]|(?!(?:if|unless|and|or|do|then|end)\b)"""
    r"[A-Za-z_]\w*)?"
)
# The words and braces that open and close a Ruby block. A modifier
# (`x if y`) opens none, so a conditional counts where a statement starts.
_BLOCK_RE = re.compile(
    r"(?P<open>(?:^|(?<=[;=(|&{]))[ \t]*"
    r"(?:if|unless|case|begin|def|class|module|while|until|for)\b(?![?!:])"
    r"|(?<![\w.:$@])do\b(?![?!:])|\{)"
    r"|(?P<close>(?<![\w.:$@])end\b(?![?!:])|\})",
    re.M,
)
# The `do` of a `while x do` opens no second block.
_LOOP_DO_RE = re.compile(r"^([ \t]*(?:while|until|for)\b[^\n;]*?)\bdo\b", re.M)
# Code that carries on into the next line, which may then not run.
# A `?`/`:` there is a ternary's only after a space (`x.nil?` ends a statement).
_OPEN_STATEMENT_RE = re.compile(r"(?:&&|\|\||[\\,=(]|\s[?:]|\b(?:and|or|not))\s*\Z")
# A guard on the line of a glob, or a modifier on any later block.
_GUARD_RE = re.compile(r"\b(?:if|unless|while|until|and|or)\b|&&|\|\|| \? ")
_BLOCK_MODIFIER_RE = re.compile(r"(?:\}|\bend)\)?[ \t]*(?:if|unless|while|until)\b")
# A plain `require` of such a name is a file of the deck, not a library.
_PATH_LIKE_RE = re.compile(r"^(?:\.{1,2}/|/)|\.(?:rb|lvs|drc)$")


def runset_closure(deck_file: str) -> tuple[list[tuple[str, str]], bool]:
    """``(files, complete)`` for ``deck_file`` and what it includes,
    breadth-first: ``files`` is ``(absolute path, executable Ruby text)`` for
    each file read; ``complete`` is ``False`` when an active include names a
    file that is missing, unreadable, computed or past the scan bound."""
    files: list[tuple[str, str]] = []
    complete = True
    seen: set[str] = set()
    pending = [os.path.abspath(deck_file)]
    while pending:
        current = pending.pop(0)
        if current in seen:
            continue
        if len(seen) >= _DECK_SCAN_MAX_FILES:
            return files, False
        seen.add(current)
        try:
            with open(current, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError):
            complete = False
            continue
        code = ruby_code(text)
        targets = _includes(text, code, os.path.dirname(current))
        complete = complete and None not in targets
        pending.extend(target for target in targets if target is not None)
        files.append((current, code))
    return files, complete


def _includes(text: str, code: str, base: str) -> list[str | None]:
    """The files one deck file includes, ``None`` for each that was not found.

    KLayout splices ``# %include`` lines -- comments to Ruby -- before the
    interpreter runs, so those are read from ``text``; Ruby's own forms only
    from ``code``, outside comments and string literals.
    """
    spliced = without_block_comments(text)
    targets = [
        _resolve_include(_klayout_include_path(match["path"]), base, ("",))
        # The splice lands where the comment is, inside any block open there.
        if _depth(strings_masked(ruby_code(spliced[: match.start()]))) == 0
        else None
        for match in _KLAYOUT_INCLUDE_RE.finditer(spliced)
    ]
    globbed: list[str | None] = list(_ruby_dir_glob_targets(code, base))
    ruby: list[str | None] = []
    masked = strings_masked(code)
    if any(
        _gated_glob(masked, match.start()) for match in _RUBY_DIR_GLOB_RE.finditer(code)
    ):
        globbed.append(None)
    for match in _LOAD_CALL_RE.finditer(masked):
        verb, argument = match["verb"], match["argument"]
        if argument not in ("'", '"'):
            # `load path` is how a followed glob's matches are read; any other
            # non-literal argument names a file not known here.
            computed = argument in ("File", "__dir__") or (argument and not globbed)
            if computed or verb == "require_relative":
                ruby.append(None)
            continue
        start = match.end()
        end = masked.find(argument, start)
        raw = code[start:end] if end >= 0 else ""
        if "#{" in raw:
            ruby.append(None)
            continue
        found = _resolve_include(raw, base, ("", ".rb"))
        if found is not None or verb != "require" or _PATH_LIKE_RE.search(raw):
            paren = "(" in match[0]
            runs = _unconditional(masked, match.start(), end + 1, paren=paren)
            ruby.append(found if runs else None)
    if not globbed and _RUBY_DIR_GLOB_RE.search(code):
        globbed = [None]
    return [*ruby, *targets, *globbed]


def _depth(masked: str) -> int:
    """How many blocks are still open at the end of ``masked``."""
    depth = 0
    for match in _BLOCK_RE.finditer(_LOOP_DO_RE.sub(r"\1  ", masked)):
        depth += 1 if match["open"] is not None else -1
    return depth


def _unconditional(masked: str, start: int, end: int, *, paren: bool) -> bool:
    """Whether the load at ``masked[start:end]`` runs whenever its file does: a
    statement of its own, with no modifier, outside every block."""
    line_start = masked.rfind("\n", 0, start) + 1
    tail = masked[end:].split("\n", 1)[0]
    closing = r"[ \t]*\)" if paren else ""
    return (
        not masked[line_start:start].strip()
        and re.fullmatch(closing + r"[ \t]*(?:;.*)?", tail) is not None
        and _OPEN_STATEMENT_RE.search(masked[:line_start]) is None
        and _depth(masked[:start]) == 0
    )


def _gated_glob(masked: str, start: int) -> bool:
    """Whether the ``Dir`` glob at ``start`` may be skipped."""
    line_start = masked.rfind("\n", 0, start) + 1
    line = masked[line_start:].split("\n", 1)[0]
    return (
        _GUARD_RE.search(line) is not None
        or _BLOCK_MODIFIER_RE.search(masked, start) is not None
        or _OPEN_STATEMENT_RE.search(masked[:line_start]) is not None
        or _depth(masked[:start]) != 0
    )
