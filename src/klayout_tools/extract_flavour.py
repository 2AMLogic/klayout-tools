"""Per-gate MOS-flavour island claiming for ``klt extract`` (issue #5301).

Split out of ``extract.py`` to keep it under its file-size ceiling. A move,
not a rewrite of the claim test; ``extract.py`` re-exports both names.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .decks import MOSFlavour

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


def _flavour_claims_island(
    island: kdb.Region,
    flavour: MOSFlavour,
    marker_region: kdb.Region,
    and_regions: list[kdb.Region],
    not_regions: list[kdb.Region],
    nwell: kdb.Region,
) -> bool:
    """Whether ``flavour`` claims the active ``island``: it touches the
    flavour's ``marker`` and every ``and_markers`` layer, touches no
    ``not_markers`` layer, and (``nfet_only``) lies outside the well."""
    return (
        not island.interacting(marker_region).is_empty()
        and all(not island.interacting(r).is_empty() for r in and_regions)
        and all(island.interacting(r).is_empty() for r in not_regions)
        and not (flavour.nfet_only and not island.interacting(nwell).is_empty())
    )


def _flavour_split_island(
    island: kdb.Region,
    gates_region: kdb.Region,
    flavour: MOSFlavour,
    marker_region: kdb.Region,
    and_regions: list[kdb.Region],
    not_regions: list[kdb.Region],
    nwell: kdb.Region,
) -> tuple[kdb.Region, kdb.Region]:
    """Split an active ``island`` into ``(claimed, remaining)`` per *gate*
    (issue #5301). A gate (``poly & island`` component) is claimed by
    ``flavour`` under the :func:`_flavour_claims_island` test applied to the
    gate area, so a marker ending inside diffusion shared with a neighbouring
    gate does not flip that neighbour. Shared source/drain diffusion stays in
    both halves. An island with no gate falls back to the island-level test;
    a wholly covered/uncovered island returns the whole island on one side.

    ``gates_region`` is the caller-precomputed ``active & poly`` gate area
    (issue #5893 -- per-island whole-chip intersections dominated
    ``device_extraction``); its merged components are per-island, so the
    ones interacting with ``island`` are exactly ``island & poly`` merged.
    The other region arguments are used coverage-only, so callers may pass
    them merged (and do).
    """
    import klayout.db as kdb

    # Wholly inside the marker, with a claim test that carries no
    # and/not/`nfet_only` modifier (it reduces to "the gate touches the
    # marker"): every gate of the island touches the marker too, so the
    # per-gate walk below can only return the whole island as claimed --
    # return that directly, before any gate geometry is built. Issue
    # #5893: on gf180mcu the `Dualgate` 55/0 flavour covers a routed
    # block's entire core, and the per-island gate intersection cost ~300
    # of ~360 device-extraction seconds on the 166 KB ttgf0p2
    # PAL_TOP_WRAPPER layout. The flags are tested before the subtract, so
    # flavours with modifiers (e.g. sky130 native-Vt) pay nothing.
    if (
        not flavour.and_markers
        and not flavour.not_markers
        and not flavour.nfet_only
        and (island - marker_region).is_empty()
    ):
        return island, kdb.Region()
    # `gates_region` is the deck's `(active & poly)` gate area, precomputed
    # by the caller (issue #5893): intersecting the whole-chip poly with
    # every island separately repeated one whole-chip boolean per island.
    # The region's components are merged per island already -- islands are
    # disjoint and every gate lies inside one island -- so the components
    # that interact with `island` are exactly `(island & poly).merged()`.
    gates = [kdb.Region(c) for c in gates_region.interacting(island).each()]
    if not gates:
        if _flavour_claims_island(
            island, flavour, marker_region, and_regions, not_regions, nwell
        ):
            return island, kdb.Region()
        return kdb.Region(), island
    claimed_gates = kdb.Region()
    unclaimed_gates = kdb.Region()
    for gate in gates:
        if _flavour_claims_island(
            gate, flavour, marker_region, and_regions, not_regions, nwell
        ):
            claimed_gates += gate
        else:
            unclaimed_gates += gate
    if unclaimed_gates.is_empty() and not claimed_gates.is_empty():
        return island, kdb.Region()
    if claimed_gates.is_empty():
        return kdb.Region(), island
    return island - unclaimed_gates, island - claimed_gates


# GF180D mos_derivations.lvs closes the marker-touching diffusion before
# taking extents: 0.37 um for nsd_ldmos, 0.29 um for psd_ldmos.
LDMOS_CLOSE_UM = 0.37
LDPMOS_CLOSE_UM = 0.29


def ldmos_recognition_sd(
    claimed: kdb.Region,
    gates: kdb.Region,
    drain_marker: kdb.Region,
    dbu: float,
    *,
    close_um: float = LDMOS_CLOSE_UM,
) -> kdb.Region:
    """Build the foundry's SD measurement region from the claimed diffusion.

    The close bridges gaps up to twice the sizing distance. Subtracting
    the effective gates from each closed polygon's extents leaves a single
    drain between mirrored fingers, which MOS4 apportions across both.
    """
    import klayout.db as kdb

    close = round(close_um / dbu)
    closed = (
        claimed.merged().interacting(drain_marker).sized(close).sized(-close).merged()
    )
    extents = kdb.Region()
    for polygon in closed.each():
        extents.insert(polygon.bbox())
    return extents - gates


def _flavour_mos_regions(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    flavour: MOSFlavour,
    claimed: kdb.Region,
    nwell: kdb.Region,
    poly: kdb.Region,
) -> tuple[
    tuple[kdb.Region, kdb.Region],
    tuple[kdb.Region, kdb.Region],
    tuple[kdb.Region, kdb.Region] | None,
    kdb.Region | None,
]:
    """Split one flavour's claimed active into ``((n_gate, p_gate), (n_sd,
    p_sd), terminals, recognition_sd)``. ``recognition_sd`` is the foundry's
    closed-extents SD region for GF180 LDMOS. ``terminals`` is the physical
    ``(source, drain)`` pair for a ``drain_marker`` flavour, else ``None``.

    ``exclude_layers`` is cut out of ``claimed`` first (#8438). NMOS is
    outside ``nwell``, PMOS inside; ``pfet_only`` is all PMOS. A
    ``drain_marker`` flavour cuts the gate back by the marker and gives the
    marker-covered diffusion to the drain (``ns_ldmos``/``nd_ldmos``).
    Moved here from ``extract.py`` (#8438) to hold its file-size ceiling.
    """
    import klayout.db as kdb

    from ._layout import region as _region

    for layer in flavour.exclude_layers:
        claimed = claimed - _region(layout, top_cell, layer)
    if flavour.pfet_only:
        n_active, p_active = kdb.Region(), claimed
    else:
        n_active, p_active = claimed - nwell, claimed & nwell
    n_gate, p_gate = n_active & poly, p_active & poly
    n_sd, p_sd = n_active - poly, p_active - poly
    if flavour.drain_marker is None:
        return (n_gate, p_gate), (n_sd, p_sd), None, None
    drain_marker = _region(layout, top_cell, flavour.drain_marker)
    n_gate, p_gate = n_gate - drain_marker, p_gate - drain_marker
    gate = n_gate + p_gate
    sd = (claimed - gate).merged()
    source = sd - drain_marker
    drain = sd & drain_marker
    recognition = None
    if flavour.pfet_only:
        recognition = ldmos_recognition_sd(
            claimed, p_gate, drain_marker, layout.dbu, close_um=LDPMOS_CLOSE_UM
        )
        return (n_gate, p_gate), (kdb.Region(), sd), (source, drain), recognition
    if flavour.exclude_layers:
        recognition = ldmos_recognition_sd(claimed, n_gate, drain_marker, layout.dbu)
    return (n_gate, p_gate), (sd, kdb.Region()), (source, drain), recognition


def surviving_flavour_devices(
    claimed: kdb.Region,
    poly: kdb.Region,
    flavour: MOSFlavour,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
) -> kdb.Region:
    """The part of a flavour's ``claimed`` active (already minus its
    ``exclude_layers``, issue #8438) that still yields a device: the gate
    components (cut back by ``drain_marker``) that touch two distinct
    :func:`ldmos_recognition_sd` regions, plus the diffusion they touch.
    Empty when the exclusion removed every device, so the island's marker is
    reported as an unsupported device instead of silently vanishing."""
    import klayout.db as kdb

    from ._layout import region as _region

    marker = _region(layout, top_cell, flavour.drain_marker or flavour.marker)
    gates = (claimed & poly) - marker
    recognition = ldmos_recognition_sd(claimed, gates, marker, layout.dbu).merged()
    sd = (claimed - gates).merged()
    surviving = kdb.Region()
    for component in gates.merged().each():
        gate = kdb.Region(component)
        if len(list(recognition.interacting(gate).each())) < 2:
            continue
        surviving += gate + sd.interacting(gate)
    return surviving


def _extract_flavour_devices(
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    flavour: MOSFlavour,
    regions: tuple[kdb.Region, kdb.Region, kdb.Region, kdb.Region],
    terminals: tuple[kdb.Region, kdb.Region] | None,
    nfet_body: kdb.Region,
    pfet_body: kdb.Region,
    isolation: tuple[list[kdb.Region], list[kdb.Region]] = ([], []),
    recognition_sd: kdb.Region | None = None,
) -> list[kdb.Region]:
    """One flavour's NMOS then PMOS extraction pass. A ``drain_marker``
    flavour (issue #4570) additionally hands KLayout its ``tS``/``tD`` layers
    so source and drain are distinct, ordered terminals.

    ``isolation`` is the ``(isolation_islands, nfet_body_isolated)`` pair of
    the deck's ``substrate_isolation`` split (issue #1128). A flavoured NMOS
    gate whose active component touches island ``i`` gets that island's body
    placeholder as its ``W`` terminal, the same as a default-class NMOS
    (issue #8337), instead of the global ``nfet_body``. Returns the
    gate layers it registered for that split; the caller connects them
    with :func:`connect_flavour_gates`. Empty when no flavoured NMOS gate
    sits in an island. In that case the pass is the single unsplit one.

    A flavour that lists the isolation layer in ``exclude_layers`` (gf180mcu
    ``10v0_asym_n``, issue #8438) has no device left inside any island, so it
    skips the split: a surviving finger whose diffusion was cut at an island
    edge only *touches* the island and must keep the global body, as the
    foundry's ``'W' => sub`` does (``mos_extraction.lvs``).

    ``recognition_sd``, when given, supplies the MOS4 ``SD`` input for the
    flavour's polarity. The ``tS`` and ``tD`` inputs stay physical.
    """
    import klayout.db as kdb

    if deck.substrate_isolation in flavour.exclude_layers:
        isolation = ([], [])
    f_nfet_sd, f_nfet_gate, f_pfet_sd, f_pfet_gate = regions
    nfet_sd = f_nfet_sd
    if recognition_sd is not None:
        if flavour.pfet_only:
            l2n.register(recognition_sd, f"pfet_sd_recognition_{flavour.flavour}")
            f_pfet_sd = recognition_sd
        else:
            l2n.register(recognition_sd, f"nfet_sd_recognition_{flavour.flavour}")
            nfet_sd = recognition_sd
    extra: dict[str, kdb.Region] = {}
    if terminals is not None:
        extra = {"tS": terminals[0], "tD": terminals[1]}
    registered: list[kdb.Region] = []
    if not flavour.pfet_only:
        passes, registered = _isolated_nfet_passes(
            l2n, flavour, (f_nfet_sd, f_nfet_gate), nfet_body, isolation
        )
        for gate, body in passes:
            l2n.extract_devices(
                kdb.DeviceExtractorMOS4Transistor(deck.nfet_class),
                {
                    "SD": nfet_sd,
                    "G": gate,
                    "W": body,
                    **extra,
                },
            )
    if not (flavour.nfet_only and terminals is not None):
        l2n.extract_devices(
            kdb.DeviceExtractorMOS4Transistor(deck.pfet_class),
            {"SD": f_pfet_sd, "G": f_pfet_gate, "W": pfet_body, **extra},
        )
    return registered


def _isolated_nfet_passes(
    l2n: kdb.LayoutToNetlist,
    flavour: MOSFlavour,
    nfet: tuple[kdb.Region, kdb.Region],
    nfet_body: kdb.Region,
    isolation: tuple[list[kdb.Region], list[kdb.Region]],
) -> tuple[list[tuple[kdb.Region, kdb.Region]], list[kdb.Region]]:
    """Split one flavour's NMOS gate by isolation island (issue #8337).

    ``nfet`` is the flavour's ``(sd, gate)`` NMOS pair. Returns ``(passes,
    registered)``: one ``(gate, W)`` pair per extraction pass, and the new
    gate layers. The flavour's NMOS active (``sd + gate``) is partitioned
    with :func:`~klayout_tools.erc_islands.partition_region_by_islands`, the
    component test the default class uses, so a flavoured and a default
    NMOS in one island share one body net. The source/drain layer is not
    split: a diffusion polygon lies in one active component, so each pass
    sees every gate that shares it and KLayout's AS/AD division is
    unchanged.

    With no island, or no flavoured NMOS touching one, the result is the
    single pass ``(gate, nfet_body)`` on the already-registered layer, so
    that path's output does not change.
    """
    import klayout.db as kdb

    from .erc_islands import partition_region_by_islands

    sd, gate = nfet
    islands, bodies = isolation
    all_islands = kdb.Region()
    for island in islands:
        all_islands += island
    active = (sd + gate).merged().interacting(all_islands)
    if active.is_empty() or gate.interacting(active).is_empty():
        return [(gate, nfet_body)], []
    # The broad touch test above includes active just outside a split
    # well at the deep-well boundary. Keep unclaimed gates on the substrate.
    unclaimed, isolated_active = partition_region_by_islands(active, islands)
    name = f"nfet_gate_{flavour.flavour}"
    outside = gate.not_interacting(active - unclaimed)
    l2n.register(outside, f"{name}_substrate_outside")
    passes = [(outside, nfet_body)]
    registered = [outside]
    for index, (island_active, body) in enumerate(
        zip(isolated_active, bodies, strict=True)
    ):
        island_gate = gate.interacting(island_active)
        if island_gate.is_empty():
            continue
        l2n.register(island_gate, f"{name}_iso{index}")
        passes.append((island_gate, body))
        registered.append(island_gate)
    return passes, registered


def connect_flavour_gates(
    l2n: kdb.LayoutToNetlist, gates: list[kdb.Region], poly: kdb.Region
) -> None:
    """Connect the gate layers :func:`_extract_flavour_devices` registered
    for the isolation split to ``poly``. KLayout ties a terminal to the
    exact layer passed to ``extract_devices``, so each one needs its own
    ``connect`` calls (issue #8337, the same reason as #1128's default-class
    split)."""
    for gate in gates:
        l2n.connect(gate)
        l2n.connect(gate, poly)


def apportion_shared_sd(
    l2n: kdb.LayoutToNetlist,
    circuit: kdb.Circuit | None,
    passes: list[tuple[kdb.Region, kdb.Region]],
) -> None:
    """Re-divide shared source/drain AS/AD/PS/PD across extraction passes
    (issue #5311).

    KLayout's MOS extractor divides a diffusion polygon's area and perimeter
    by the number of gates *it was given* touching that polygon. The per-gate
    flavour split (#5301) puts a shared S/D polygon in both a flavour pass and
    the default pass, each seeing only its own gates, so the shared area was
    counted in full for every neighbour. ``passes`` is one ``(gate, sd)``
    region pair per pass (default NMOS/PMOS, then each flavour); a polygon
    touched by gates of two or more passes has its terminal parameters scaled
    by ``gates in this pass / gates in all passes`` -- the value an unsplit
    extraction yields. No-op when no S/D polygon straddles passes.
    """
    if circuit is None:
        return
    mixed = _mixed_sd_region(passes)
    if mixed.is_empty():
        return
    dbu = l2n.internal_layout().dbu
    polygons = list(mixed.each())
    pass_gates = [(g.merged() & g.merged().interacting(mixed)) for g, _sd in passes]
    for device in circuit.each_device():
        found = _owning_pass(pass_gates, device, dbu)
        if found is None:
            continue
        owner, gate = found
        defs = {td.name: td.id() for td in device.device_class().terminal_definitions()}
        if "S" not in defs or "D" not in defs:
            continue
        for polygon in polygons:
            _rescale_for_polygon(
                l2n, device, defs, polygon, gate, pass_gates, passes[owner][1], owner
            )


def _mixed_sd_region(passes: list[tuple[kdb.Region, kdb.Region]]) -> kdb.Region:
    """S/D polygons touched by gates of two or more extraction passes."""
    import klayout.db as kdb

    all_sd = kdb.Region()
    for _g, sd in passes:
        all_sd += sd
    all_sd = all_sd.merged()
    touched = [all_sd.interacting(g) for g, _sd in passes]
    mixed = kdb.Region()
    for i in range(len(touched)):
        for j in range(i + 1, len(touched)):
            mixed += touched[i] & touched[j]
    return mixed.merged()


def _owning_pass(
    pass_gates: list[kdb.Region], device: kdb.Device, dbu: float
) -> tuple[int, kdb.Region] | None:
    """Index of the pass whose gate sits at the device centre, plus that gate."""
    import klayout.db as kdb

    centre = device.trans.disp
    cx, cy = round(centre.x / dbu), round(centre.y / dbu)
    probe = kdb.Region(kdb.Box(cx - 1, cy - 1, cx + 1, cy + 1))
    for k, g in enumerate(pass_gates):
        if not g.interacting(probe).is_empty():
            return k, g.interacting(probe)
    return None


def _rescale_for_polygon(
    l2n: kdb.LayoutToNetlist,
    device: kdb.Device,
    defs: dict[str, int],
    polygon: kdb.Polygon,
    gate: kdb.Region,
    pass_gates: list[kdb.Region],
    owner_sd: kdb.Region,
    owner: int,
) -> None:
    """Scale the terminal params of ``device`` for one shared S/D polygon."""
    import klayout.db as kdb

    dbu = l2n.internal_layout().dbu
    region = kdb.Region(polygon)
    if region.interacting(gate).is_empty():
        return
    counts = [g.interacting(region).count() for g in pass_gates]
    total = sum(counts)
    if total <= counts[owner] or counts[owner] == 0:
        return
    vertex = next(iter(polygon.each_point_hull()))
    net = l2n.probe_net(owner_sd, kdb.DPoint(vertex.x * dbu, vertex.y * dbu))
    if net is None:
        return
    factor = counts[owner] / total
    for term, params in (("S", ("AS", "PS")), ("D", ("AD", "PD"))):
        t_net = device.net_for_terminal(defs[term])
        if t_net is not None and t_net.cluster_id == net.cluster_id:
            for name in params:
                device.set_parameter(name, device.parameter(name) * factor)
            return
