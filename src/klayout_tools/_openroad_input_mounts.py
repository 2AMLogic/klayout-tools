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

A symbolic-link input is followed hop by hop (:func:`_file_directories`):
the container resolves each link with only its own mounts, so a link whose
target directory is unmounted dangles there. A directory whose name holds
the separator is never listed (:func:`input_directories`).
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

#: The Tcl commands whose arguments are host-resolved input files, at the
#: start of a line (Tcl ignores leading whitespace before a command).
_INPUT_READ_RE = re.compile(
    r"(?:read_liberty|read_lef|read_verilog|read_def|read_spef)\s"
)

#: What a backslash introduces in a word :func:`tcl_literal` wrote.
_TCL_BACKSLASH = {"n": "\n", "r": "\r", "t": "\t"}


def tcl_words(text: str) -> Iterator[str]:
    """Split ``text`` into Tcl words as :func:`tcl_literal` writes them:
    backslash introduces the next character literally, unescaped whitespace
    separates words."""
    word: list[str] = []
    i, length = 0, len(text)
    while i < length:
        char = text[i]
        if char == "\\" and i + 1 < length:
            i += 1
            word.append(_TCL_BACKSLASH.get(text[i], text[i]))
        elif char.isspace():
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


def _file_directories(file: str) -> Iterator[str]:
    """The directories the engine must reach to open ``file``: its own and,
    when it is a symbolic link, that of every link on the way to the file it
    finally names.

    The container resolves each hop with only the mounts it has, so
    ``views/blk.lef -> ../real/blk.lef`` dangles there unless ``real`` is
    mounted too, however readable it is on the host. A relative target is
    taken from the link's own directory, as the kernel does.
    """
    path = file
    for _ in range(_MAX_LINK_HOPS):
        yield os.path.dirname(path)
        try:
            target = os.readlink(path)
        except OSError:  # not a link (or gone): nothing further to reach
            return
        path = os.path.normpath(os.path.join(os.path.dirname(path), target))


def input_directories(files: Iterable[str | None]) -> tuple[str, ...]:
    """The distinct directories needed to open ``files`` (each file's own
    and those of its symbolic-link hops), first-seen order.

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
        for directory in _file_directories(file):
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
        if _INPUT_READ_RE.match(line.strip())
        for word in tcl_words(line)
        if os.path.isabs(word)
    ]
    return input_directories(paths)


def input_dirs_env_value(directories: Sequence[str]) -> str:
    """:data:`INPUT_DIRS_ENV`'s value for ``directories``."""
    return _INPUT_LINE_SEP.join(directories)
