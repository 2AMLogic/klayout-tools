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


# `.each { |f| load f }` or its `do ... end` spelling.
_EACH_LOAD = (
    r"\s*\.\s*each\s*(?:\{|do\b)\s*\|\s*(?P<item>\w+)\s*\|\s*"
    r"(?P<verb>load|require)\b[ \t]*\(?[ \t]*(?P=item)\b[ \t]*\)?\s*(?:\}|end\b)"
)
# Code run from text or by name, which may declare or load anything.
_DYNAMIC_CODE_RE = re.compile(
    r"(?<![\w:$@])(?:eval|instance_eval|class_eval|module_eval|autoload)\b(?![?!:])"
    r"|(?<!:):(?:load|require|require_relative|eval)\b"
)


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
    accounted = _glob_loads(code)
    if _DYNAMIC_CODE_RE.search(masked):
        ruby.append(None)
    if any(
        _gated_glob(masked, match.start()) for match in _RUBY_DIR_GLOB_RE.finditer(code)
    ):
        globbed.append(None)
    for match in _LOAD_CALL_RE.finditer(masked):
        verb, argument = match["verb"], match["argument"]
        if argument not in ("'", '"'):
            # A computed name is known only as a followed glob's own match.
            if match.start("verb") not in accounted:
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


def _glob_loads(code: str) -> set[int]:
    """Where a ``load``/``require`` takes the block variable of the ``each``
    over a ``Dir`` glob, the block holding nothing else."""
    found: set[int] = set()
    for glob in _RUBY_DIR_GLOB_RE.finditer(code):
        var = glob["var"]
        if var:
            name = rf"(?<![\w.:$@]){re.escape(var)}\b"
            # The variable must hold the glob alone: assigned it and iterated.
            rest = code[glob.end() :]
            alone = (
                not rest.split("\n", 1)[0].strip()
                # A leading dot on a later line continues the assignment.
                and not rest.lstrip().startswith((".", "&."))
                and len(re.findall(name, strings_masked(code))) == 2
            )
            receiver = re.compile(name + _EACH_LOAD)
            matches = list(receiver.finditer(code)) if alone else []
        else:
            direct = re.compile(_EACH_LOAD).match(code, glob.end())
            matches = [direct] if direct else []
        found.update(match.start("verb") for match in matches)
    return found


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


def own_statement(masked: str, start: int) -> bool:
    """Whether the call at ``masked[start:]`` is a statement of its own: it
    starts its line, continues no statement before it, and nothing follows it
    on the line but a comment -- so no modifier may keep it from running."""
    line_start = masked.rfind("\n", 0, start) + 1
    if (
        masked[line_start:start].strip()
        or _OPEN_STATEMENT_RE.search(masked[:line_start]) is not None
    ):
        return False
    depth, close = 0, len(masked)
    for at in range(masked.find("(", start), len(masked)):
        depth += {"(": 1, ")": -1}.get(masked[at], 0)
        if depth == 0:
            close = at
            break
    tail = masked[close + 1 :].split("\n", 1)[0]
    return re.fullmatch(r"[ \t]*(?:;.*)?", tail) is not None


def open_blocks(before: str) -> list[tuple[int, str]]:
    """The blocks still open at the end of ``before`` (a prefix of a masked
    deck), outermost first, each as ``(offset of its opener, its keyword)``."""
    opened: list[tuple[int, str]] = []
    for match in _BLOCK_RE.finditer(_LOOP_DO_RE.sub(r"\1  ", before)):
        if match["open"] is not None:
            opened.append((match.start(), match["open"].strip()))
        elif opened:
            opened.pop()
    return opened


def enclosing(masked: str, start: int) -> list[tuple[int, str]] | None:
    """:func:`open_blocks` around the call at ``masked[start:]``, or ``None``
    when it is not a statement of its own (:func:`own_statement`)."""
    if not own_statement(masked, start):
        return None
    return open_blocks(masked[:start])


def runs_plainly(masked: str, start: int, *, cases: int = 0) -> bool:
    """Whether the call at ``masked[start:]`` is a statement of its own, with no
    modifier, in no block but ``cases`` enclosing ``case`` ones."""
    stack = enclosing(masked, start)
    return stack is not None and [kind for _, kind in stack] == ["case"] * cases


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
