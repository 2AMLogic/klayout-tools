"""``klt extract --probe``: the point-to-net query itself (issue #2986).

Split out of ``extract.py`` (which is size-ratcheted) when issue #10207 made
the probe rows feed the ``probe:`` net selectors as well as the report: the
evaluation now runs once, before the parasitics pass, and ``extract.py``
reads the same rows for ``probes[]``. Nothing here depends on the caller.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .extract_base import ExtractError, spice_safe_net_name

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


def _probe_regions(
    role: str,
    poly: kdb.Region,
    nwell: kdb.Region,
    tap: kdb.Region,
    metals: list[kdb.Region],
) -> list[kdb.Region]:
    """The conductor region(s) a ``--probe`` ``layer`` ``role`` addresses --
    the same role -> region pairing ``_label_probe_targets`` (in
    :mod:`klayout_tools.extract`) uses for labels (``well`` ->
    ``nwell``/``tap``, ``poly``, ``metal<i>``)."""
    if role == "well":
        return [nwell, tap]
    if role == "poly":
        return [poly]
    return [metals[int(role[len("metal") :])]]


def _validate_probes(deck: ExtractionDeck, probes: Sequence[Mapping[str, Any]]) -> None:
    """Refuse a ``--probe`` whose ``layer`` is not one of ``deck``'s roles
    (issue #2986), quoting the available ones the way ``--label-layer`` does."""
    roles = deck.label_layer_roles
    for probe in probes:
        if probe["layer"] not in roles:
            raise ExtractError(
                f"--probe {probe['name']!r}: deck has no layer role "
                f"{probe['layer']!r} (available: {', '.join(roles)})"
            )


def _evaluate_probes(
    l2n: kdb.LayoutToNetlist,
    final_circuit: kdb.Circuit | None,
    probes: Sequence[Mapping[str, Any]],
    dbu: float,
    poly: kdb.Region,
    nwell: kdb.Region,
    tap: kdb.Region,
    metals: list[kdb.Region],
) -> list[dict[str, Any]]:
    """``--probe`` point-to-net results (issue #2986), in request order.

    Runs on the live ``l2n`` after every rename/purge pass, so ``net`` is the
    final ``nets[].name`` and ``cluster_id`` the final ``nets[].net_id``. A
    probe is ``found`` only when the net under the point is one of
    ``final_circuit``'s nets -- empty space, a masked black-box region and a
    floating wire the purge removed all report ``found: false``.

    The same rows resolve ``probe:`` net selectors (issue #10207, see
    :mod:`klayout_tools.extract_netselect`), which is why ``cluster_id`` is
    reported: it, not the displayed ``net``, is the identity a selector is
    resolved through.
    """
    if not probes:
        return []

    import klayout.db as kdb

    final_ids = (
        {net.cluster_id for net in final_circuit.each_net()}
        if final_circuit is not None
        else set()
    )
    results: list[dict[str, Any]] = []
    for probe in probes:
        point = kdb.Point(round(probe["x"] / dbu), round(probe["y"] / dbu))
        net = next(
            (
                hit
                for region in _probe_regions(probe["layer"], poly, nwell, tap, metals)
                if (hit := l2n.probe_net(region, point)) is not None
            ),
            None,
        )
        if net is not None and net.cluster_id not in final_ids:
            net = None
        results.append(
            {
                "name": probe["name"],
                "layer": probe["layer"],
                "x_um": probe["x"],
                "y_um": probe["y"],
                "found": net is not None,
                "net": None
                if net is None
                else spice_safe_net_name(net.expanded_name()),
                "cluster_id": None if net is None else net.cluster_id,
            }
        )
    return results
