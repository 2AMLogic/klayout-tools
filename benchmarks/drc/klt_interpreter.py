"""Run a benchmark script under the Python interpreter behind ``klt`` (#10363).

A batch image starts these scripts with its system ``python3``, which cannot
import ``klayout``. The interpreter that can is the one the installed ``klt``
console script names on its ``#!`` line, so ``ensure_klayout`` runs the script
again under it, with the checkout's ``src`` ahead on ``PYTHONPATH`` so the code
under test is the one that runs.

Only a Python interpreter is ever started. The ``#!`` line is read as bytes
and must name a Python executable (``PYTHON_NAME``), by absolute path or
through ``/usr/bin/env`` (``_env_command`` lists the two forms read); that
executable must then import ``klayout.db`` in a probe before the script is
handed to it. ``uv`` and ``pip`` write a ``/bin/sh`` trampoline instead of a
``#!`` line when the interpreter's path is too long or holds a space; its
second line, ``'''exec' PYTHON "$0" "$@"``, names the executable the same way
(``_trampoline_python`` reads that one form) and the shell is never started.
A compiled or unreadable ``klt``, any other shell wrapper, an ``env`` line
with options, a missing interpreter and a Python without ``klayout`` each end
in a one-line ``SystemExit``, and the target of any other ``#!`` line is not
run at all, not even for the probe. Interpreter options on the ``#!`` line are
dropped: ``-E`` or ``-I`` would discard the ``PYTHONPATH`` this module sets.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

#: Basenames taken for a Python interpreter: ``python``, then optionally a
#: version (``python3``, ``python3.13``) and after it ABI flags (``python3.13t``,
#: ``python3d``). ``pythontex``, ``pythonw`` and ``python3-config`` are not.
PYTHON_NAME = re.compile(r"python(?:[0-9]+(?:\.[0-9]+)?[dmtu]{0,3})?")
#: The ``env`` launchers read. Another path ending in ``env`` is not taken for one.
ENV_LAUNCHERS = ("/usr/bin/env", "/bin/env")
#: A command ``env`` is given: no option, ``NAME=value``, quoting or expansion.
ENV_COMMAND = re.compile(r"[A-Za-z0-9_/.][A-Za-z0-9_/.+-]*")
#: Set for the second run; a second import failure there is not retried (#10267).
REEXEC_FLAG = "KLT_BENCH_REEXEC"
#: Only an interpreter prints the answer; a program that echoes its arguments
#: prints the expression instead.
PROBE = "import klayout.db; print('klayout.db' + ' imported')"
PROBE_ANSWER = "klayout.db imported"
PROBE_TIMEOUT_S = 60
#: Longest header read: the ``#!`` line, or the two lines of a ``/bin/sh``
#: trampoline. Linux itself stops a ``#!`` line at 255 bytes.
SHEBANG_BYTES = 1024
#: The first line of the launcher ``uv`` and ``pip`` write for an interpreter
#: path that does not fit a ``#!`` line or holds a space (#10440): a ``/bin/sh``
#: script whose second line the shell runs as ``exec PYTHON "$0" "$@"`` and
#: Python reads as a string.
TRAMPOLINE_FIRST_LINE = b"#!/bin/sh\n"
TRAMPOLINE_SECOND_LINE = b"'''exec' "
SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src"


def _refusal(klt: str, why: str) -> SystemExit:
    return SystemExit(
        f"cannot take a klayout interpreter from {klt}: {why}. "
        "Run this script with a Python that can import klayout.db."
    )


def _env_command(klt: str, words: list[str]) -> str:
    """The command of ``/usr/bin/env COMMAND`` or ``/usr/bin/env -S COMMAND
    [ARG ...]``. Every other form is refused: after an option (``-u NAME``,
    ``-i``), a ``NAME=value`` word or quoting, which word is the command, and
    what it would run with, is for ``env`` to say and not for this module."""
    launcher, arguments = words[0], words[1:]
    if not shutil.which(launcher):
        raise _refusal(
            klt, f"its '#!' line starts {launcher!r}, which is not an executable file"
        )
    split = arguments[:1] == ["-S"]
    if split:
        arguments = arguments[1:]
    if not arguments:
        raise _refusal(klt, "its '#!' line names no interpreter")
    if not ENV_COMMAND.fullmatch(arguments[0]) or (len(arguments) > 1 and not split):
        raise _refusal(
            klt,
            f"its '#!' line gives env {' '.join(words[1:])!r}, which is not "
            "'COMMAND' or '-S COMMAND [ARG ...]'",
        )
    return arguments[0]


def _trampoline_python(second: bytes) -> str | None:
    """The interpreter the second line of a ``/bin/sh`` trampoline execs, or
    ``None`` when the line is not ``'''exec' PYTHON "$0" "$@"`` with ``PYTHON``
    one word. Requiring the last two words refuses a line cut off at
    ``SHEBANG_BYTES``, which unquoted still splits into ``exec`` and a shorter
    path; a ``$(...)`` path (``uv venv --relocatable``) splits into other
    words. The shell is never given the line."""
    if not second.startswith(TRAMPOLINE_SECOND_LINE):
        return None
    try:
        words = shlex.split(os.fsdecode(second))
    except ValueError:
        return None
    if len(words) != 4 or words[0] != "exec" or words[2:] != ["$0", "$@"]:
        return None
    return words[1]


def klt_python(klt: str) -> str:
    """The Python interpreter behind the ``klt`` launcher.

    ``#!/path/python3`` names it directly, ``#!/usr/bin/env python3`` names
    one to find on ``PATH``, and the ``/bin/sh`` trampoline of ``uv`` and
    ``pip`` names it on its second line. Nothing is started here."""
    try:
        with open(klt, "rb") as handle:
            line = handle.readline(SHEBANG_BYTES)
            trampoline = (
                _trampoline_python(handle.readline(max(SHEBANG_BYTES - len(line), 0)))
                if line == TRAMPOLINE_FIRST_LINE
                else None
            )
    except OSError as error:
        raise _refusal(klt, f"it cannot be read ({error.strerror})") from None
    if not line.startswith(b"#!"):
        raise _refusal(klt, "it has no '#!' line (a compiled launcher?)")
    words = os.fsdecode(line[2:]).split()
    if not words:
        raise _refusal(klt, "its '#!' line names no interpreter")
    through_env = words[0] in ENV_LAUNCHERS
    command = _env_command(klt, words) if through_env else words[0]
    if trampoline is not None:
        command, through_env = trampoline, False
    if not PYTHON_NAME.fullmatch(os.path.basename(command)):
        raise _refusal(klt, f"its '#!' line runs {command!r}, not a Python interpreter")
    # Only env looks a bare name up on PATH; any other relative path depends
    # on the directory klt is started from.
    if not os.path.isabs(command) and (os.path.dirname(command) or not through_env):
        raise _refusal(klt, f"its '#!' line names {command!r} by a relative path")
    python = shutil.which(command)
    if not python:
        missing = (
            "not an executable file" if os.path.dirname(command) else "not on PATH"
        )
        raise _refusal(klt, f"its interpreter {command!r} is {missing}")
    return python


def _probe(klt: str, python: str, environment: dict[str, str]) -> None:
    """Exit unless ``python`` imports ``klayout.db`` and prints the answer."""
    try:
        result = subprocess.run(
            [python, "-c", PROBE],
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=PROBE_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise _refusal(
            klt,
            f"its interpreter {python} did not import klayout.db within "
            f"{PROBE_TIMEOUT_S} s",
        ) from None
    except OSError as error:
        raise _refusal(
            klt, f"its interpreter {python} cannot be started ({error.strerror})"
        ) from None
    if result.returncode != 0 or result.stdout.splitlines()[-1:] != [PROBE_ANSWER]:
        detail = (result.stderr.strip().splitlines() or ["no error output"])[-1]
        raise _refusal(
            klt, f"its interpreter {python} cannot import klayout.db ({detail})"
        )


def ensure_klayout(script: str) -> None:
    """Return when this interpreter imports ``klayout.db``; otherwise replace
    the process with ``script`` under the interpreter behind ``klt``, passing
    the command line's arguments on. Exits when no such interpreter is found."""
    try:
        import klayout.db  # noqa: F401
    except ImportError:
        if os.environ.get(REEXEC_FLAG) == "1":
            raise SystemExit(
                f"klt interpreter {sys.executable} cannot import klayout.db"
            ) from None
    else:
        return
    klt = shutil.which("klt")
    if not klt:
        raise SystemExit("klayout is not importable and no klt is on PATH")
    python = klt_python(klt)
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(SOURCE_ROOT), environment.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    environment[REEXEC_FLAG] = "1"
    _probe(klt, python, environment)
    os.execve(python, [python, os.path.abspath(script), *sys.argv[1:]], environment)
