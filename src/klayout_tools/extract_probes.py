"""``klt extract --probe``: the point-to-net query itself (issue #2986).

Split out of ``extract.py`` (which is size-ratcheted) when issue #10207 made
the probe rows feed the ``probe:`` net selectors as well as the report: the
evaluation now runs once, before the parasitics pass, and ``extract.py``
reads the same rows for ``probes[]``. The FinFET path builds the same rows
on its own conductors (issue #10828). Nothing here depends on the caller.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .extract_base import ExtractError, spice_safe_net_name
from .extract_detect_diode_near_miss import _extraction_deck_name

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck
    from .decks.finfet import FinFETExtractionDeck
    from .extract_finfet import _Layers


def _probe_regions(
    role: str,
    poly: kdb.Region,
    nwell: kdb.Region,
    tap: kdb.Region | None,
    metals: list[kdb.Region],
) -> list[kdb.Region]:
    """The conductor region(s) a ``--probe`` ``layer`` ``role`` addresses --
    the same role -> region pairing ``_label_probe_targets`` (in
    :mod:`klayout_tools.extract`) uses for labels (``well`` ->
    ``nwell``/``tap``, ``poly``, ``metal<i>``). ``tap`` is ``None`` for a
    deck that registers no tap conductor."""
    if role == "well":
        return [nwell] if tap is None else [nwell, tap]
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
    tap: kdb.Region | None,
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
    resolved through. ``tap`` is ``None`` for a deck with no tap conductor
    (the FinFET path, :func:`_extend_finfet_probes`).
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


def _extend_finfet_probes(
    l2n: kdb.LayoutToNetlist,
    netlist: kdb.Netlist,
    top_cell: kdb.Cell,
    probes: Sequence[Mapping[str, Any]],
    probe_results: list[dict[str, Any]] | None,
    layout: kdb.Layout,
    layers: _Layers,
) -> None:
    """Append the ``--probe`` rows of a FinFET run to ``probe_results``.

    The FinFET path of ``klt extract --probe`` (issue #10828): the planar
    evaluation (:func:`_evaluate_probes`) on the conductors ``_Layers``
    registered, so a probe reads the connectivity ``klt lvs`` compares with
    -- the gate with the deck's gate cut subtracted, ``LIG`` landing on it,
    ``LIG``/``LISD`` overlap conducting. As on the planar path, nothing is
    appended without probes or without a list to fill.

    ``poly`` addresses that cut gate region, so two fingers that share a
    column across a row boundary are two nets where ``klt erc``, reading the
    raw gate layer, reports one gate; ``well`` is the n-well, a FinFET deck
    registering no tap conductor; ``metal<i>`` is the deck's metals,
    ``metal0`` being the level ``contact`` lands on. The local interconnects
    are not roles: a gate reached only through them probes as the net they
    join it to.

    ``netlist`` is read after its purge, so an unlabelled dummy gate -- no
    channel, nothing on it -- has no net left to find and reports
    ``found: false``, exactly like empty space; a gate over a channel is
    kept by its own gate terminal.
    """
    if probes and probe_results is not None:
        probe_results.extend(
            _evaluate_probes(
                l2n,
                netlist.circuit_by_name(top_cell.name),
                probes,
                layout.dbu,
                layers.gate,
                layers.well,
                None,
                layers.metals,
            )
        )


def _flat_probe_copy(layout: kdb.Layout, top_cell: kdb.Cell) -> kdb.Layout:
    """A copy of ``layout`` with ``top_cell`` flattened, for :func:`_finfet_probes`.

    ``--def-net-names`` reads shape properties from ``top_cell`` and its direct
    child cells only (:func:`~klayout_tools.extract_abstract._def_net_name_probes`),
    so properties drawn deeper are cleared first: flattening would otherwise
    bring them into range and name a probed net differently from the run.
    """
    flat = layout.dup()
    top = flat.cell(top_cell.cell_index())
    near = {top.cell_index(), *(inst.cell_index for inst in top.each_inst())}
    for index in set(top.called_cells()) - near:
        for layer in flat.layer_indexes():
            for shape in flat.cell(index).shapes(layer).each():
                shape.prop_id = 0
    top.flatten(True)
    return flat


def _finfet_probes(
    extract: Callable[..., Any],
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: FinFETExtractionDeck,
    options: Mapping[str, Any],
) -> dict[str, Any]:
    """The ``probes`` / ``probe_results`` arguments of the FinFET run over
    ``top_cell``, answering the probes here when that run cannot.

    A top cell that places no child cell is probed on the run's own graph
    (:func:`_extend_finfet_probes`). One that does is extracted
    hierarchically, where the point-to-net query has no sound answer: a net
    inside a child carries an id from its own circuit, which collides with
    unrelated ``nets[].net_id`` values, and the purge can remove the
    instances that tell a child's placements apart. Those probes are answered
    by ``extract`` on a flattened copy of the layout, so they find what a
    flattened file's probes find, and the run itself gets none. The test is
    the layout's own instances, not the netlist's circuits, which the purge
    changes.

    A flattened copy's ``cluster_id`` is returned negated: it tells the rows
    of ``probes[]`` apart and must not be joined to ``nets[]``, which lists
    the selected circuit of the hierarchical run. Its ``$N`` placeholders are
    a second numbering too, and the same ``$N`` in ``devices[]`` can be
    another net, so an unnamed net is returned as ``net: null`` with
    ``found: true``. The copy takes the options ``klt extract`` can combine
    with ``--probe``; see :func:`_flat_probe_copy` for ``--def-net-names``.
    """
    probes = options.get("probes") or ()
    results = options.get("probe_results")
    if not probes or results is None or not top_cell.child_instances():
        return {"probes": probes, "probe_results": results}
    flat = _flat_probe_copy(layout, top_cell)
    rows: list[dict[str, Any]] = []
    held: list[kdb.LayoutToNetlist] = []
    extract(
        flat,
        flat.cell(top_cell.cell_index()),
        deck,
        _extraction_deck_name(deck) or "finfet",
        None,
        def_net_names=bool(options.get("def_net_names", False)),
        declared_pins=options.get("declared_pins"),
        probes=probes,
        probe_results=rows,
        extractor_out=held,
    )
    for row in rows:
        if row["found"]:
            circuit = held[0].netlist().circuit_by_name(top_cell.name)
            if not circuit.net_by_cluster_id(row["cluster_id"]).name:
                row["net"] = None
            row["cluster_id"] = -row["cluster_id"]
    results.extend(rows)
    return {}
