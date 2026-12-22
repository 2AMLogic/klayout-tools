"""Resistor-body and split-terminal region geometry for ``klt extract``.

Split out of ``extract_passive_regions.py`` (issue #4312) to keep that module
under its file-size ceiling after ``ResistorDevice.anode_marker`` landed.
``anode_marker`` declares a resistor whose two terminals are two named regions
of one conductor shape, told apart by marker layers -- the gf180mcu eFuse.
:func:`split_terminal_regions` mirrors the PDK's ``efuse_derivations.lvs`` and
decides per conductor shape, so a shape lacking its link, anode or cathode is
not a device.

:func:`resistor_body_region` is a move, not a rewrite. Dependencies are
imported from their defining modules, never back through
``extract_passive_regions.py`` (which re-exports it as
``resistor_body_region``), so the import graph stays one-directional.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from ._layout import region as _region
from .decks import ResistorDevice
from .extract_resistor_well import classify_bodies

if TYPE_CHECKING:
    import klayout.db as kdb


def resistor_body_region(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    resistor: ResistorDevice,
    base: kdb.Region | None = None,
    heads: kdb.Region | None = None,
) -> kdb.Region:
    """Recognise the same resistor body in extraction and ERC (#2204).

    Intersect the body conductor, marker and every required layer, then
    subtract each excluded layer. For ``abutting_heads`` (#2679), start
    from the marker and keep components touching two separate heads.
    Extraction supplies the possibly black-box-masked ``base`` and ``heads``.
    Otherwise read the drawn body conductor and terminal layer directly,
    defaulting the terminal layer to the body layer.

    A split-terminal entry (``anode_marker`` set, #4312) returns the link
    from :func:`split_terminal_regions` instead. An entry declaring ``well``
    (#8355) keeps only whole bodies on its side of the well
    (:func:`~klayout_tools.extract_resistor_well.classify_bodies`).
    """
    if resistor.anode_marker is not None:
        if base is None:
            base = _region(layout, top_cell, resistor.body)
        return split_terminal_regions(layout, top_cell, resistor, base)[1]
    if resistor.topology == "abutting_heads":
        # Issue #2679: the marker *is* the resistive body (sg13g2 polyres);
        # `base` is only the head conductor it abuts.
        body = _region(layout, top_cell, resistor.marker)
    else:
        if base is None:
            base = _region(layout, top_cell, resistor.body)
        body = base & _region(layout, top_cell, resistor.marker)
    for layer in resistor.requires:
        body = body & _region(layout, top_cell, layer)
    for layer in resistor.excludes:
        body = body - _region(layout, top_cell, layer)
    if resistor.topology == "abutting_heads":
        if heads is None:
            heads = _region(
                layout,
                top_cell,
                resistor.terminal if resistor.terminal is not None else resistor.body,
            )
        body = bodies_with_two_heads(body, heads)
    return classify_bodies(layout, top_cell, resistor, body)


def split_terminal_regions(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    resistor: ResistorDevice,
    base: kdb.Region,
) -> tuple[kdb.Region, kdb.Region, kdb.Region, kdb.Region]:
    """``(scope, link, anode, cathode)`` for a split-terminal
    :class:`ResistorDevice` (``anode_marker`` set, issue #4312), mirroring
    gf180mcu's ``efuse_derivations.lvs``.

    ``scope`` is every ``base`` shape lying entirely inside all of the
    entry's ``requires`` layers; ``link`` is ``scope & marker`` less
    ``excludes``; ``anode`` is ``scope & anode_marker`` less the link;
    ``cathode`` is ``scope`` less ``anode_marker`` and ``marker``. Decided per
    shape: one lacking its link, anode or cathode is not a device and
    contributes to none of the four regions.
    """
    import klayout.db as kdb

    assert resistor.anode_marker is not None
    scope_layers = kdb.Region()
    for index, layer in enumerate(resistor.requires):
        region = _region(layout, top_cell, layer).merged()
        scope_layers = region if index == 0 else scope_layers & region
    marker = _region(layout, top_cell, resistor.marker)
    anode_marker = _region(layout, top_cell, resistor.anode_marker)
    excluded = kdb.Region()
    for layer in resistor.excludes:
        excluded += _region(layout, top_cell, layer)

    scope = kdb.Region()
    link = kdb.Region()
    anode = kdb.Region()
    cathode = kdb.Region()
    for polygon in base.merged().inside(scope_layers).each():
        shape = kdb.Region(polygon)
        shape_link = (shape & marker) - excluded
        shape_anode = (shape & anode_marker) - shape_link
        shape_cathode = shape - anode_marker - marker
        if shape_link.is_empty() or shape_anode.is_empty() or shape_cathode.is_empty():
            continue
        scope += shape
        link += shape_link
        anode += shape_anode
        cathode += shape_cathode
    return scope, link, anode, cathode


def subtract_dummy(
    body: kdb.Region,
    split: tuple[kdb.Region, kdb.Region, kdb.Region] | None,
    dummy: kdb.Region,
) -> tuple[kdb.Region, tuple[kdb.Region, kdb.Region, kdb.Region] | None]:
    """``(body - dummy, split)`` with the dummy marker applied (issue #462).

    For a split-terminal device (``split`` is ``(scope, anode, cathode)``) a
    shape whose link lies wholly under ``dummy`` is no device, so it leaves
    scope, anode and cathode alike and stays ordinary conductor; filtering only
    the link would leave its scope cut out and its terminals registered, so its
    connectivity would change with an unrelated live fuse drawn beside it
    (issue #4312). Any other entry (``split`` is ``None``) is just
    ``body - dummy``.
    """
    import klayout.db as kdb

    if split is None:
        return body - dummy, None
    scope, anode, cathode = split
    dead = kdb.Region()
    for polygon in scope.each():
        shape = kdb.Region(polygon)
        if ((body & shape) - dummy).is_empty():
            dead += shape
    return (body - dead) - dummy, (scope - dead, anode - dead, cathode - dead)


def register_resistor(
    l2n: kdb.LayoutToNetlist,
    index: int,
    spec: ResistorDevice,
    body: kdb.Region,
    terminal: kdb.Region,
    active: tuple[int, int],
) -> None:
    """Register a resistor's ``R`` region and, for a plain diffusion resistor,
    its ``C`` region too (issue #9403).

    ``LayoutToNetlist.extract_devices`` takes only regions the netlist owns:
    external regions registered with it, and regions derived from those. A
    poly or metal resistor's terminal *is* the conductor object the caller
    registered under its own name, but a diffusion resistor's heads are an
    intermediate object nothing else registers (the MOS split consumes later
    derivatives of the deck's ``active`` conductor), so that one is
    registered here. A split terminal registers its own in :func:`extract_device`.
    """
    l2n.register(body, f"res{index}_body")
    if spec.anode_marker is None and spec.body == active:
        l2n.register(terminal, f"res{index}_terminals")


def diffusion_terminals(
    resistors: Iterable[
        tuple[
            ResistorDevice,
            kdb.Region,
            kdb.Region,
            tuple[kdb.Region, kdb.Region] | None,
        ]
    ],
    active: tuple[int, int],
) -> kdb.Region:
    """The union of every recognised plain diffusion resistor's ``C`` region
    (issue #9427) -- the entries :func:`register_resistor` registers a
    ``res<index>_terminals`` layer for.

    A head is n+/p+ diffusion with a contact and no gate, exactly the shape
    the diode near-miss detector reports as unrecognised, so the detector
    claims these as geometry an extracted device already explains.
    """
    import klayout.db as kdb

    terminals = kdb.Region()
    for spec, _body, terminal, _split in resistors:
        if spec.anode_marker is None and spec.body == active:
            terminals += terminal
    return terminals


def extract_device(
    l2n: kdb.LayoutToNetlist,
    index: int,
    spec: ResistorDevice,
    body: kdb.Region,
    terminal: kdb.Region,
    split: tuple[kdb.Region, kdb.Region],
) -> None:
    """Register and extract one split-terminal resistor (issue #4312).

    Anode and cathode abut around the link, so each is registered as its own
    layer (and tied to ``contact`` separately by :func:`connect_terminals`).
    ``tA``/``tB`` only name the output layers: KLayout hands ``A``/``B`` to the
    two contacts in geometric order, which turns with the layout's orientation,
    so :func:`orient_terminals` re-points them once the netlist exists.
    """
    import klayout.db as kdb

    anode, cathode = split
    l2n.register(anode, f"res{index}_anode")
    l2n.register(cathode, f"res{index}_cathode")
    l2n.register(terminal, f"res{index}_terminals")
    l2n.extract_devices(
        kdb.DeviceExtractorResistor(spec.name, spec.sheet_rho_ohm_sq),
        {"R": body, "C": terminal, "tA": anode, "tB": cathode},
    )


def _contact_net(
    l2n: kdb.LayoutToNetlist,
    terminal: kdb.Region,
    link: kdb.Region,
    contact: kdb.Region,
) -> kdb.Net | None:
    """Probe contacts on the marker-derived terminal touching this link."""
    import klayout.db as kdb

    dbu = l2n.internal_layout().dbu
    for polygon in terminal.each():
        # extract_devices also writes geometrically assigned pins into this
        # layer. Only the original marker-derived polygons have no properties.
        shape = kdb.Region(polygon)
        if polygon.properties() or shape.interacting(link).is_empty():
            continue
        for piece in (shape & contact).each():
            centre = piece.bbox().center()
            net = l2n.probe_net(terminal, kdb.DPoint(centre.x * dbu, centre.y * dbu))
            if net is not None:
                return net
    return None


def _contacted_terminal(
    l2n: kdb.LayoutToNetlist,
    device: kdb.Device,
    entries: list[tuple[kdb.Region, kdb.Region, kdb.Region]],
    contact: kdb.Region,
) -> tuple[str, kdb.Net] | None:
    """Use the device centre to select its link, then probe either terminal."""
    import klayout.db as kdb

    dbu = l2n.internal_layout().dbu
    x, y = round(device.trans.disp.x / dbu), round(device.trans.disp.y / dbu)
    probe = kdb.Region(kdb.Box(x - 1, y - 1, x + 1, y + 1))
    for link, anode, cathode in entries:
        here = link.interacting(probe)
        if here.is_empty():
            continue
        for name, region in (("A", anode), ("B", cathode)):
            net = _contact_net(l2n, region, here, contact)
            if net is not None:
                return name, net
    return None


def orient_terminals(
    l2n: kdb.LayoutToNetlist,
    circuit: kdb.Circuit | None,
    resistors: Iterable[
        tuple[
            ResistorDevice,
            kdb.Region,
            kdb.Region,
            tuple[kdb.Region, kdb.Region] | None,
        ]
    ],
    contact: kdb.Region,
) -> None:
    """Make ``A`` the anode net and ``B`` the cathode net of every
    split-terminal device, whatever the layout's orientation (issue #4312).

    KLayout's resistor extractor assigns ``A``/``B`` to the two contacts in
    geometric order, so the same fuse reports ``anode cathode`` at one rotation
    and ``cathode anode`` at another. The marker defines which terminal is
    which; this re-points the two terminals onto the nets of the marker-defined
    anode and cathode, so the report and the written card are orientation
    independent. ``A``/``B`` stay equivalent for LVS, so no verdict changes.
    """
    if circuit is None:
        return
    by_class: dict[str, list[tuple[kdb.Region, kdb.Region, kdb.Region]]] = {}
    for spec, body, _terminal, split in resistors:
        if split is not None:
            by_class.setdefault(spec.name, []).append((body, *split))
    for device in circuit.each_device():
        entries = by_class.get(device.device_class().name)
        if not entries:
            continue
        contacted = _contacted_terminal(l2n, device, entries, contact)
        if contacted is None:
            continue
        target, marked_net = contacted
        other = "B" if target == "A" else "A"
        target_net = device.net_for_terminal(target)
        other_net = device.net_for_terminal(other)
        if target_net is not None and target_net.cluster_id == marked_net.cluster_id:
            continue
        if other_net is None or other_net.cluster_id != marked_net.cluster_id:
            continue
        device.disconnect_terminal(other)
        device.connect_terminal(target, marked_net)
        if target_net is not None:
            device.connect_terminal(other, target_net)


#: Registered layer names a diffusion resistor's own terminal layer joins. The
#: deck's ``active`` conductor reaches the connectivity graph only as these MOS
#: source/drain layers (default, per-flavour and per-isolation split, hence the
#: prefix), so a head butting a source/drain shares its net through them.
_DIFFUSION_LAYERS = ("nfet_sd", "pfet_sd")


def connect_terminals(
    l2n: kdb.LayoutToNetlist,
    resistors: Iterable[
        tuple[
            ResistorDevice,
            kdb.Region,
            kdb.Region,
            tuple[kdb.Region, kdb.Region] | None,
        ]
    ],
    contact: kdb.Region,
) -> None:
    """Connect each split-terminal resistor's anode and cathode to ``contact``,
    and a diffusion resistor's registered terminal layer (issue #9403) to
    ``contact`` and every source/drain layer. A poly or metal resistor's
    terminal is its registered conductor and needs nothing here."""
    for index, (_spec, _body, _terminal, split) in enumerate(resistors):
        if split is not None:
            anode, cathode = split
            l2n.connect(anode, contact)
            l2n.connect(cathode, contact)
            continue
        heads = l2n.layer_by_name(f"res{index}_terminals")
        if heads is None:
            continue
        l2n.connect(heads)
        l2n.connect(heads, contact)
        for name in l2n.layer_names():
            if name and name.startswith(_DIFFUSION_LAYERS):
                l2n.connect(heads, l2n.layer_by_name(name))


def bodies_with_two_heads(body: kdb.Region, heads: kdb.Region) -> kdb.Region:
    """Keep only the connected components of ``body`` that touch ``heads``
    (abutting or overlapping) in at least two separate head regions.

    The head regions are first reduced to ``heads - body`` so a head that
    merely overlaps the body (a continuous bar) is judged by the pieces left
    on either side of it, then merged; each surviving component needs two
    distinct such pieces touching it. A missing head, or a head separated by
    a gap, leaves fewer than two and the component is not a resistor.
    """
    import klayout.db as kdb

    merged = body.merged()
    outer = (heads - merged).merged()
    kept = kdb.Region()
    for component in merged.each():
        comp = kdb.Region(component)
        if outer.interacting(comp).count() >= 2:
            kept += comp
    return kept
