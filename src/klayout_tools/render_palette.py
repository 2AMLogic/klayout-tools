"""Layer-palette loading and display-node visibility for ``klt render``.

``--lyp`` (issue #9380) applies a KLayout ``.lyp`` layer-properties file to
the offscreen view. KLayout's own ``LayoutView.load_layer_props()`` reads it,
so fill and frame colors, draw order, stipple, transparency and visibility
are honored exactly as the GUI would display them; nothing here
re-implements the format. This module is the bookkeeping around that call:

* :func:`check_layer_props_path` rejects a path that cannot be a palette
  before anything is written. KLayout reports a missing or unreadable file
  itself, but it *accepts a directory* and silently clears every layer.
* :func:`index_layer_nodes` records, per drawable node, whether the overview
  shows it, so ``--layers`` can only narrow what the palette shows: a layer
  the palette hides -- itself, or through a hidden group -- is never switched
  back on, and a group is never toggled, so its visible members stay visible.

Headless like the rest of ``render.py``: ``klayout.lay`` renders offscreen,
no GUI, Qt display or X server.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    import klayout.lay as lay


class ShownNode(NamedTuple):
    """A drawable display node and whether the overview shows it."""

    node: lay.LayerPropertiesNodeRef
    shown: bool


#: Display nodes grouped by ``(layer, datatype)``; each list follows the
#: palette's draw order.
LayerNodes = dict[tuple[int, int], list[ShownNode]]


def check_layer_props_path(lyp: str, error_cls: type[Exception]) -> None:
    """Raise ``error_cls`` unless *lyp* names a readable regular file.

    Runs before the output directory is touched, so a bad ``--lyp`` leaves
    no empty directory behind -- the same place ``layers_report()`` checks
    the layout path.
    """
    if not os.path.exists(lyp):
        raise error_cls(f"layer properties file not found: {lyp}")
    if not os.path.isfile(lyp):
        raise error_cls(f"layer properties file is not a file: {lyp}")
    if not os.access(lyp, os.R_OK):
        raise error_cls(f"layer properties file is not readable: {lyp}")


def index_layer_nodes(
    view: lay.LayoutView, selected: set[tuple[int, int]] | None
) -> LayerNodes:
    """Group the drawable display nodes of *view* by ``(layer, datatype)``.

    A node with children is a group: KLayout draws nothing for it and hiding
    it would hide every member, so it is left out and never touched. Every
    other node is recorded with ``shown`` -- whether the overview displays
    it: the palette shows it and, when *selected* is given, its pair is in
    *selected*.

    "The palette shows it" is ``LayerPropertiesNodeRef.visible``, which
    folds in the visibility of every group above the node. A group's own
    flag is therefore consulted without ever being written.

    With *selected*, each drawable node's own flag is set to its ``shown``
    value; without it no flag is written, so a render without ``--layers``
    keeps exactly what the palette -- or, with no ``--lyp``, KLayout's
    defaults -- says.
    """
    nodes: LayerNodes = {}
    it = view.begin_layers()
    while not it.at_end():
        node = it.current()
        if not node.has_children():
            pair = (node.source_layer, node.source_datatype)
            shown = node.visible and (selected is None or pair in selected)
            nodes.setdefault(pair, []).append(ShownNode(node, shown))
            if selected is not None:
                node.visible = shown
        it.next()
    return nodes
