"""ngspice's sourcepath and per-card fallbacks for design files."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from functools import lru_cache

_BREAKS = re.compile(r"[ \t,;&<>]")
_BRACKETS = ("(", ")", "[", "]")
_SPECIAL = re.compile(r"""[ \t,;&<>'"{\\\n\x16\x1b]""")
# A relative word that can name something outside the corner directory.
_ESCAPING_WORD = re.compile(r"~|(?:\./+)*\.\.(?:/|$)")


class _UnsupportedDirectory(ValueError):
    pass


def as_written(path: str) -> str:
    """Absolute ``path``, normalised only where that keeps its sourcepath words.

    ngspice splits the directory of the path it opened, so ``b b/../a`` adds
    the words of ``b b`` and never ``a``.
    """
    absolute = path if os.path.isabs(path) else os.path.join(os.getcwd(), path)
    directory = os.path.dirname(absolute)
    normalized = os.path.abspath(absolute)
    if ".." in directory.split(os.sep) and (
        _SPECIAL.search(directory)
        or os.path.realpath(absolute) != os.path.realpath(normalized)
    ):
        return absolute
    return normalized


def _split_words(directory: str) -> list[str]:
    """cp_lexer's words. ``,`` and ``;`` do not break inside brackets, and a
    ``,`` with no word before it is literal."""
    words = [""]
    depth = 0
    for char in directory:
        depth += (char in "([") - (char in ")]")
        literal = char in ",;" and depth > 0 or char == "," and not words[-1]
        if literal or not _BREAKS.match(char):
            words[-1] += char
        elif words[-1]:
            words.append("")
    return words


@lru_cache(maxsize=512)
def _sourcepath_words(directory: str) -> tuple[str, ...]:
    """Absolute words contributed by cp_doglob(cp_lexer(directory)).

    Ordinary relative words name entries inside the klt-owned corner working
    directory, which holds no design inputs. Never test them in the submitter's
    working directory. Refuse syntax requiring more of the ngspice interpreter.
    """
    if not _SPECIAL.search(directory):
        return (directory,)
    if re.search(r"""["`\n\x16\x1b]""", directory):
        raise _UnsupportedDirectory(directory)
    if _BREAKS.search(directory):
        if re.search(r"""[`'{}\\$]""", directory):
            raise _UnsupportedDirectory(directory)
        words = _split_words(directory)
        # With a word that is only a bracket, ngspice reads the list differently.
        if any(word in _BRACKETS or _ESCAPING_WORD.match(word) for word in words):
            raise _UnsupportedDirectory(directory)
        return tuple(word for word in words if os.path.isabs(word))
    if "{" in directory:
        if "}" in directory or "'" in directory or "\\" in directory:
            raise _UnsupportedDirectory(directory)
        return ()  # unmatched brace: ngspice adds no words
    if directory.endswith("\\") or ("\\" in directory and "'" in directory):
        raise _UnsupportedDirectory(directory)
    return (re.sub(r"\\(.)", r"\1", directory).replace("'", ""),)


def model_target(
    target: str, directories: Iterable[str], origin: str, last_include: str | None
) -> str:
    """Search sourcepath words, the carrier, then the most recent include.
    Only inline include cards have the last fallback. Return the carrier's
    candidate for the caller's missing-file diagnostic when none exists."""
    expanded = os.path.expanduser(os.path.expandvars(target))
    if os.path.isabs(expanded):
        return as_written(expanded)
    for directory in directories:
        for word in _sourcepath_words(directory):
            candidate = os.path.join(word, expanded)
            if os.path.isfile(candidate):
                return as_written(candidate)
    own = os.path.join(os.path.dirname(origin), expanded)
    if last_include is not None and not os.path.isfile(own):
        # ngspice stores the last include directory in a 512-byte buffer.
        directory = os.fsdecode(os.fsencode(os.path.dirname(last_include))[:511])
        recent = os.path.join(directory, expanded)
        if os.path.isfile(recent):
            return as_written(recent)
    return as_written(own)
