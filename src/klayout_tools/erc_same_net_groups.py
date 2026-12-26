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
is derived from the same label matches ``nets[]`` reports, so it is never an
input to a finding, a roll-up or an exit code.
"""

from __future__ import annotations

from typing import Any

from .erc_ties import _declared_same_net_pairs, _same_net_group_ids


def same_net_groups(
    nets_decl: list[dict[str, Any]], clusters_by_name: dict[str, set[int]]
) -> list[dict[str, Any]]:
    """The ``same_net_groups`` entries of a run.

    ``clusters_by_name`` maps each declared name to the ``cluster_id`` set
    of its labelled islands -- the matches ``nets[].matched_islands`` counts.
    One entry per ``same_net_as`` group (the transitive closure
    :func:`~klayout_tools.erc_ties._same_net_group_ids` computes, so two or
    more members), in the spec order of each group's first-declared member.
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
    pairs = _declared_same_net_pairs(nets_decl)
    if not pairs:
        return []
    group_by_name = _same_net_group_ids(nets_decl, pairs)
    by_group: dict[int, list[str]] = {}
    for decl in nets_decl:
        by_group.setdefault(group_by_name[decl["name"]], []).append(decl["name"])
    groups: list[dict[str, Any]] = []
    for members in by_group.values():
        if len(members) < 2:
            continue
        by_island: dict[int, list[str]] = {}
        for name in members:
            for cluster in clusters_by_name[name]:
                by_island.setdefault(cluster, []).append(name)
        islands = sorted(by_island.values())
        groups.append(
            {"members": members, "island_count": len(islands), "islands": islands}
        )
    return groups
