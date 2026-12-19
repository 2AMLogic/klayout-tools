"""Cell maps and wiring for parallel-prefix adders."""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_int

MAX_WIDTH = 1024


class ArithGenError(Exception):
    """Raised when a prefix adder cannot be generated: an out-of-range
    width, an unknown architecture name, a malformed or illegal cell map, or
    an unwritable output directory.

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback -- either the Verilog is written, or this is raised.
    """


def normalize_architecture(architecture: str) -> str:
    """Canonicalise an architecture name.

    Accepts the underscore spelling as well as the hyphenated one
    (``brent_kung`` == ``brent-kung``) and is case-insensitive, so a caller
    can pass either the CLI spelling or the Verilog-identifier spelling.
    Raises :class:`ArithGenError` naming the supported set for anything else.
    """
    if not isinstance(architecture, str) or not architecture:
        raise ArithGenError(
            "architecture must be a non-empty string "
            f"(supported: {', '.join(ARCHITECTURES)})"
        )
    candidate = architecture.strip().lower().replace("_", "-")
    if candidate not in ARCHITECTURES:
        raise ArithGenError(
            f"unknown adder architecture '{architecture}' "
            f"(supported: {', '.join(ARCHITECTURES)})"
        )
    return candidate


def _validate_width(width: Any) -> int:
    if not is_int(width):
        raise ArithGenError("width must be an integer")
    if width < 1:
        raise ArithGenError(f"width must be >= 1 (got {width})")
    if width > MAX_WIDTH:
        raise ArithGenError(f"width must be <= {MAX_WIDTH} (got {width})")
    return width


# --------------------------------------------------------------------------
# Cell maps
# --------------------------------------------------------------------------


def cell_map_for_architecture(architecture: str, width: int) -> list[list[int]]:
    """Build the N x N cell map for a named ``architecture`` at ``width``.

    The returned matrix is row-major with ``M[i][j] == 1`` iff prefix node
    ``(i, j)`` exists; the diagonal is always set and the strict upper
    triangle is always clear. Every architecture below populates column ``0``
    completely, so the map is always a legal adder (asserted by
    :func:`build_prefix_graph`, which every caller runs next).

    Widths that are not powers of two are handled by clamping each node's
    lower bound at ``0`` and skipping nodes whose upper bound would exceed
    ``width - 1`` -- the standard truncation, not a separate code path.
    """
    architecture = normalize_architecture(architecture)
    width = _validate_width(width)

    nodes: set[tuple[int, int]] = {(i, i) for i in range(width)}
    _ARCHITECTURE_BUILDERS[architecture](nodes, width)

    return nodes_to_cell_map(nodes, width)


def nodes_to_cell_map(nodes: set[tuple[int, int]], width: int) -> list[list[int]]:
    """Render a ``{(i, j)}`` node set as the N x N 0/1 matrix."""
    cell_map = [[0] * width for _ in range(width)]
    for i, j in nodes:
        cell_map[i][j] = 1
    return cell_map


def _add_ripple(nodes: set[tuple[int, int]], width: int) -> None:
    """Serial prefix chain: ``(i, 0) = (i, i) o (i - 1, 0)``."""
    for i in range(1, width):
        nodes.add((i, 0))


def _add_sklansky(nodes: set[tuple[int, int]], width: int) -> None:
    """Recursive doubling (Sklansky).

    At level ``l`` the design is partitioned into groups of ``2 ** l``
    consecutive bits; every bit in a group's **upper** half takes the group's
    lower-half prefix as its second input, producing node ``(i, base)``.
    """
    level = 1
    while (1 << (level - 1)) < width:
        span = 1 << level
        half = span >> 1
        base = 0
        while base < width:
            for i in range(base + half, min(base + span, width)):
                nodes.add((i, base))
            base += span
        level += 1


def _add_brent_kung(nodes: set[tuple[int, int]], width: int) -> None:
    """Brent-Kung: a reduce (forward) tree followed by an expand (backward)
    tree.

    The forward tree halves the live positions at each level until only bit
    ``2 ** L - 1`` remains; the backward tree fills in the positions the
    forward tree skipped, from the coarsest stride down to stride 1.
    """
    # Forward (reduce) tree: at level l, stride 2**l, node (i, i - 2**l + 1).
    level = 1
    top_level = 0
    while (1 << level) - 1 < width:
        span = 1 << level
        for i in range(span - 1, width, span):
            nodes.add((i, i - span + 1))
        top_level = level
        level += 1

    # Backward (expand) tree: fill in the positions the forward tree skipped,
    # coarsest stride first. Every node it adds closes onto column 0 -- its
    # lower input is the already-complete ``(i - 2**(l-1), 0)`` node.
    for level in range(top_level, 0, -1):
        span = 1 << level
        half = span >> 1
        for i in range(span + half - 1, width, span):
            nodes.add((i, 0))


def _add_kogge_stone(nodes: set[tuple[int, int]], width: int) -> None:
    """Kogge-Stone: at level ``l`` every bit ``i >= 2 ** (l - 1)`` combines
    its current prefix with the one ``2 ** (l - 1)`` positions below."""
    level = 1
    while (1 << (level - 1)) < width:
        stride = 1 << (level - 1)
        for i in range(stride, width):
            nodes.add((i, max(0, i - (stride << 1) + 1)))
        level += 1


def _add_han_carlson(nodes: set[tuple[int, int]], width: int) -> None:
    """Han-Carlson: one Brent-Kung stage, Kogge-Stone over the odd bit
    positions, then one final stage recovering the even positions."""
    # Stage 1 -- pair up neighbours so every odd position holds (i : i-1).
    for i in range(1, width, 2):
        nodes.add((i, i - 1))

    # Kogge-Stone restricted to the odd positions.
    level = 2
    while (1 << (level - 2)) < width:
        stride = 1 << (level - 1)
        for i in range(1, width, 2):
            if i >= stride:
                nodes.add((i, max(0, i - (stride << 1) + 1)))
        level += 1

    # Final stage -- every even position picks up the odd prefix below it.
    for i in range(2, width, 2):
        nodes.add((i, 0))


_ARCHITECTURE_BUILDERS = {
    "ripple": _add_ripple,
    "brent-kung": _add_brent_kung,
    "han-carlson": _add_han_carlson,
    "sklansky": _add_sklansky,
    "kogge-stone": _add_kogge_stone,
}
#: The named prefix-adder architectures :func:`cell_map_for_architecture`
#: knows how to build, in the order they are swept by ``klt synthesize``'s
#: ``arithmetic.adders: "auto"`` (cheapest structure first).
ARCHITECTURES: tuple[str, ...] = tuple(_ARCHITECTURE_BUILDERS)


# --------------------------------------------------------------------------
# Cell map -> prefix graph
# --------------------------------------------------------------------------


class PrefixNode:
    """One node of a legalised prefix graph.

    ``(msb, lsb)`` is the bit range this node's ``(G, P)`` pair covers;
    ``upper``/``lower`` are the two input nodes (both ``None`` for a diagonal
    node, which is just the bitwise ``(g_i, p_i)`` pair); ``level`` is the
    node's logic depth in prefix cells (``0`` for a diagonal node).
    """

    __slots__ = ("msb", "lsb", "upper", "lower", "level")

    def __init__(
        self,
        msb: int,
        lsb: int,
        upper: tuple[int, int] | None,
        lower: tuple[int, int] | None,
        level: int,
    ) -> None:
        self.msb = msb
        self.lsb = lsb
        self.upper = upper
        self.lower = lower
        self.level = level

    @property
    def key(self) -> tuple[int, int]:
        return (self.msb, self.lsb)

    @property
    def is_bitwise(self) -> bool:
        return self.msb == self.lsb

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"PrefixNode({self.msb}, {self.lsb}, level={self.level})"


class PrefixGraph:
    """A validated, topologically-ordered prefix graph plus its metrics."""

    def __init__(self, width: int, nodes: list[PrefixNode]) -> None:
        self.width = width
        self.nodes = nodes
        self.by_key = {node.key: node for node in nodes}

    @property
    def prefix_cells(self) -> int:
        """Number of real prefix cells (the diagonal is free wiring)."""
        return sum(1 for node in self.nodes if not node.is_bitwise)

    @property
    def logic_levels(self) -> int:
        """Depth, in prefix cells, of the deepest carry this adder needs."""
        return max(self.by_key[(i, 0)].level for i in range(self.width))

    @property
    def max_fanout(self) -> int:
        """Largest number of prefix cells driven by any single node -- the
        structural proxy for the loading a real cell library will have to
        buffer (Sklansky's weakness, Kogge-Stone's advantage)."""
        counts: dict[tuple[int, int], int] = {}
        for node in self.nodes:
            for parent in (node.upper, node.lower):
                if parent is not None:
                    counts[parent] = counts.get(parent, 0) + 1
        return max(counts.values()) if counts else 0

    def metrics(self) -> dict[str, int]:
        return {
            "prefix_cells": self.prefix_cells,
            "logic_levels": self.logic_levels,
            "max_fanout": self.max_fanout,
        }


def _validate_cell_map_row(row: Any, row_index: int, width: int) -> list[int]:
    if not isinstance(row, list) or len(row) != width:
        raise ArithGenError(
            f"cell_map row {row_index} must be a list of exactly {width} entries "
            "(the matrix must be square)"
        )
    out_row: list[int] = []
    for j, entry in enumerate(row):
        if isinstance(entry, bool):
            entry = int(entry)
        if entry not in (0, 1):
            raise ArithGenError(
                f"cell_map[{row_index}][{j}] must be 0 or 1 (got {entry!r})"
            )
        if j > row_index and entry:
            raise ArithGenError(
                f"cell_map[{row_index}][{j}] is set above the diagonal -- a prefix "
                "node (i, j) requires i >= j"
            )
        out_row.append(int(entry))
    if out_row[row_index] != 1:
        raise ArithGenError(
            f"cell_map[{row_index}][{row_index}] must be 1 -- every bit position's own "
            "(g, p) pair always exists"
        )
    return out_row


def validate_cell_map(cell_map: Any) -> list[list[int]]:
    """Validate an externally-supplied cell map and return it normalised to
    a list-of-lists of ``0``/``1`` ints.

    Rejects (naming the offending entry): a non-square/ragged matrix, a
    non-0/1 entry, a clear diagonal entry, a set entry in the strict upper
    triangle, and an incomplete column ``0``. These are *structural*
    requirements -- wiring legality is checked separately by
    :func:`build_prefix_graph`.
    """
    if not isinstance(cell_map, list) or not cell_map:
        raise ArithGenError("cell_map must be a non-empty list of rows")
    width = len(cell_map)
    if width > MAX_WIDTH:
        raise ArithGenError(f"cell_map width must be <= {MAX_WIDTH} (got {width})")
    normalized = [
        _validate_cell_map_row(row, i, width) for i, row in enumerate(cell_map)
    ]
    for i, row in enumerate(normalized):
        if row[0] != 1:
            raise ArithGenError(
                f"cell_map[{i}][0] must be 1 -- the adder needs the carry out "
                f"of bit {i}, i.e. the prefix node ({i}, 0)"
            )
    return normalized


def build_prefix_graph(cell_map: Any) -> PrefixGraph:
    """Legalise a cell map into a wired, topologically-ordered
    :class:`PrefixGraph`.

    Wiring rule (the standard one, see :mod:`klayout_tools.arith_gen`): node
    ``(i, j)`` with ``i > j`` takes its upper input from ``(i, k)`` where
    ``k`` is the smallest column strictly greater than ``j`` that is set in
    row ``i`` (the diagonal guarantees one exists), and its lower input from
    ``(k - 1, j)``. A missing lower input makes the map **illegal** and
    raises :class:`ArithGenError` naming both nodes -- this module never
    silently inserts the missing cell, because doing so would mean the
    emitted Verilog no longer matches the cell map the caller handed in.

    Returns nodes ordered by ``(level, msb, lsb)``, which is both a valid
    topological order (a node's level is strictly greater than either
    input's) and a stable emission order, so the generated Verilog is
    byte-identical across runs.
    """
    normalized = validate_cell_map(cell_map)
    width = len(normalized)

    wiring: dict[tuple[int, int], tuple[tuple[int, int], tuple[int, int]] | None] = {}
    for i in range(width):
        for j in range(i + 1):
            if not normalized[i][j]:
                continue
            if i == j:
                wiring[(i, j)] = None
                continue
            upper_k = next(k for k in range(j + 1, i + 1) if normalized[i][k])
            lower = (upper_k - 1, j)
            if not normalized[lower[0]][lower[1]]:
                raise ArithGenError(
                    f"illegal cell map: prefix node ({i}, {j}) needs its lower "
                    f"input ({lower[0]}, {lower[1]}), which the map does not "
                    "contain"
                )
            wiring[(i, j)] = ((i, upper_k), lower)

    levels: dict[tuple[int, int], int] = {}

    def _level(key: tuple[int, int]) -> int:
        cached = levels.get(key)
        if cached is not None:
            return cached
        parents = wiring[key]
        value = (
            0 if parents is None else 1 + max(_level(parents[0]), _level(parents[1]))
        )
        levels[key] = value
        return value

    nodes = [
        PrefixNode(
            msb=key[0],
            lsb=key[1],
            upper=None if parents is None else parents[0],
            lower=None if parents is None else parents[1],
            level=_level(key),
        )
        for key, parents in wiring.items()
    ]
    nodes.sort(key=lambda node: (node.level, node.msb, node.lsb))
    return PrefixGraph(width, nodes)
