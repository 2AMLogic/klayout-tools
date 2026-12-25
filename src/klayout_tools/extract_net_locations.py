"""First-shape locations of a flat extraction's layout nets (issue #9502).

``klt lvs`` reports a ``net.merged``/``net.split`` mismatch as structural net
ids only. The shapes of every layout net are known to the
``klayout.db.LayoutToNetlist`` object the inline extraction builds, but a
caller that takes only the netlist has no way back to that object once
:func:`~klayout_tools.extract._extract_netlist` has returned.
:class:`LayoutNetLocations` is the handle that holds the extractor and the
deck it was built from for a caller that will not know which nets to look up
until *later*: ``klt lvs`` learns that from the compare it runs afterwards.

Read-back is by ``Net.cluster_id`` -- the same identity
``nets[].label_positions_um`` already keys on (issue #1540).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .extract_base import _bbox_um_rounded
from .extract_progress import stage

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
        #: ``cluster_id`` -> the settled answer for that cluster, a miss
        #: (``None``) included. Several report rows name one net (a
        #: ``net.merged``/``net.split`` entry and the correspondence row of a
        #: fragment it points at), and a miss costs a scan of the whole
        #: conductor stack, so each cluster is scanned at most once.
        self._memo: dict[int, dict[str, Any] | None] = {}
        #: Issue #11197: the extraction's drawn labels per ``cluster_id``
        #: (``nets[].label_positions_um``), set by ``klt lvs``'s layout stage
        #: for ``hints.same_nets`` position selectors.
        self.label_positions: dict[int, list[dict[str, Any]]] = {}

    def bind(self, l2n: kdb.LayoutToNetlist, deck: ExtractionDeck) -> None:
        """Take ownership of ``l2n``, the extractor a flat extraction of
        ``deck`` built, reading its layout unit and top cell off it."""
        top_cell = l2n.internal_top_cell()
        self._l2n = l2n
        self._layers = conductor_layers(l2n, deck)
        self._dbu = l2n.internal_layout().dbu
        self._top_cell = top_cell.name if top_cell is not None else ""
        self._memo = {}

    @property
    def distinct_lookups(self) -> int:
        """How many distinct layout clusters :meth:`locate` has scanned the
        conductor stack for -- the lookup cost of a run, whatever number of
        report rows asked."""
        return len(self._memo)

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

        The answer is per layout *cluster* (``cluster_id``), not per name, so
        same-named nets that are distinct clusters each get their own, and a
        cluster is scanned once however many rows ask -- the extraction is
        flat, so the id is unique across it. Every call returns a fresh
        ``dict``, so a caller may keep or alter its copy.
        """
        if self._l2n is None:
            return None
        try:
            cluster = net.cluster_id
        except Exception:  # a stand-in with no cluster has no location
            return None
        if cluster == 0:
            return None
        if cluster not in self._memo:
            self._memo[cluster] = self._first_conductor_shape(self._l2n, net)
        found = self._memo[cluster]
        return None if found is None else {**found, "bbox_um": dict(found["bbox_um"])}

    def _first_conductor_shape(
        self, l2n: kdb.LayoutToNetlist, net: Any
    ) -> dict[str, Any] | None:
        """The uncached scan behind :meth:`locate`: layers in stack order up
        to the first holding a non-text shape of ``net``."""
        import klayout.db as kdb

        try:
            for index, (layer, datatype) in self._layers:
                shapes = kdb.Shapes()
                l2n.shapes_of_net(net, index, True, shapes)
                boxes = [shape.bbox() for shape in shapes.each() if not shape.is_text()]
                if boxes:
                    box = min(boxes, key=lambda b: (b.left, b.bottom, b.right, b.top))
                    return {
                        "cell": self._top_cell,
                        "layer": layer,
                        "datatype": datatype,
                        "bbox_um": _bbox_um_rounded(box, self._dbu),
                    }
        except Exception:  # a location is a debugging aid; see ``locate``
            return None
        return None


def extracted_netlist(
    l2n: kdb.LayoutToNetlist, extractor_out: list[kdb.LayoutToNetlist] | None
) -> kdb.Netlist:
    """Return the native netlist when the caller retains its extractor.

    KLayout holds the Python netlist wrapper until the extractor dies. Keeping
    the extractor on that wrapper creates a cycle Python cannot collect.
    Callers that need an independently owned netlist get a timed copy.
    """
    if extractor_out is None:
        with stage("netlist_copy", note="no further output until it returns"):
            return l2n.netlist().dup()
    extractor_out.append(l2n)
    return l2n.netlist()
