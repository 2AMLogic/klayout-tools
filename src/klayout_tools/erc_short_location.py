"""Locate a metal ``erc.supply_short``: where on the merged island the two
names meet, and a conductor path between them (issue #10716).

:func:`_cross_name_short_findings` reports two declared supplies on one
electrical island, but it is handed only cluster ids and names, so its
finding said a short exists and nothing more: ``layer``, ``bbox`` and
``islands`` were ``null`` -- and on a routed block, where the merged net
spans the whole die, finding the bridge meant bisecting the layout by hand.
The function moved here from ``erc.py`` (that file's size ratchet) and takes
a ``locate`` hook; :func:`metal_short_locator` supplies it:

- ``bbox`` / ``layer`` -- the merged island's extent and its dominant
  ``stackup`` role, measured by the ``_island_entry`` ``erc.unconnected_net``
  uses for its islands (issue #2194).
- ``labels`` / ``label_count`` -- where each declared name is labelled on
  that island.
- ``path`` / ``path_shape_count`` / ``path_bbox`` -- the drawn shapes of *a*
  shortest conductor path between the closest pair of a ``net`` label and an
  ``other_net`` label.

**What the path is.** It narrows the search: it does not say which shape on
it is the mistake, and a layout with several bridges still gets one path.
"Shortest" counts shapes, not micrometres -- a wide strap and a 0.3 um
bridge each cost one -- and "closest pair" is the label pair joined by the
fewest.

**How the search runs.** The graph is the one ``klt erc`` already
extracted. ``LayoutToNetlist.polygons_of_net`` returns the island's shapes
as drawn (unmerged, so an accidental bridge stays its own shape); two shapes
conduct to each other when they overlap or touch on one role, or when a
``vias[]`` shape overlaps a role it sits between. A bidirectional
breadth-first walk from every shape carrying a ``net`` label and every shape
carrying an ``other_net`` label grows one complete level at a time on the
smaller frontier and stops at the first shape both reach: a fewest-shapes
path over all label pairs. A small frontier asks a shape index (a scratch
``kdb.Layout`` of the island's shapes per role), so the work grows with the
frontier rather than with the net; a large one -- a labelled rail in every
cell makes the start set big -- is grown with ``Region`` operations in C++.
Python never loops over the whole net: it keys each shape the walk reaches,
once.

A role carrying a ``devices[]`` cut is registered merged
(:func:`klayout_tools._devices.cut_device_bodies`), so on that role the path
is made of merged polygons; the removed body is not in the net's shapes, so
no path crosses it. ``erc.multiply_driven_net`` comes from the same loop and
keeps its nulls.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from . import _warn

#: At most this many labels of each declared name are listed in ``labels``;
#: ``label_count`` always carries the true total.
LABEL_CAP = 16

#: At most this many of the path's shapes are listed in ``path`` -- its first
#: and its last half when it is longer; ``path_shape_count`` always carries
#: the true total.
PATH_CAP = 256

#: A frontier is grown through the shape index while its shape count times
#: this stays below the island's: roughly where one indexed query per
#: frontier shape (tens of microseconds) gets cheaper than one ``Region``
#: pass (well under a microsecond per shape in the role).
_INDEXED_COST_RATIO = 120

#: Role -> the layer index ``LayoutToNetlist`` registered for it.
_Roles = dict[str, int]
#: Role -> its shapes, as a ``Region`` (a search level) or a ``Shapes``.
_Regions = dict[str, Any]
#: The ``(role, polygon)`` shapes of a path, from one label to the other.
_Path = list[tuple[str, Any]]


def _cross_name_short_findings(
    cluster_to_names: dict[int, list[str]],
    kind_by_name: dict[str, str],
    group_by_name: dict[str, int],
    *,
    locate: Any = None,
) -> list[dict[str, Any]]:
    """``erc.supply_short`` / ``erc.multiply_driven_net`` findings: two
    *different* declared net names whose matched nets share a
    ``cluster_id`` are electrically the very same net regardless of their
    separate labels. Reported per unordered pair (deterministic, sorted):
    ``erc.supply_short`` when both are declared ``"kind": "supply"``, else
    the more general ``erc.multiply_driven_net``.

    A pair the spec declared as one net (``nets[].same_net_as``, issue
    #2463 -- ``group_by_name``) is skipped: the short *is* the design, and
    its **absence** is what gets reported instead, by
    ``erc._expected_short_findings``. Every undeclared pair reports exactly
    as it did before that key existed.

    ``locate``, when given, is called as ``locate(cluster_id, net,
    other_net)`` for every metal ``erc.supply_short`` and its dict is merged
    into the finding: the location :func:`metal_short_locator` computes
    (issue #10716). ``erc.multiply_driven_net`` is not located."""
    from .erc import _finding

    findings: list[dict[str, Any]] = []
    for cluster_id, names in cluster_to_names.items():
        distinct = sorted(set(names))
        for i in range(len(distinct)):
            for j in range(i + 1, len(distinct)):
                a, b = distinct[i], distinct[j]
                if group_by_name[a] == group_by_name[b]:
                    continue
                both_supply = (
                    kind_by_name[a] == "supply" and kind_by_name[b] == "supply"
                )
                rule = "erc.supply_short" if both_supply else "erc.multiply_driven_net"
                finding = _finding(
                    rule,
                    f"declared nets {a!r} and {b!r} are electrically "
                    "the same net (shorted together)",
                    net=a,
                    other_net=b,
                )
                if both_supply:
                    finding["via"] = "metal"  # substrate-path findings: erc_substrate
                    if locate is not None:
                        finding.update(locate(cluster_id, a, b))
                findings.append(finding)
    return findings


def metal_short_locator(l2n: Any, circuit: Any, layer_index: _Roles, vias: list) -> Any:
    """A ``locate(cluster_id, net, other_net)`` callable over an extracted
    ``klt erc`` graph: the island (``bbox``/``layer`` from ``erc._island_entry``,
    the ``erc.unconnected_net`` convention), the labels of both names on it,
    and the path between the closest pair. Nothing is computed before the
    callable first runs, so a layout with no metal short pays nothing.
    ``layer_index`` is the ``stackup`` roles' registered layer indexes and
    ``vias`` the spec's ``vias[]``, through which alone a path crosses layers.
    """
    return _Locator(l2n, circuit, layer_index, vias).locate


class _Labels(NamedTuple):
    """One declared name's labels on an island: report entries, the shapes
    they sit on (a search's start set) and the texts per role."""

    entries: list[dict[str, Any]]
    shapes: _Regions
    texts: dict[str, Any]


class _Cluster:
    """One island as the search needs it: its drawn shapes per role, as a
    ``Region`` (unmerged) and in a scratch layout that answers box queries,
    and the role topology. Built on first use; kept while consecutive
    findings name the same island."""

    def __init__(self, l2n: Any, net: Any, layer_index: _Roles, vias: list) -> None:
        import klayout.db as kdb

        self.l2n = l2n
        self.net = net
        self.neighbours = _neighbours(layer_index, vias)
        self.order = {role: i for i, role in enumerate(self.neighbours)}
        self.shapes: _Regions = {}
        containers: _Regions = {}
        layout = kdb.Layout()
        cell = layout.create_cell("short_location")
        indexes = dict(layer_index)
        indexes.update({via["name"]: l2n.layer_index(via["name"]) for via in vias})
        for role, index in indexes.items():
            self.shapes[role] = _raw(l2n.polygons_of_net(net, index))
            shapes = cell.shapes(layout.layer(index, 0))
            l2n.shapes_of_net(net, index, False, shapes)
            containers[role] = shapes
        # Every `Shapes` container points back into the layout: it has to
        # outlive them.
        self._layout = layout
        self.containers = containers
        self.shape_count = sum(region.count() for region in self.shapes.values())


class _Locator:
    """The state ``metal_short_locator`` closes over: the graph and the
    island looked up last."""

    def __init__(self, l2n: Any, circuit: Any, layer_index: _Roles, vias: list) -> None:
        self._l2n = l2n
        self._circuit = circuit
        self._layer_index = layer_index
        self._vias = vias
        self._label_layers = {
            role: index
            for role in layer_index
            if (index := l2n.layer_index(f"{role}_label")) is not None
        }
        self._nets: dict[int, Any] | None = None
        self._cluster: _Cluster | None = None

    def locate(self, cluster_id: int, net: str, other_net: str) -> dict[str, Any]:
        """The finding fields for one metal short. A location is evidence:
        one that cannot be computed is warned about and left out, never
        raised -- the short itself must still report."""
        try:
            return self._locate(cluster_id, net, other_net)
        except Exception as exc:  # KLayout raises a bare RuntimeError on bad input
            _warn.warn(
                f"klt erc: warning: could not locate the short of "
                f"{net!r} and {other_net!r}: {exc}"
            )
            return {}

    def _locate(self, cluster_id: int, net: str, other_net: str) -> dict[str, Any]:
        """``locate`` without its guard: ``{}`` when the circuit has no net
        with that cluster id."""
        island_net = self._net(cluster_id)
        if island_net is None:
            return {}
        if self._cluster is None or self._cluster.net.cluster_id != cluster_id:
            self._cluster = _Cluster(
                self._l2n, island_net, self._layer_index, self._vias
            )
        cluster = self._cluster
        mine = _labelled(cluster, self._label_layers, net)
        theirs = _labelled(cluster, self._label_layers, other_net)
        path = _shortest_path(cluster, mine.shapes, theirs.shapes)
        from .erc import _island_entry

        island = _island_entry(self._l2n, self._layer_index, island_net)
        return _location(island, (net, other_net), (mine, theirs), path)

    def _net(self, cluster_id: int) -> Any:
        if self._nets is None:
            self._nets = {net.cluster_id: net for net in self._circuit.each_net()}
        return self._nets.get(cluster_id)


def _raw(region: Any) -> Any:
    """``region`` with merged semantics off, so ``interacting`` returns its
    polygons as stored -- the drawn shapes -- instead of merged ones."""
    region.merged_semantics = False
    return region


def _neighbours(layer_index: _Roles, vias: list) -> dict[str, list[str]]:
    """Role -> the roles its shapes conduct to: itself (overlap or touch on
    one role, a ``vias[]`` role included) and every ``vias[]`` role naming it
    in ``between``. Symmetric, which the search relies on."""
    neighbours: dict[str, list[str]] = {role: [role] for role in layer_index}
    for via in vias:
        below, above = via["between"]
        neighbours[via["name"]] = [via["name"], below, above]
        neighbours[below].append(via["name"])
        neighbours[above].append(via["name"])
    return neighbours


def _labelled(cluster: _Cluster, label_layers: _Roles, name: str) -> _Labels:
    """Every label of ``name`` on the island, on each ``stackup`` role that
    declares a ``label_layer``: where it sits and which drawn shapes it sits
    on (a label on the shared edge of two abutting shapes sits on both)."""
    entries: list[dict[str, Any]] = []
    shapes: _Regions = {}
    texts: dict[str, Any] = {}
    for role, index in label_layers.items():
        found = cluster.l2n.texts_of_net(cluster.net, index).with_text(name, False)
        if found.is_empty():
            continue
        entries.extend(
            {"layer": role, "x": text.x, "y": text.y} for text in found.each()
        )
        on_shapes = cluster.shapes[role].interacting(found)
        if not on_shapes.is_empty():
            shapes[role] = _raw(on_shapes)
        texts[role] = found
    return _Labels(entries, shapes, texts)


def _key(cluster: _Cluster, role: str, shape: Any) -> tuple[Any, ...]:
    """A shape's identity and sort key: role order, then box and a content
    hash, so every tie resolves the same way on every run."""
    box = shape.bbox()
    return (cluster.order[role], box.left, box.bottom, box.right, box.top, shape.hash())


class _Side:
    """One direction of the search: every level walked so far, the keys of
    the shapes reached, and the latest level as ``{role: Region}``."""

    def __init__(self, cluster: _Cluster, start: _Regions) -> None:
        self.cluster = cluster
        self.levels: list[_Regions] = []
        self.seen: set[tuple[Any, ...]] = set()
        self.frontier: _Regions = {}
        self.last_nodes: list[tuple[Any, ...]] = []
        self.absorb(start)

    @property
    def size(self) -> int:
        return sum(region.count() for region in self.frontier.values())

    def absorb(self, found: _Regions) -> list[tuple[Any, ...]]:
        """Make the shapes of ``found`` not reached before the new level and
        the frontier. Returns them as ``(key, role, polygon)``."""
        import klayout.db as kdb

        nodes: list[tuple[Any, ...]] = []
        self.frontier = {}
        for role, region in found.items():
            for polygon in region.each():
                key = _key(self.cluster, role, polygon)
                if key in self.seen:
                    continue
                self.seen.add(key)
                if role not in self.frontier:
                    self.frontier[role] = _raw(kdb.Region())
                self.frontier[role].insert(polygon)
                nodes.append((key, role, polygon))
        self.levels.append(self.frontier)
        self.last_nodes = nodes
        return nodes

    def meeting(self, nodes: list, other: _Side) -> tuple[Any, ...] | None:
        """The smallest of ``nodes`` that ``other`` has already reached."""
        return min((node for node in nodes if node[0] in other.seen), default=None)


def _shortest_path(cluster: _Cluster, start: _Regions, goal: _Regions) -> _Path | None:
    """A path of fewest shapes between a shape of ``start`` and a shape of
    ``goal``, as ``[(role, polygon)]`` from the ``start`` end to the ``goal``
    end; ``None`` when neither reaches the other."""
    mine = _Side(cluster, start)
    theirs = _Side(cluster, goal)
    meeting = mine.meeting(mine.last_nodes, theirs)
    while meeting is None and mine.frontier and theirs.frontier:
        side, other = (mine, theirs) if mine.size <= theirs.size else (theirs, mine)
        found = _grow(side.frontier, cluster)
        meeting = side.meeting(side.absorb(found), other)
    if meeting is None:
        return None
    forward = _walk(mine.levels, cluster, meeting)
    backward = _walk(theirs.levels, cluster, meeting)
    if forward is None or backward is None:
        return None
    # Each walk runs meeting -> root. The path runs start root -> meeting ->
    # goal root: ``forward`` reversed, then ``backward`` as walked.
    return [(role, polygon) for _, role, polygon in forward[::-1] + backward[1:]]


def _grow(frontier: _Regions, cluster: _Cluster) -> _Regions:
    """The drawn shapes that conduct to a shape of ``frontier``, reached or
    not. The cheaper engine grows the level."""
    count = sum(region.count() for region in frontier.values())
    if count * _INDEXED_COST_RATIO < cluster.shape_count:
        return _grow_indexed(frontier, cluster)
    return _grow_region(frontier, cluster)


def _grow_region(frontier: _Regions, cluster: _Cluster) -> _Regions:
    """One level with ``Region`` operations: every shape on a role a
    frontier shape conducts to that overlaps or touches it."""
    import klayout.db as kdb

    found: _Regions = {}
    for role, region in frontier.items():
        for other in cluster.neighbours[role]:
            hit = cluster.shapes[other].interacting(region)
            if hit.is_empty():
                continue
            if other not in found:
                found[other] = _raw(kdb.Region())
            found[other].insert(hit)
    return found


def _grow_indexed(frontier: _Regions, cluster: _Cluster) -> _Regions:
    """One level through the shape index: the shapes whose boxes touch a
    frontier shape's box, kept when they truly overlap or touch a frontier
    shape they conduct to."""
    import klayout.db as kdb

    candidates: _Regions = {}
    touching: _Regions = {}
    for role, region in frontier.items():
        for other in cluster.neighbours[role]:
            if other not in touching:
                touching[other] = _raw(kdb.Region())
            touching[other].insert(region)
        for polygon in region.each():
            box = polygon.bbox()
            for other in cluster.neighbours[role]:
                if other not in candidates:
                    candidates[other] = _raw(kdb.Region())
                for shape in cluster.containers[other].each_touching(box):
                    candidates[other].insert(shape.polygon)
    return {
        other: region.interacting(touching[other])
        for other, region in candidates.items()
    }


def _walk(levels: list[_Regions], cluster: _Cluster, node: tuple) -> list | None:
    """``node`` back through the levels to its root: ``[node, parent, ...,
    root]``, the smallest adjacent shape at each step so the path is the
    same on every run. ``None`` if a level has no shape adjacent to the
    node."""
    chain = [node]
    for depth in range(len(levels) - 1, 0, -1):
        parent = _parent(levels[depth - 1], cluster, chain[-1])
        if parent is None:
            return None
        chain.append(parent)
    return chain


def _parent(level: _Regions, cluster: _Cluster, node: tuple) -> tuple | None:
    """The smallest shape of ``level`` that conducts to ``node``."""
    import klayout.db as kdb

    _, role, polygon = node
    probe = _raw(kdb.Region(polygon))
    return min(
        (
            (_key(cluster, other, hit), other, hit)
            for other in cluster.neighbours[role]
            if other in level
            for hit in level[other].interacting(probe).each()
        ),
        default=None,
    )


def _location(island, names: tuple[str, str], both: tuple, path: _Path | None) -> dict:
    """The finding fields: the island, both label lists and the path."""
    mine, theirs = both
    start = _endpoint(mine, path[0]) if path else None
    end = _endpoint(theirs, path[-1]) if path else None
    location: dict[str, Any] = {
        "layer": island["layer"],
        "bbox": island["bbox"],
        "labels": _label_entries(names[0], mine.entries, start)
        + _label_entries(names[1], theirs.entries, end),
        "label_count": len(mine.entries) + len(theirs.entries),
    }
    location["path"], location["path_shape_count"], location["path_bbox"] = (
        _path_fields(path)
    )
    return location


def _endpoint(labels: _Labels, node: tuple[str, Any]) -> dict[str, Any] | None:
    """The label of ``labels`` that sits on the path's first (or last)
    shape, smallest position first."""
    import klayout.db as kdb

    role, polygon = node
    texts = labels.texts.get(role)
    if texts is None:
        return None
    here = texts.interacting(_raw(kdb.Region(polygon)))
    return min(
        ({"layer": role, "x": text.x, "y": text.y} for text in here.each()),
        key=lambda entry: (entry["x"], entry["y"]),
        default=None,
    )


def _label_entries(name: str, entries: list[dict], first: dict | None) -> list[dict]:
    """``entries`` as report rows: the path's own label first, the rest by
    position, at most ``LABEL_CAP`` of them."""

    def position(entry: dict) -> tuple:
        return (entry["x"], entry["y"], entry["layer"])

    rest = sorted((entry for entry in entries if entry != first), key=position)
    listed = ([first] if first else []) + rest[: LABEL_CAP - bool(first)]
    return [{"net": name, **entry} for entry in listed]


def _path_fields(path: _Path | None) -> tuple[list | None, int | None, dict | None]:
    """``path`` as report rows, its true length and its extent. A path
    longer than ``PATH_CAP`` keeps its first and its last half."""
    if path is None:
        return None, None, None
    box = None
    shapes: list[dict[str, Any]] = []
    for role, polygon in path:
        bbox = polygon.bbox()
        box = bbox if box is None else box + bbox
        shapes.append({"layer": role, "bbox": _bbox(bbox)})
    if len(shapes) > PATH_CAP:
        half = PATH_CAP // 2
        shapes = shapes[:half] + shapes[len(shapes) - half :]
    return shapes, len(path), _bbox(box)


def _bbox(box: Any) -> dict[str, int]:
    """The ``{"left", "bottom", "right", "top"}`` box every ``klt`` report
    uses, in raw database units."""
    return {"left": box.left, "bottom": box.bottom, "right": box.right, "top": box.top}
