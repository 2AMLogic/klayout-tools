"""Resolving the nets a ``hints.same_nets`` pair names (issues #499, #5322).

Split out of ``lvs.py`` to keep that file under its size-ratchet ceiling.
``lvs._apply_hints`` hands this module the request's pairs and asserts what
comes back on the comparer.
"""

from __future__ import annotations

from typing import Any

import klayout.db as kdb

from .lvs_base import LvsError

#: The leading character of ``Net.expanded_name()`` for a net that carries no
#: name: KLayout renders such a net as ``"$<cluster id>"`` (issue #5322).
_ANONYMOUS_NET_PREFIX = "$"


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
    """Resolves the layout names of one request's ``hints.same_nets`` pairs
    against one layout circuit (issue #5322).

    A stored name is tried first and always wins, so a net literally named
    ``"$17"`` is bound in preference to an unnamed net that merely displays
    as ``"$17"``. A dollar-prefixed name that misses is then resolved to the
    unnamed net whose expanded name it is: exactly one binds it, none is a
    miss, and more than one is an ambiguous request (:class:`LvsError`).
    The unnamed-net index is built on the first such miss and reused for
    every later pair -- a large array supplies thousands.
    """

    def __init__(self, circuit: kdb.Circuit) -> None:
        self._circuit = circuit
        self._unnamed_nets: dict[str, list[kdb.Net]] | None = None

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


def resolve_same_nets_hints(
    same_nets: Any, layout_circuit: kdb.Circuit, reference_circuit: kdb.Circuit
) -> list[tuple[kdb.Net, kdb.Net]]:
    """The ``(layout net, reference net)`` pairs ``hints.same_nets`` declares.

    Each entry is ``[layout_net_name, reference_net_name]``. A layout name is
    resolved through :class:`_SameNetsLayoutLookup`; a reference name is
    looked up by stored name only. An entry that is not such a pair, or a
    name that resolves to no net on its side, is a malformed request
    (:class:`LvsError`), not a silent no-op -- a typo'd hint should be
    visible, not swallowed.
    """
    layout_nets = _SameNetsLayoutLookup(layout_circuit)
    pairs: list[tuple[kdb.Net, kdb.Net]] = []
    for entry in same_nets:
        if not isinstance(entry, list) or len(entry) != 2:
            raise LvsError(
                "hints.same_nets entries must be [layout_net, reference_net]"
            )
        layout_name, reference_name = entry
        net_a = layout_nets.resolve(layout_name)
        if net_a is None:
            raise LvsError(f"hints.same_nets: layout net '{layout_name}' not found")
        net_b = reference_circuit.net_by_name(reference_name)
        if net_b is None:
            raise LvsError(
                f"hints.same_nets: reference net '{reference_name}' not found"
            )
        pairs.append((net_a, net_b))
    return pairs
