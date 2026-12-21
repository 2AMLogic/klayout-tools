"""The directories of the host inputs a generated OpenROAD script reads,
handed to the container launcher (issue #10205).

``klt`` resolves every OpenROAD input on the host and bakes the absolute
paths into the Tcl it hands ``openroad``. The wrapper
``scripts/install-openroad-docker.sh`` installs runs each invocation in a
container that bind-mounts only ``$PWD``, ``$PDK_ROOT``, ``$TMPDIR`` (plus
``/tmp``) and the klt cache root, so a request-supplied file outside those
roots -- a macro LEF in a sibling directory of the request -- is readable
by ``klt`` and invisible to the engine (``[ERROR ORD-0001] <path> does not
exist``), with nothing to say the cause is a mount gap.

The script itself is the exact list of what the engine will open: every
input appears as a ``read_liberty``/``read_lef``/``read_verilog``/
``read_def``/``read_spef`` line, written as one backslash-escaped absolute
path by :func:`~klayout_tools._tcl.tcl_literal`.
:func:`script_input_directories` reads that back, and
:class:`~klayout_tools._openroad_logs._LiveLogs` hands the result to the
wrapper through :data:`INPUT_DIRS_ENV`, one directory per line. The wrapper
mounts each directory outside its existing mounts read-only at the identical
path, so the paths in the Tcl resolve unchanged; one already under a mount
keeps that mount's access mode. Every ``run_openroad`` caller is covered
this way -- the stages, the corner sweep, the SPEF timing session, ``klt
sta`` -- with nothing to thread through their call chains, and a launcher
predating the variable ignores it, which is why
:mod:`~klayout_tools._openroad_mount_hint` keeps its common-ancestor advice.

``read_db`` is deliberately not read: it names the checkpoint an earlier
stage left in the directory the same invocation writes to, which needs the
read-write ``$PWD`` mount anyway -- a read-only mount over it would only turn
"cannot read" into "cannot write". ``read_spef`` is read: ``klt sta``'s
``request.spef`` is a request-supplied input resolved against the request
directory like a macro LEF, while the SPEF of ``klt place-and-route``'s
timing session sits in the output directory and is already under that mount.

A symbolic link anywhere in an input's path -- the file itself or a directory
above it -- is followed hop by hop (:func:`_link_spellings`): the container
resolves each link with only its own mounts, so a link whose target is
unmounted dangles there. A directory whose name holds the separator is never
listed (:func:`input_directories`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator, Sequence

#: The directories of every host file the invoked script reads, one
#: absolute path per line, for the container wrapper to mount read-only.
#: Newline-separated because a host path may contain any other separator
#: (``:`` would also collide with ``docker run -v``'s own field split).
INPUT_DIRS_ENV = "KLT_OPENROAD_INPUT_DIRS"

_INPUT_LINE_SEP = "\n"

#: What Tcl separates words on. Narrower than ``str.isspace``: a no-break
#: space or U+2028 is part of a word, and splitting a path there would hand
#: over a directory above the one that holds the input.
_TCL_SEPARATORS = " \t\n\v\f\r"

#: The Tcl commands whose arguments are host-resolved input files, at the
#: start of a line (Tcl ignores leading whitespace before a command).
_INPUT_READ_RE = re.compile(
    rf"(?:read_liberty|read_lef|read_verilog|read_def|read_spef)[{_TCL_SEPARATORS}]"
)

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
    for _ in range(_MAX_LINK_HOPS):
        if path is None:
            return
        plain = os.path.normpath(path)
        # Collapsing ``link/..`` textually would name some other directory;
        # a later hop spells that one correctly.
        if plain == path or os.path.realpath(plain) == os.path.realpath(path):
            yield plain
        path = _follow_first_link(path)


def input_directories(files: Iterable[str | None]) -> tuple[str, ...]:
    """The distinct directories needed to open ``files`` (each file's own
    and those its symbolic links lead through), first-seen order.

    ``None`` and empty entries are skipped. A filesystem root is never
    handed over: mounting it would expose the whole host filesystem to the
    container, so a file sitting directly under ``/`` keeps today's
    behavior (the run fails with the mount-namespace hint). Neither is a
    directory whose name contains the separator of :data:`INPUT_DIRS_ENV`:
    such a path cannot be written into the variable, and split at the
    newline its tail would name some other, real directory -- one that holds
    no input -- for the wrapper to mount. Skipping it leaves the run failing
    exactly as it does without any mount.
    """
    directories: dict[str, None] = {}
    for file in files:
        if not file:
            continue
        for spelling in _link_spellings(file):
            directory = os.path.dirname(spelling)
            if _INPUT_LINE_SEP in directory:
                continue
            if directory and os.path.dirname(directory) != directory:
                directories[directory] = None
    return tuple(directories)


def script_input_directories(script_path: str) -> tuple[str, ...]:
    """The directories of the absolute-path inputs ``script_path`` reads
    (:data:`_INPUT_READ_RE` commands); ``()`` when it cannot be read."""
    try:
        with open(script_path, encoding="utf-8") as handle:
            lines = handle.read().split(_INPUT_LINE_SEP)
    except (OSError, UnicodeDecodeError):
        return ()
    paths = [
        word
        for line in lines
        if _INPUT_READ_RE.match(line.lstrip(_TCL_SEPARATORS))
        for word in tcl_words(line)
        if os.path.isabs(word)
    ]
    return input_directories(paths)


def input_dirs_env_value(directories: Sequence[str]) -> str:
    """:data:`INPUT_DIRS_ENV`'s value for ``directories``."""
    return _INPUT_LINE_SEP.join(directories)
