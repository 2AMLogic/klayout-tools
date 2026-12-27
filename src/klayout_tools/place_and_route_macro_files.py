"""Where ``request.macro_views``' files go, and which per-corner timing models
a design owns (issues #11141, #11290).

A directory can hold several designs' views -- a parent reads a child's from
there -- and one design's name may start with another's plus ``__``. So the
per-corner models are never found by name pattern: each design records the
ones it wrote, and only those are removed or published. Writing, ``--check``
and publication all map a corner to its file with :func:`corner_lib_path`.
"""

from __future__ import annotations

import json
import os
from typing import Any, TypeGuard

#: View key (as in the response and ``request.macros[]``) -> file name suffix.
_SUFFIXES = {"lef": ".abstract.lef", "lib": ".timing.lib"}

#: Between ``hdl_toplevel`` and the corner in a per-corner model's file name.
#: The sky130 convention (``sky130_fd_sc_hd__tt_025C_1v80.lib``), and what
#: keeps such a name apart from the ``<hdl_toplevel>.<suffix>`` views.
CORNER_LIB_SEPARATOR = "__"

#: After ``hdl_toplevel``, the record of the per-corner models it wrote.
_RECORD_SUFFIX = ".timing_models.json"


def view_paths(directory: str, hdl_toplevel: str) -> dict[str, str]:
    """Where a run writing into ``directory`` puts each view."""
    return {
        key: os.path.join(directory, f"{hdl_toplevel}{suffix}")
        for key, suffix in _SUFFIXES.items()
    }


def is_corner_name(corner: Any) -> TypeGuard[str]:
    """Whether ``corner`` can be part of a model's file name -- the one rule
    writing, ``--check`` and publication share, so a committed report's
    ``timing_models[].corner`` can only name a file in the run's directory."""
    return (
        isinstance(corner, str)
        and bool(corner)
        and os.path.basename(corner) == corner
        and "\0" not in corner
    )


def corner_lib_path(directory: str, hdl_toplevel: str, corner: str) -> str:
    """Where the timing model characterised at ``corner`` is written."""
    return os.path.join(directory, f"{hdl_toplevel}{CORNER_LIB_SEPARATOR}{corner}.lib")


def corner_record_path(directory: str, hdl_toplevel: str) -> str:
    """Where ``hdl_toplevel`` records the per-corner models it wrote."""
    return os.path.join(directory, f"{hdl_toplevel}{_RECORD_SUFFIX}")


def corner_lib_paths(directory: str, hdl_toplevel: str) -> list[str]:
    """The per-corner timing models under ``directory`` that ``hdl_toplevel``
    wrote, sorted -- this run's or an earlier one's. Ownership comes from the
    record, never from the file name: ``gcd__tile.timing.lib`` belongs to the
    design ``gcd__tile``, not to ``gcd``. No readable record owns nothing."""
    try:
        with open(corner_record_path(directory, hdl_toplevel), "rb") as handle:
            names = json.load(handle)
    except (OSError, ValueError):
        return []
    if not isinstance(names, list):
        return []
    prefix = f"{hdl_toplevel}{CORNER_LIB_SEPARATOR}"
    paths = (
        os.path.join(directory, name)
        for name in names
        if isinstance(name, str)
        and os.path.basename(name) == name
        and name.startswith(prefix)
        and name.endswith(".lib")
    )
    return sorted(path for path in paths if os.path.isfile(path))
