"""Bbox-indexed drawn shapes for :func:`._detect_dead_metal`'s ``shapes`` count.

``shapes`` answers "how many polygons were *drawn* where this dead cluster
sits". The first implementation asked KLayout once per cluster --
``drawn.interacting(kdb.Region(cluster)).count()`` -- and each call rescans the
whole flat ``drawn`` region, so the stage cost ``clusters x drawn shapes``.
Cell abstraction (``--abstract-cells``) makes every abstracted instance's
interior wiring a dead cluster by design and a fill cell adds one per dummy
shape, so a top instancing 16 filled macros spent ~150 s in that one line
while the same top without fill took a fifth of that (issue #8419; 8 -> 16
macros was 3.8x, not 2x).

:class:`DrawnShapeIndex` loads ``drawn`` into a scratch cell once and, per
cluster, runs the *same* ``Region.interacting`` call over only the polygons
whose bbox touches the cluster's bbox (``Shapes#each_touching``) -- the
neighbourhood KLayout's own local processor selects for that pair. The count
is therefore identical to the per-cluster result by construction, and that
matters because the operation is an edge sweep (``interacting_local_operation``)
whose verdicts are not those of the pairwise ``Polygon#touches``:

- a polygon whose only contact with the cluster is a single point of two
  non-collinear edges (a 45-degree corner on a Manhattan one) is *not* counted,
  while two boxes sharing a corner are;
- an identical polygon drawn twice is counted once (the result is a set);
- a polygon whose bbox has no height (a horizontal segment, a point) is never
  counted, yet a zero-width one is.

``tests/test_extract_dead_metal.py`` pins all three against the whole-region
call the index replaced.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb


class DrawnShapeIndex:
    """One scratch copy of ``drawn``; call :meth:`count_touching` per cluster.

    ``Shapes#insert(Region)`` stores the region's raw polygons whatever its
    merged semantics -- the population the per-cluster count was taken over
    under raw semantics.
    """

    def __init__(self, drawn: kdb.Region) -> None:
        import klayout.db as kdb

        self._kdb = kdb
        self._layout = kdb.Layout()
        self._cell = self._layout.create_cell("DRAWN")
        self._layer = self._layout.layer(0, 0)
        self._cell.shapes(self._layer).insert(drawn)

    def count_touching(self, polygon: kdb.Polygon) -> int:
        """Number of drawn polygons ``Region.interacting`` reports for ``polygon``.

        The candidate region is put under raw-polygon semantics so abutting
        drawn boxes stay separate shapes, exactly as ``drawn`` was.
        """
        candidates = self._kdb.Region(
            [
                shape.polygon
                for shape in self._cell.shapes(self._layer).each_touching(
                    polygon.bbox()
                )
            ]
        )
        candidates.merged_semantics = False
        return candidates.interacting(self._kdb.Region(polygon)).count()
