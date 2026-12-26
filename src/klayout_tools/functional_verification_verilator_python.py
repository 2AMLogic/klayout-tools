"""Pins the ``python3`` of a Verilator build to klt's own interpreter (issue
#11192).

Split out of ``functional_verification.py`` for headroom under the per-file
size ratchet (the #8015 Python-runtime split is the precedent).

cocotb's runner exports ``PYTHONPATH`` as its own ``sys.path`` -- klt's,
standard library included -- to every subprocess it launches, the build
included (``cocotb_tools/runner.py``, ``_set_env_common``). A Verilator build
ends in ``make -f Vtop.mk``, and Verilator's ``verilated.mk`` assigns
``PYTHON3 = python3`` -- a plain assignment, which an inherited ``PYTHON3``
in the environment does not override -- and then generates the model's unity
source with ``$(PYTHON3) .../verilator_includer ... > Vtop__ALL.cpp``. That
is whichever ``python3`` comes first on ``PATH``: not klt's interpreter when
klt is run from a virtual environment by absolute path, without activating
it (``/path/to/venv/bin/klt ...``). A ``python3`` from another CPython minor
then starts with klt's standard library on ``PYTHONPATH`` and dies before
the includer runs (``Fatal Python error: init_import_site`` / ``SRE module
mismatch``; measured 2026-12-26 on cocotb 2.1.0, Verilator 5.050 and CPython
3.13.17 with 3.12.3 first on ``PATH``). Icarus has no such step.

The failure also poisons the build directory. The shell creates
``Vtop__ALL.cpp`` before the includer runs, so the failed step leaves it
empty, and Verilator leaves the mtime of a generated file whose content is
unchanged alone, so ``make`` then treats the empty unity source as up to
date: a retry in the same directory compiles it into an empty object and
fails at link (``undefined reference to Vtop::Vtop(char const*)``) even with
a correct ``PATH``.

:func:`verilator_build_python`, wrapped around ``Runner.build()``, does two
things for ``engine == "verilator"`` and nothing for any other engine:

1. It removes an *empty* ``<build_dir>/Vtop__ALL.cpp`` first. A generated one
   consists of ``#include`` lines, so an empty one is only ever a failed
   includer's leftover.
2. It adds ``PYTHON3=<sys.executable>`` to ``MAKEFLAGS`` in the process
   environment -- cocotb copies ``os.environ`` into the ``make`` subprocess's
   environment when ``build()`` is called -- and restores ``MAKEFLAGS``
   afterwards, on success and on failure alike. A definition in ``MAKEFLAGS``
   counts as a command-line one, so it overrides ``verilated.mk``'s
   assignment, and the last definition wins: the caller's own ``MAKEFLAGS``
   is kept ahead of it, and a ``PYTHON3`` the caller put there yields to
   klt's, since the point of the pin is to match the ``PYTHONPATH`` cocotb
   exports. A space in the interpreter's path is backslash-escaped, the
   encoding ``make`` itself uses to hand such a definition to a sub-make
   (GNU make 4.3).

Any other character that ``MAKEFLAGS`` or the unquoted ``$(PYTHON3)`` recipe
word would reinterpret -- ``$``, quotes, a backslash, other whitespace,
shell metacharacters -- cannot be carried, and then the pin is skipped: the
build proceeds exactly as before, because a guard that cannot be applied must
not fail a run the build might still serve.

Escaping the space is what the pin owes ``make``; it does not make a path
with a space build. cocotb hands its own ``verilator.cpp`` to Verilator as an
unquoted absolute path, so a space anywhere under cocotb's install prefix --
a virtual environment in such a directory, say -- stops ``make`` before the
includer runs, pin or no pin (``No rule to make target '<path up to the
space>', needed by 'verilator.o'``; cocotb 2.1.0, Verilator 5.050).
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Iterator

#: The ``verilated.mk`` variable ``verilator_includer`` (and the ccache
#: report) run under: ``PYTHON3 = python3``.
VERILATOR_PYTHON_VARIABLE = "PYTHON3"

#: The model's unity source. cocotb builds Verilator models with
#: ``--prefix Vtop``, and unless ``VM_PARALLEL_BUILDS=1`` ``verilated.mk``
#: compiles the whole model through one generated ``<prefix>__ALL.cpp``.
VERILATOR_UNITY_SOURCE = "Vtop__ALL.cpp"

#: ASCII characters of an interpreter path that a ``MAKEFLAGS`` word and an
#: unquoted shell word pass through unchanged, besides letters and digits.
#: A space is among them because :func:`python3_make_definition` escapes it.
_SAFE_ASCII = frozenset(" /._+-@%=:,")


def _carryable(python: str) -> bool:
    """Whether ``MAKEFLAGS`` can carry ``python`` as a variable value."""
    return all(
        not char.isascii() or char.isalnum() or char in _SAFE_ASCII for char in python
    )


def python3_make_definition(python: str) -> str | None:
    """``PYTHON3=<python>`` as a word for ``MAKEFLAGS``, or ``None`` when
    the path is empty or holds a character that word cannot carry."""
    if not python or not _carryable(python):
        return None
    escaped = python.replace(" ", "\\ ")
    return f"{VERILATOR_PYTHON_VARIABLE}={escaped}"


def discard_failed_unity_source(build_dir: str) -> bool:
    """Remove ``<build_dir>/Vtop__ALL.cpp`` when a failed build left it
    empty, and say whether it did. Never raises: a leftover klt cannot
    inspect or remove simply stays, and the build fails on it as before."""
    path = os.path.join(build_dir, VERILATOR_UNITY_SOURCE)
    try:
        if os.path.getsize(path) != 0:
            return False
        os.remove(path)
    except OSError:
        return False
    return True


@contextlib.contextmanager
def verilator_build_python(engine: str, build_dir: str) -> Iterator[None]:
    """Around ``Runner.build()``: for Verilator, discard the empty unity
    source an earlier failed build left in ``build_dir`` and pin ``make``'s
    ``PYTHON3`` to klt's interpreter until the block exits; for any other
    engine, nothing. ``MAKEFLAGS`` is whatever it was before, afterwards."""
    if engine != "verilator":
        yield
        return
    discard_failed_unity_source(build_dir)
    definition = python3_make_definition(sys.executable)
    if definition is None:
        yield
        return
    previous = os.environ.get("MAKEFLAGS")
    os.environ["MAKEFLAGS"] = (
        definition if previous is None else f"{previous} {definition}"
    )
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("MAKEFLAGS", None)
        else:
            os.environ["MAKEFLAGS"] = previous
