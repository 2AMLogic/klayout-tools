"""The ``same_net_groups`` disclosure of a ``klt erc`` report (issue #11204).

``nets[].matched_islands`` (issue #2497) counts the islands carrying one
declared label, and ``erc.expected_short_missing`` (issue #2463) reports a
declared ``nets[].same_net_as`` pair that shares no island. Neither states
how many islands a tied group falls into or which of its names share one.
When the conductor joining a group is broken, every name still reports
``matched_islands: 1`` and each unsatisfied pair its own finding, so a
two-island group and a three-island group read alike; and because a pair is
satisfied by sharing any *one* island, a split group can be ``clean``.

Every report therefore carries ``same_net_groups``: one entry per declared
group, whether or not it produced a finding, naming its members, the number
of distinct labelled islands across them and the members on each island. It
is never an input to a finding, a roll-up or an exit code.

Membership is read from the exact label strings on each extracted island,
not from ``Net.expanded_name()``. That display name comma-joins the labels
and generates ``$N`` for an island carrying none, so splitting it cannot tell
one text ``A,B`` from the two texts ``A`` and ``B``, or a drawn ``$1`` from
an unlabelled island -- and this report states positively which names are
joined.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any


def _island_label_texts(
    l2n: Any, circuit: Any, roles: Iterable[str]
) -> Iterator[set[str]]:
    """The exact label strings on each labelled island of ``circuit``, over
    every ``stackup`` role in ``roles`` that registered a label layer (see
    :func:`~klayout_tools.erc.register_label_layer`)."""
    indexes = [l2n.layer_index(f"{role}_label") for role in roles]
    label_layers = [index for index in indexes if index is not None]
    for net in circuit.each_net():
        # ``name`` is empty for an island carrying no label text.
        if net.cluster_id == 0 or not net.name:
            continue
        yield {
            text.string
            for index in label_layers
            for text in l2n.texts_of_net(net, index, False).each()
        }


def same_net_groups(
    l2n: Any, circuit: Any, roles: Iterable[str], group_ids: dict[str, int]
) -> list[dict[str, Any]]:
    """The ``same_net_groups`` entries of a run.

    ``group_ids`` maps each declared name, in spec order, to its intended-net
    group (:func:`~klayout_tools.erc_ties._same_net_group_ids`, the
    transitive closure of ``same_net_as``). One entry per group of two or
    more members, in the spec order of each group's first-declared member.
    ``[]`` when the spec declares no ``same_net_as``.

    - ``members``: the group's names in spec order. A name on no island
      matched no labelled geometry; it is kept here rather than dropped.
    - ``island_count``: the distinct islands across all members -- one a
      name shares with another counts once, and a name with several islands
      contributes each.
    - ``islands``: the member names on each island, in spec order within an
      island, the islands sorted by those names so the order never depends
      on a run's ``cluster_id`` numbering.

    So ``island_count == 1`` with ``islands == [members]`` is the positive
    statement that the group is one net; a count above one says how many it
    falls into, and which names are still joined.
    """
    members: dict[int, list[str]] = {}
    for name, group_id in group_ids.items():
        members.setdefault(group_id, []).append(name)
    tied = {gid: names for gid, names in members.items() if len(names) > 1}
    if not tied:
        return []
    islands: dict[int, list[list[str]]] = {gid: [] for gid in tied}
    spec_order = {name: i for i, name in enumerate(group_ids)}
    for texts in _island_label_texts(l2n, circuit, roles):
        on_island: dict[int, list[str]] = {}
        for name in sorted(texts & spec_order.keys(), key=spec_order.__getitem__):
            on_island.setdefault(group_ids[name], []).append(name)
        for gid, names in on_island.items():
            if gid in tied:
                islands[gid].append(names)
    return [
        {
            "members": names,
            "island_count": len(islands[gid]),
            "islands": sorted(islands[gid]),
        }
        for gid, names in tied.items()
    ]
