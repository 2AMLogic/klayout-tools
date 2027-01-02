"""The ``macros[]`` echo of a ``klt place-and-route`` report, with each
macro Liberty file pinned by digest (issue #12660).

``macros[].lib`` names the per-corner files only by path. A path says where a
file was, not what it held, and ``--check --rerun`` compares paths by file
name, so without a digest an edited macro Liberty of the same name would go
unreported when the routed metrics happen to hold still.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from .place_and_route_base import PlaceAndRouteError
from .place_and_route_macro_lib import captured_identity

#: The digest map's key in a ``macros[]`` entry, beside ``lib`` and keyed by
#: the same corner names. Present exactly when the macro declared a ``lib``.
LIB_HASHES_KEY = "lib_content_hashes"


def _declared_identity(path: str, reader: str) -> str:
    """The :func:`~klayout_tools._liberty_includes.liberty_identity` of the
    Liberty at ``path``, which ``reader`` declares. An included file that does
    not exist is part of that identity; one that exists and cannot be read is
    not, so it fails here like ``path`` itself."""
    unread, cause = path, "it is not a file"
    try:
        digest, missing = captured_identity(path)
    except OSError as exc:
        digest, missing, cause = None, [], exc.strerror or str(exc)
    for name in missing:
        if os.path.isfile(name):
            digest, unread, cause = None, name, f"included by '{path}'"
    if digest is None:
        raise PlaceAndRouteError(
            f"request.macros[].lib for {reader}: cannot read '{unread}' ({cause}), "
            "so the report could not record what it holds -- make the file "
            "readable or drop that corner's entry"
        )
    return digest


def lib_content_hashes(
    macros: list[dict[str, Any]], pinned: Mapping[str, str | None]
) -> dict[str, str | None]:
    """``pinned``, the digests the run already took of its repair decks, plus
    that of every other declared macro Liberty by path, whether or not this
    run's corners read it. Taken before the first stage.

    A file that cannot be read is a request error, as one that does not exist
    already is: two reports that could not read it would otherwise agree."""
    hashes = dict(pinned)
    for macro in macros:
        for corner, path in (macro["lib"] or {}).items():
            if path not in hashes:
                reader = f"macro '{macro['instance']}' at corner '{corner}'"
                hashes[path] = _declared_identity(path, reader)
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
