"""Collect the absolute input file paths needed by the OpenROAD Docker wrapper.

Generated Tcl names host files using :func:`~klayout_tools._tcl.tcl_literal`.
The wrapper binds each uncovered regular file at that path, read-only. It also
needs the path at each symlink hop in case an existing mount contains a link
whose target lies outside that mount.

``read_db`` uses a checkpoint in the writable output directory, so a
``read_db`` (or ``read_guides``) of a file beside the script is the
invocation's own and is not an input; the same command reading a file
anywhere else names a caller's file (issue #11364: ``klt place-and-route
--eco`` opens a routed database it never writes).
``read_spef`` can name a request-supplied file in another directory, and so
can ``extract_parasitics``, whose ``-ext_model_file`` is a rules file (issue
#12076).
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator

from ._liberty_includes import include_paths

#: One file path per line, with literal percent and newline characters escaped.
INPUT_FILES_ENV = "KLT_OPENROAD_INPUT_FILES"

_INPUT_LINE_SEP = "\n"

#: What Tcl separates words on. Narrower than ``str.isspace``: a no-break
#: space or U+2028 is part of the filename.
_TCL_SEPARATORS = " \t\n\v\f\r"

#: The Tcl commands whose arguments are host-resolved input files, at the
#: start of a line (Tcl ignores leading whitespace before a command).
_INPUT_READ_RE = re.compile(
    rf"(?:read_liberty|read_lef|read_verilog|read_def|read_spef|read_db"
    rf"|read_guides|extract_parasitics)[{_TCL_SEPARATORS}]"
)

#: The two input commands that usually name the invocation's own checkpoint
#: rather than a caller's file; see :func:`_names_callers_file`.
_CHECKPOINT_READS = frozenset({"read_db", "read_guides"})

#: What a backslash introduces in a word :func:`tcl_literal` wrote.
_TCL_BACKSLASH = {"n": "\n", "r": "\r", "t": "\t", "v": "\v", "f": "\f"}


def tcl_words(text: str) -> Iterator[str]:
    """Split ``text`` into Tcl words as :func:`tcl_literal` writes them:
    backslash introduces the next character literally, and an unescaped
    :data:`_TCL_SEPARATORS` character separates words."""
    word: list[str] = []
    i, length = 0, len(text)
    while i < length:
        char = text[i]
        if char == "\\" and i + 1 < length:
            i += 1
            word.append(_TCL_BACKSLASH.get(text[i], text[i]))
        elif char in _TCL_SEPARATORS:
            if word:
                yield "".join(word)
                word = []
        else:
            word.append(char)
        i += 1
    if word:
        yield "".join(word)


#: The most links followed from one input, as Linux's own ``MAXSYMLINKS``:
#: a loop of links stops here instead of running forever.
_MAX_LINK_HOPS = 40


def _follow_first_link(path: str) -> str | None:
    """``path`` with its shallowest symbolic-link component replaced by the
    link's target (relative to the link's own directory, as the kernel
    takes it); ``None`` when no component is a link."""
    walked = os.sep  # holds no link, so ``..`` from it is the real parent
    names = path.split(os.sep)
    for index, name in enumerate(names):
        step = os.path.normpath(os.path.join(walked, name))
        try:
            target = os.readlink(step)
        except OSError:  # not a link (or absent): walk on through it
            walked = step
            continue
        return os.path.join(walked, target, *names[index + 1 :])
    return None


def _link_spellings(file: str) -> Iterator[str]:
    """``file``, then the path it becomes after each link on the way to the
    file it finally names, whether that link is the file or a directory
    above it.

    The container resolves each hop with only the mounts it has, so both
    ``views/blk.lef -> ../real/blk.lef`` and ``route/views -> ../views``
    dangle there unless the target is mounted too, however readable it is on
    the host. Every hop is kept, not just the last: an intermediate link may
    itself sit outside every mount.
    """
    path: str | None = file
    for _ in range(_MAX_LINK_HOPS + 1):
        if path is None:
            return
        plain = os.path.normpath(path)
        # Collapsing ``link/..`` textually would name some other directory;
        # a later hop spells that one correctly.
        if plain == path or os.path.realpath(plain) == os.path.realpath(path):
            yield plain
        path = _follow_first_link(path)


def input_files(files: Iterable[str]) -> tuple[str, ...]:
    """The distinct absolute input paths and their link spellings, in order."""
    return tuple(
        dict.fromkeys(
            spelling
            for file in files
            if os.path.isabs(file)
            for spelling in _link_spellings(file)
        )
    )


def _names_callers_file(command: str, path: str, script_dir: str) -> bool:
    """Whether a ``read_db``/``read_guides`` of ``path`` reads a caller's
    file: one that does not sit in the writable directory the script itself
    was written to, where every invocation's own checkpoint lives."""
    return command not in _CHECKPOINT_READS or (
        os.path.dirname(os.path.abspath(path)) != script_dir
    )


def script_input_files(script_path: str) -> tuple[str, ...]:
    """The absolute-path inputs ``script_path`` reads
    (:data:`_INPUT_READ_RE` commands); ``()`` when it cannot be read."""
    try:
        with open(script_path, encoding="utf-8") as handle:
            lines = handle.read().split(_INPUT_LINE_SEP)
    except (OSError, UnicodeDecodeError):
        return ()
    script_dir = os.path.dirname(os.path.abspath(script_path))
    paths: list[str] = []
    for line in lines:
        stripped = line.lstrip(_TCL_SEPARATORS)
        match = _INPUT_READ_RE.match(stripped)
        if match is None:
            continue
        command = match[0].strip(_TCL_SEPARATORS)
        words = [
            word
            for word in tcl_words(line)
            if _names_callers_file(command, word, script_dir)
        ]
        paths.extend(words)
        if command == "read_liberty":
            # A fragment the deck includes is an input the script never names.
            paths.extend(
                included
                for word in words
                if os.path.isfile(word)
                for included in include_paths(word)
            )
    return input_files(paths)


def input_files_env_value(files: Iterable[str]) -> str:
    """Encode each path as a single line for the wrapper's read loop."""
    return _INPUT_LINE_SEP.join(
        path.replace("%", "%25").replace("\n", "%0A") for path in files
    )
