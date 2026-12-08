"""First-shape locations of a flat extraction's layout nets (issue #9502).

``klt lvs`` reports a ``net.merged``/``net.split`` mismatch as structural net
ids only. The shapes of every layout net are known to the
``klayout.db.LayoutToNetlist`` object the inline extraction builds, but
``extract.py`` releases that object as soon as
:func:`~klayout_tools.extract._extract_netlist`` returns -- the netlist it
hands back is a ``dup()`` detached from it, and the net-shape queries die
with it. :class:`LayoutNetLocations` is the handle that keeps the object
alive for a caller that will not know which nets to look up until *later*:
``klt lvs`` learns that from the compare it runs afterwards.

Read-back is by ``Net.cluster_id``, which ``dup()`` preserves -- the same
identity ``nets[].label_positions_um`` already keys on (issue #1540).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .extract_base import _bbox_um_rounded

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks.extraction import ExtractionDeck


def conductor_layers(
    l2n: kdb.LayoutToNetlist, deck: ExtractionDeck
) -> list[tuple[int, tuple[int, int]]]:
    """``(registered layer, (layer, datatype))`` for ``l2n``'s interconnect
    conductors, in deck stack order: ``poly``, ``contact``, then each metal
    and the via below the next one, then ``nwell`` and ``tap``.

    The roles are looked up by the names ``extract.py``'s ``_extract_netlist``
    registered them under; one the extraction did not register is left out.
    Only these -- never the device-recognition layers registered beside them
    (a MOS gate or diffusion, a resistor body) -- so a location is a shape
    the user can find on a drawn conductor layer. The GDS pair is read off
    the deck, not the registered region: for a derived role (sky130's
    ``poly`` is the drawn layer minus every resistor body) the region
    carries none.
    """
    stack: list[tuple[str, tuple[int, int]]] = [
        ("poly", deck.poly),
        ("contact", deck.contact),
    ]
    for index, metal in enumerate(deck.metals):
        stack.append((f"metal{index}", metal))
        if index < len(deck.vias):
            stack.append((f"via{index}", deck.vias[index]))
    stack.append(("nwell", deck.nwell))
    if deck.tap is not None:
        stack.append(("tap", deck.tap))
    return [
        (layer_index, gds)
        for role, gds in stack
        if (layer_index := l2n.layer_index(role)) is not None
    ]


class LayoutNetLocations:
    """Read back where a layout net is drawn, after its extraction returned.

    ``bind`` is called by the extraction while its ``LayoutToNetlist`` is
    still alive; the bound object then owns that extractor (and every region
    it was built from) for as long as the caller keeps the object, so
    ``locate`` stays answerable across the compare. An unbound instance --
    every layout shape but inline ``layout.file`` -- answers ``None`` for
    every net, which is how those reports come to omit the field.
    """

    def __init__(self) -> None:
        self._l2n: kdb.LayoutToNetlist | None = None
        self._layers: list[tuple[int, tuple[int, int]]] = []
        self._dbu = 0.0
        self._top_cell = ""

    def bind(self, l2n: kdb.LayoutToNetlist, deck: ExtractionDeck) -> None:
        """Take ownership of ``l2n``, the extractor a flat extraction of
        ``deck`` built, reading its layout unit and top cell off it."""
        top_cell = l2n.internal_top_cell()
        self._l2n = l2n
        self._layers = conductor_layers(l2n, deck)
        self._dbu = l2n.internal_layout().dbu
        self._top_cell = top_cell.name if top_cell is not None else ""

    def locate(self, net: Any) -> dict[str, Any] | None:
        """The first drawn conductor shape of ``net``, in top-cell
        coordinates, as ``{"cell", "layer", "datatype", "bbox_um"}``.

        "First" is the first layer in :func:`conductor_layers` order the net
        has a shape on, and on that layer the shape whose bounding box
        sorts first by ``(left, bottom, right, top)`` -- so the same layout
        always reports the same shape, whatever order the extractor hands
        its shapes back in. One shape per net: a location to jump to, not a
        reconstruction of the net.

        ``None`` for an unbound instance, for a net with no layout cluster
        (``cluster_id == 0``, KLayout's sentinel for a synthesized net such
        as a substrate global -- ``shapes_of_net`` would fault on it), for a
        net drawn on no conductor layer (a bare device terminal), and for
        anything the extractor refuses: a location is a debugging aid and
        must never be the reason a compare fails to report.
        """
        if self._l2n is None:
            return None
        import klayout.db as kdb

        try:
            if net.cluster_id == 0:
                return None
            for index, (layer, datatype) in self._layers:
                shapes = kdb.Shapes()
                self._l2n.shapes_of_net(net, index, True, shapes)
                boxes = [shape.bbox() for shape in shapes.each() if not shape.is_text()]
                if boxes:
                    box = min(boxes, key=lambda b: (b.left, b.bottom, b.right, b.top))
                    return {
                        "cell": self._top_cell,
                        "layer": layer,
                        "datatype": datatype,
                        "bbox_um": _bbox_um_rounded(box, self._dbu),
                    }
        except Exception:  # a location is a debugging aid; see the docstring
            return None
        return None
