"""Where ``request.macro_views``' files go (issues #11141, #11290).

A directory can hold several designs' views -- a parent reads a child's from
there -- and one design's name may start with another's plus ``__``, while a
corner name may contain dots. A flat ``<hdl_toplevel>__<corner>.lib`` could
therefore be another design's ``<name>.timing.lib``. So each design's
per-corner models live in a directory of its own,
``<hdl_toplevel>.timing_models/``, which no other design's view can name.
Writing, ``--check`` and publication all map a corner to its file with
:func:`corner_lib_path`.
"""

from __future__ import annotations

import os
from typing import Any, TypeGuard

from .place_and_route_base import PlaceAndRouteError

#: View key (as in the response and ``request.macros[]``) -> file name suffix.
_SUFFIXES = {"lef": ".abstract.lef", "lib": ".timing.lib"}

#: Between ``hdl_toplevel`` and the corner in a per-corner model's file name.
#: The sky130 convention (``sky130_fd_sc_hd__tt_025C_1v80.lib``), and what
#: keeps such a name apart from the ``<hdl_toplevel>.<suffix>`` views.
CORNER_LIB_SEPARATOR = "__"

#: After ``hdl_toplevel``, the directory holding its per-corner models.
_CORNER_DIR_SUFFIX = ".timing_models"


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


def corner_lib_dir(directory: str, hdl_toplevel: str) -> str:
    """The directory under ``directory`` that only ``hdl_toplevel`` writes."""
    return os.path.join(directory, f"{hdl_toplevel}{_CORNER_DIR_SUFFIX}")


def corner_lib_path(directory: str, hdl_toplevel: str, corner: str) -> str:
    """Where the timing model characterised at ``corner`` is written."""
    return os.path.join(
        corner_lib_dir(directory, hdl_toplevel),
        f"{hdl_toplevel}{CORNER_LIB_SEPARATOR}{corner}.lib",
    )


def corner_lib_paths(directory: str, hdl_toplevel: str) -> list[str]:
    """``hdl_toplevel``'s per-corner timing models under ``directory``,
    sorted -- this run's or an earlier one's."""
    models = corner_lib_dir(directory, hdl_toplevel)
    try:
        names = os.listdir(models)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise PlaceAndRouteError(
            f"could not list the macro views in '{models}': {exc}"
        ) from exc
    prefix = f"{hdl_toplevel}{CORNER_LIB_SEPARATOR}"
    return sorted(
        os.path.join(models, name)
        for name in names
        if name.startswith(prefix) and name.endswith(".lib")
    )
