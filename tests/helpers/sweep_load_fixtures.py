"""Read and run a corner Liberty-loading Tcl block (issues #12383, #12392).

The post-route sweep's script, and the ``place`` and ``cts`` scripts under
``pdk.repair_corners``, pick their load commands at run time:
``define_corners`` and ``read_liberty -corner`` where OpenSTA has them, else
``read_liberty`` and ``define_scene``. :func:`load_branches` splits the script
text into the two command lists without a Tcl interpreter;
:func:`executed_loads` runs the script under one command set and returns what
it actually called.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

_OPEN = "if {[llength [info commands define_corners]]} {"

#: The load commands each OpenSTA command set defines.
COMMAND_SETS = {
    "define_corners": ("define_corners", "define_scene", "read_liberty"),
    "define_scene": ("define_scene", "read_liberty", "set_scene"),
}


def load_branches(lines: list[str]) -> tuple[list[str], list[str]]:
    """``(define_corners commands, define_scene commands)``, dedented."""
    start = lines.index(_OPEN)
    middle = lines.index("} else {", start)
    end = lines.index("}", middle)
    return (
        [line.strip() for line in lines[start + 1 : middle]],
        [line.strip() for line in lines[middle + 1 : end]],
    )


def repair_loads(decks: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    """The ``(define_corners, define_scene)`` commands a repair session must
    load ``decks`` with, ``pdk.corner``'s entry first. No quoting: the names
    and paths have to be plain Tcl words."""
    names = list(decks)
    return (
        [
            f"define_corners {' '.join(names)}",
            *(
                f"read_liberty -corner {name} {path}"
                for name, paths in decks.items()
                for path in paths
            ),
        ],
        [
            # Each file is read once, however many corners bind it.
            *(
                f"read_liberty {path}"
                for path in dict.fromkeys(p for paths in decks.values() for p in paths)
            ),
            *(
                f"define_scene {name} -liberty [list {' '.join(paths)}]"
                for name, paths in decks.items()
            ),
            f"set_scene {names[0]}",
        ],
    )


def _recorder(name: str) -> str:
    """A proc printing its call, ``define_scene``'s file list as separate words."""
    params, words = "args", "{*}$args"
    if name == "define_scene":
        params, words = "scene flag files", "$scene $flag {*}$files"
    return f"proc {name} {{{params}}} {{ puts [join [list {name} {words}] \\t] }}"


def executed_loads(lines: list[str], command_set: str) -> list[tuple[str, ...]]:
    """The load commands the script's block calls, each as its words, when the
    interpreter has ``command_set``'s commands and no others of these."""
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    start = lines.index(_OPEN)
    block = lines[start : lines.index("}", start) + 1]
    # `define_scene` exists on both: some builds with `define_corners` have it.
    procs = [_recorder(name) for name in COMMAND_SETS[command_set]]
    result = subprocess.run(
        [tclsh],
        input="\n".join([*procs, *block]) + "\n",
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    assert result.stderr == ""
    return [tuple(line.split("\t")) for line in result.stdout.splitlines()]
