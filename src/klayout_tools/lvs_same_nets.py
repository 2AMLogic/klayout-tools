"""Resolving the nets a ``hints.same_nets`` pair names (issues #499, #5322).

Split out of ``lvs.py`` to keep that file under its size-ratchet ceiling.
``lvs._apply_hints`` hands this module the request's hints, and it asserts the
pairs on the comparer.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping
from operator import itemgetter
from typing import Any

import klayout.db as kdb

from .lvs_base import LvsError

#: The leading character of ``Net.expanded_name()`` for a net that carries no
#: name: KLayout renders such a net as ``"$<cluster id>"`` (issue #5322).
_ANONYMOUS_NET_PREFIX = "$"

#: Issue #11197: how far, in um, a position selector's ``at_um`` may sit from a
#: drawn label's anchor point on either axis. Half of the open PDKs' 1 nm
#: database unit: it absorbs float round-off in a caller's placement
#: arithmetic without reaching the neighbouring grid point.
_AT_UM_TOLERANCE = 5e-4

#: Bound on a selector coordinate; the comparison also rejects NaN/Infinity,
#: which Python's JSON reader accepts.
_AT_UM_LIMIT = 1e12


def _unnamed_nets_by_expanded_name(circuit: kdb.Circuit) -> dict[str, list[kdb.Net]]:
    """Index the unnamed nets of ``circuit`` by ``Net.expanded_name()``.

    An unnamed net (empty ``name``, positive ``cluster_id``) displays as
    ``"$<cluster id>"``, which is how inline extraction leaves every net no
    drawn label reached. ``Circuit.net_by_name`` cannot find those nets: the
    placeholder is a display string, not a stored name. A net whose cluster
    ID is ``0`` is skipped -- ``"$0"`` is KLayout's "no cluster" spelling and
    identifies nothing. Several nets can share one cluster ID in a netlist
    built through the API, so every value is a list.
    """
    index: dict[str, list[kdb.Net]] = {}
    for net in circuit.each_net():
        if not net.name and net.cluster_id > 0:
            index.setdefault(net.expanded_name(), []).append(net)
    return index


class _SameNetsLayoutLookup:
    """Resolves the layout side of one request's ``hints.same_nets`` pairs
    against one layout circuit (issues #5322, #11197).

    A stored name is tried first and always wins, so a net literally named
    ``"$17"`` is bound in preference to an unnamed net that merely displays
    as ``"$17"``. A dollar-prefixed name that misses is then resolved to the
    unnamed net whose expanded name it is: exactly one binds it, none is a
    miss, and more than one is an ambiguous request (:class:`LvsError`).
    The unnamed-net index is built on the first such miss and reused for
    every later pair -- a large array supplies thousands.

    A position selector (:meth:`resolve_at`) picks one of several nets that
    share a stored name by where its label is drawn. ``label_positions`` is
    inline extraction's ``{cluster id: [{"x_um", "y_um", ...}]}`` map, or
    ``None`` for a layout that has none (``layout.netlist``).
    """

    def __init__(
        self,
        circuit: kdb.Circuit,
        label_positions: Mapping[int, list[dict[str, Any]]] | None = None,
    ) -> None:
        self._circuit = circuit
        self._label_positions = label_positions
        self._unnamed_nets: dict[str, list[kdb.Net]] | None = None
        #: stored name -> ``(x_um, y_um, net)`` per drawn label, sorted by x.
        self._labels: dict[str, list[tuple[float, float, kdb.Net]]] | None = None

    def resolve_at(self, selector: Mapping[str, Any]) -> kdb.Net:
        """The one net named ``selector["net"]`` with a drawn label at
        ``selector["at_um"]``; no such net, or several, is an
        :class:`LvsError`."""
        name, x, y = _parse_position_selector(selector)
        where = f"layout net '{name}' at ({x}, {y}) um"
        if self._label_positions is None:
            raise LvsError(
                f"hints.same_nets: cannot select {where}: a position selector "
                "needs the drawn label positions of an inline layout.file "
                "extraction, and request.layout.netlist has none"
            )
        if self._labels is None:
            self._labels = _labels_by_net_name(self._circuit, self._label_positions)
        labels = self._labels.get(name, [])
        found: dict[int, kdb.Net] = {}
        start = bisect_left(labels, x - _AT_UM_TOLERANCE, key=itemgetter(0))
        for index in range(start, len(labels)):
            label_x, label_y, net = labels[index]
            if label_x > x + _AT_UM_TOLERANCE:
                break
            if abs(label_y - y) <= _AT_UM_TOLERANCE:
                found[id(net)] = net
        if not found:
            raise LvsError(
                f"hints.same_nets: {where} not found: no net of that name in "
                f"circuit '{self._circuit.name}' has a drawn label there"
            )
        if len(found) > 1:
            raise LvsError(
                f"hints.same_nets: {where} is ambiguous: {len(found)} nets of "
                f"that name in circuit '{self._circuit.name}' have a drawn "
                "label there"
            )
        return next(iter(found.values()))

    def resolve(self, name: str) -> kdb.Net | None:
        net = self._circuit.net_by_name(name)
        if net is not None or not name.startswith(_ANONYMOUS_NET_PREFIX):
            return net
        if self._unnamed_nets is None:
            self._unnamed_nets = _unnamed_nets_by_expanded_name(self._circuit)
        candidates = self._unnamed_nets.get(name, [])
        if len(candidates) > 1:
            raise LvsError(
                f"hints.same_nets: layout net '{name}' is ambiguous: "
                f"{len(candidates)} unnamed nets of circuit "
                f"'{self._circuit.name}' share this expanded name"
            )
        return candidates[0] if candidates else None


def _labels_by_net_name(
    circuit: kdb.Circuit, label_positions: Mapping[int, list[dict[str, Any]]]
) -> dict[str, list[tuple[float, float, kdb.Net]]]:
    """Index every drawn label of ``circuit``'s named nets by the net's stored
    name, each list sorted by x."""
    index: dict[str, list[tuple[float, float, kdb.Net]]] = {}
    for net in circuit.each_net():
        if not net.name:
            continue
        for label in label_positions.get(net.cluster_id, ()):
            index.setdefault(net.name, []).append((label["x_um"], label["y_um"], net))
    for labels in index.values():
        labels.sort(key=itemgetter(0, 1))
    return index


def _parse_position_selector(selector: Mapping[str, Any]) -> tuple[str, float, float]:
    """``(net, x_um, y_um)`` of a ``{"net": ..., "at_um": [x, y]}`` selector."""
    name, at_um = selector.get("net"), selector.get("at_um")
    if (
        set(selector) != {"net", "at_um"}
        or not isinstance(name, str)
        or not name
        or not isinstance(at_um, list)
        or len(at_um) != 2
        or not all(
            type(value) in (int, float) and -_AT_UM_LIMIT < value < _AT_UM_LIMIT
            for value in at_um
        )
    ):
        raise LvsError(
            'hints.same_nets: a position selector must be {"net": <layout net '
            f'name>, "at_um": [x, y]}} -- got {dict(selector)!r}'
        )
    return name, at_um[0], at_um[1]


def resolve_same_nets_hints(
    same_nets: Any,
    layout_circuit: kdb.Circuit,
    reference_circuit: kdb.Circuit,
    label_positions: Mapping[int, list[dict[str, Any]]] | None = None,
) -> list[tuple[kdb.Net, kdb.Net]]:
    """The ``(layout net, reference net)`` pairs ``hints.same_nets`` declares,
    one per entry and in declaration order.

    Each entry is ``[layout, reference_net_name]``, where ``layout`` is a net
    name or a ``{"net", "at_um"}`` position selector (issue #11197). Layout
    nets are resolved through :class:`_SameNetsLayoutLookup`; a reference name
    is looked up by stored name only. An entry that is not such a pair, or one
    that resolves to no net on its side, is a malformed request
    (:class:`LvsError`), not a silent no-op -- a typo'd hint should be
    visible, not swallowed.

    Two entries that pair *different* layout nets of one name with one
    reference net are refused too: the report tells the pairs apart by those
    two names, so one of the refusals would go unreported.
    """
    layout_nets = _SameNetsLayoutLookup(layout_circuit, label_positions)
    pairs: list[tuple[kdb.Net, kdb.Net]] = []
    bound: dict[tuple[str, str], int] = {}
    for entry in same_nets:
        if not isinstance(entry, list) or len(entry) != 2:
            raise LvsError(
                "hints.same_nets entries must be [layout_net, reference_net]"
            )
        layout_name, reference_name = entry
        if isinstance(reference_name, dict):
            raise LvsError(
                "hints.same_nets: only the layout side of an entry takes a "
                "position selector; name the reference net as a string"
            )
        net_a = (
            layout_nets.resolve_at(layout_name)
            if isinstance(layout_name, dict)
            else layout_nets.resolve(layout_name)
        )
        if net_a is None:
            raise LvsError(f"hints.same_nets: layout net '{layout_name}' not found")
        net_b = reference_circuit.net_by_name(reference_name)
        if net_b is None:
            raise LvsError(
                f"hints.same_nets: reference net '{reference_name}' not found"
            )
        key = (net_a.expanded_name(), net_b.expanded_name())
        if bound.setdefault(key, net_a.cluster_id) != net_a.cluster_id:
            raise LvsError(
                f"hints.same_nets: two entries pair different layout nets named "
                f"'{key[0]}' with reference net '{reference_name}'; a reference "
                "net can match only one of them"
            )
        pairs.append((net_a, net_b))
    return pairs


def declare_same_nets_hints(
    comparer: kdb.NetlistComparer,
    hints: Mapping[str, Any],
    layout_circuit: kdb.Circuit,
    reference_circuit: kdb.Circuit,
    label_positions: Mapping[int, list[dict[str, Any]]] | None = None,
) -> list[tuple[str, str]]:
    """Assert every ``hints.same_nets`` pair on ``comparer`` with
    ``must_match=True``, returning the pairs as ``(layout, reference)``
    ``Net.expanded_name()`` tuples in declaration order."""
    declared: list[tuple[str, str]] = []
    for net_a, net_b in resolve_same_nets_hints(
        hints.get("same_nets") or [],
        layout_circuit,
        reference_circuit,
        label_positions,
    ):
        comparer.same_nets(layout_circuit, reference_circuit, net_a, net_b, True)
        declared.append((net_a.expanded_name(), net_b.expanded_name()))
    return declared
