"""The ``macros[]`` echo of a ``klt place-and-route`` report, with each
macro Liberty file pinned by digest (issue #12660).

``macros[].lib`` names the per-corner files only by path. A path says where a
file was, not what it held, and ``--check --rerun`` compares paths by file
name, so without a digest an edited macro Liberty of the same name would go
unreported when the routed metrics happen to hold still.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .place_and_route_macro_lib import liberty_identity

#: The digest map's key in a ``macros[]`` entry, beside ``lib`` and keyed by
#: the same corner names. Present exactly when the macro declared a ``lib``.
LIB_HASHES_KEY = "lib_content_hashes"


def lib_content_hashes(
    macros: list[dict[str, Any]], pinned: Mapping[str, str | None]
) -> dict[str, str | None]:
    """The :func:`liberty_identity` of every declared macro Liberty by path,
    whether or not this run's corners read it. Taken before the first stage.

    ``pinned`` holds the digests the run already took of its repair decks,
    which are reused so the report names the bytes those stages were held to.
    A file that cannot be read maps to ``None``: the run may not need it, and
    when it does the engine reports it."""
    hashes: dict[str, str | None] = {}
    for macro in macros:
        for path in (macro["lib"] or {}).values():
            if path in hashes:
                continue
            try:
                hashes[path] = (
                    pinned[path] if path in pinned else liberty_identity(path)
                )
            except OSError:
                hashes[path] = None
    return hashes


def macros_echo(
    macros: list[dict[str, Any]], lib_hashes: Mapping[str, str | None]
) -> list[dict[str, Any]]:
    """The report's ``macros[]``: the validated request entries, plus
    :data:`LIB_HASHES_KEY` from :func:`lib_content_hashes`."""
    echo: list[dict[str, Any]] = []
    for macro in macros:
        lib = macro["lib"]
        entry = {
            "instance": macro["instance"],
            "lef": macro.get("source_lef", macro["lef"]),
            "x_um": macro["x_um"],
            "y_um": macro["y_um"],
            "orientation": macro["orientation"],
            "cell": macro["cell_name"],
            "lib": lib,
        }
        if lib is not None:
            entry[LIB_HASHES_KEY] = {
                corner: lib_hashes[path] for corner, path in lib.items()
            }
        entry["halo"] = macro["halo"]
        entry["keepout"] = macro.get("keepout")
        echo.append(entry)
    return echo
