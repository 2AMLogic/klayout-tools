"""The include closure of an LVS runset as KLayout would execute it (#10314).

:func:`klayout_tools.drc_deck_includes._deck_script_files` is a best-effort
scan: it also follows a commented-out ``require_relative`` and drops a file it
cannot find or read. Neither is safe under the option check, which turns "the
deck declares this class only there" into a verdict. So this walk follows the
*active* include directives and says whether every one of them was read.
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
    targets = [
        _resolve_include(_klayout_include_path(match["path"]), base, ("",))
        for match in _KLAYOUT_INCLUDE_RE.finditer(without_block_comments(text))
    ]
    globbed: list[str | None] = list(_ruby_dir_glob_targets(code, base))
    ruby: list[str | None] = []
    masked = strings_masked(code)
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
            ruby.append(found)
    if not globbed and _RUBY_DIR_GLOB_RE.search(code):
        globbed = [None]
    return [*ruby, *targets, *globbed]
