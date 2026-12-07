"""Hard-macro abstraction for ``request.post_route_spef``'s extraction
(issue #9312).

``klt place-and-route`` with ``post_route_spef: true`` extracts parasitics
from the merged routed GDS through ``klt extract --parasitics``. A hard macro
declared in ``request.macros`` arrives in that GDS as a hierarchy of
thousands of leaf cells, and flat device recognition over one does not
complete in any practical bound, so a digital block that carries such a
macro could get neither a SPEF nor the SDF that depends on it. The pass
already had what it needs to treat the macro as a black box -- the master
name and the LEF abstract, both resolved at request validation -- but never
handed them to ``klt extract``.

:func:`abstract_cell_args` turns the validated ``request.macros`` records
into the two ``run_extract`` arguments that switch on
``klt extract --abstract-cells``'s cell-level black-box mode:

- ``abstract_cell_patterns`` -- one glob per macro master name, matched
  against instantiated cell types (a matched branch is never descended into);
- ``abstract_cell_lef_paths`` -- each macro's LEF, the pin source a macro's
  GDS does not necessarily carry itself (a foundry macro draws no
  ``klt extract``-style pin labels).

What the mode does to the layout is ``klt extract``'s own contract (see
:func:`klayout_tools.extract.run_extract`'s ``abstract_cell_patterns``
paragraph): a matched cell's device-recognition layers are erased and its
instances become pin-only ``kdb.SubCircuit`` objects, while its routing,
via and label layers stay so a parent's connection to a pin still reaches
through. Everything not matched is extracted exactly as it is without the
mode, so the standard cells around the macro stay flat. The macro's pins
reach the written SPEF's ``*CONN`` entries through the routed DEF's own
``NETS`` section (``def_net_connections``, issue #961) like any other
instance's, independently of the abstraction.

Headless invariant: pure Python plus :mod:`klayout_tools.lef_header`'s text
parser -- no ``pya``/``klayout.db`` import, no subprocess.
"""

from __future__ import annotations

import glob
from collections.abc import Mapping, Sequence
from typing import Any

from .lef_header import read_lef_macro_pin_ports


def abstract_cell_args(
    macros: Sequence[Mapping[str, Any]],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(abstract_cell_patterns, abstract_cell_lef_paths)`` for the
    ``request.macros`` records ``macros``: every macro whose LEF gives a
    black box a pin to bind, as ``(glob.escape(<master name>), <LEF path>)``
    pairs in request order. Empty tuples when there is nothing to abstract.

    Each record carries ``cell_name`` and ``lef`` as
    :func:`~klayout_tools.place_and_route._validate_macros` resolved them:
    the master name is cross-checked against the LEF's own ``MACRO`` name
    and the path is absolute, so the two lists stay index-aligned and a
    pattern can never name a cell type its own LEF does not describe.

    A pattern is an ``fnmatch`` glob to ``klt extract --abstract-cells``, but
    a master name is a literal, so it is escaped: unescaped, a master such as
    ``bank[0]`` is a character class that matches ``bank0`` and silently
    misses the real cell -- the stall this issue fixes, under another name.

    A macro whose LEF declares no ``PIN`` with ``PORT`` geometry is left out
    entirely. ``klt extract`` refuses to abstract a cell type it can resolve
    no pin for, and that refusal would turn a pass that used to complete
    (flat, slowly) into a failure the request has no field to remedy -- the
    patterns are not a request knob. Left out, such a macro is extracted flat
    exactly as before this issue. The test is the same parser ``run_extract``
    resolves ``--abstract-cell-lef`` pins with, so the two never disagree
    about what counts as ``PORT`` geometry.
    """
    patterns: list[str] = []
    lef_paths: list[str] = []
    for macro in macros:
        cell_name = macro["cell_name"]
        lef_path = macro["lef"]
        pins = read_lef_macro_pin_ports(lef_path).get(cell_name, {})
        if not any(pins.values()):
            continue
        patterns.append(glob.escape(cell_name))
        lef_paths.append(lef_path)
    return tuple(patterns), tuple(lef_paths)
