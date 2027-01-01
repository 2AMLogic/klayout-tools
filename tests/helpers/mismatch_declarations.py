"""Subcircuit parameter declarations as ``klt sim`` reads them (issue #12420).

The per-instance mismatch gate takes its ``declared_params`` table from
:func:`klayout_tools.sim_mismatch_declarations.collect`, which walks the
regions of each generated deck. A test that needs such a table reads it here,
so what it pins is what a run sees and not a reader of the test's own.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from klayout_tools import sim
from klayout_tools import sim_mismatch_declarations as decl


def declared(
    netlist: str | os.PathLike[str],
    library: str | os.PathLike[str] | None = None,
    section: str | None = None,
) -> dict[str, set[str]]:
    """``subckt name (lower-cased) -> declared parameter names`` for a run on
    ``netlist`` whose one corner selects ``section`` of ``library``; with no
    ``section``, a run that names no model library."""
    points = sim.expand_corners({"process": [section]}, []) if section else []
    return decl.collect(
        os.fspath(netlist),
        "mm_ok",
        points,
        None if library is None else os.fspath(library),
        lambda ref: ref,
    )


def declared_in(
    text: str,
    library: str | os.PathLike[str] | None = None,
    section: str | None = None,
) -> dict[str, set[str]]:
    """:func:`declared` for a netlist holding ``text``, in a directory of its
    own."""
    with tempfile.TemporaryDirectory() as scratch:
        netlist = Path(scratch, "netlist.spice")
        netlist.write_text(text)
        return declared(netlist, library, section)


def declared_by_section(
    library: str | os.PathLike[str], section: str
) -> dict[str, set[str]]:
    """:func:`declared` for ``section`` of ``library`` alone: the netlist
    defines nothing."""
    return declared_in("* defines nothing\n", library, section)
