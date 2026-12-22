"""Run a benchmark script under the Python interpreter behind ``klt`` (#10363).

A batch image starts these scripts with its system ``python3``, which cannot
import ``klayout``. The interpreter that can is the one the installed ``klt``
console script names on its ``#!`` line, so ``ensure_klayout`` runs the script
again under it, with the checkout's ``src`` ahead on ``PYTHONPATH`` so the code
under test is the one that runs.

Only a Python interpreter is ever started. The ``#!`` line is read as bytes
and must name a ``python*`` executable, directly or through ``env``; that
executable must then import ``klayout.db`` in a probe before the script is
handed to it. A compiled or unreadable ``klt``, a shell wrapper, a missing
interpreter and a Python without ``klayout`` each end in a one-line
``SystemExit``, and the target of a non-Python ``#!`` line is not run at all.
Interpreter options on the ``#!`` line are dropped: ``-E`` or ``-I`` would
discard the ``PYTHONPATH`` this module sets.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

#: Basenames taken for a Python interpreter: ``python``, ``python3``,
#: ``python3.13``, ``python3.13t``. ``python3-config`` is not one.
PYTHON_NAME = re.compile(r"python[0-9.]*[a-z]*")
#: Set for the second run; a second import failure there is not retried (#10267).
REEXEC_FLAG = "KLT_BENCH_REEXEC"
#: Only an interpreter prints the answer; a program that echoes its arguments
#: prints the expression instead.
PROBE = "import klayout.db; print('klayout.db' + ' imported')"
PROBE_ANSWER = "klayout.db imported"
PROBE_TIMEOUT_S = 60
#: Longest ``#!`` line read. Linux itself stops at 255 bytes.
SHEBANG_BYTES = 1024
SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src"


def _refusal(klt: str, why: str) -> SystemExit:
    return SystemExit(
        f"cannot take a klayout interpreter from {klt}: {why}. "
        "Run this script with a Python that can import klayout.db."
    )


def klt_python(klt: str) -> str:
    """The Python interpreter on the ``#!`` line of the ``klt`` launcher.

    ``#!/path/python3`` names it directly and ``#!/usr/bin/env python3`` names
    one to find on ``PATH``. Nothing is started here."""
    try:
        with open(klt, "rb") as handle:
            line = handle.readline(SHEBANG_BYTES)
    except OSError as error:
        raise _refusal(klt, f"it cannot be read ({error.strerror})") from None
    if not line.startswith(b"#!"):
        raise _refusal(klt, "it has no '#!' line (a compiled launcher?)")
    words = os.fsdecode(line[2:]).split()
    if words and os.path.basename(words[0]) == "env":
        # env [-S] [NAME=value ...] command: skip what precedes the command.
        words = [
            word for word in words[1:] if not word.startswith("-") and "=" not in word
        ]
    if not words:
        raise _refusal(klt, "its '#!' line names no interpreter")
    command = words[0]
    if not PYTHON_NAME.fullmatch(os.path.basename(command)):
        raise _refusal(klt, f"its '#!' line runs {command!r}, not a Python interpreter")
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
