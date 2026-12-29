"""KLayout device extraction for deck-declared MoM finger capacitors."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from ._layout import region as _region
from .extract_base import ExtractError
from .extract_mom_capacitor_class import (
    _set_mom_feed_parameter,
    mom_capacitor_device_class,
)

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


def _mom_extractor_metal_layer_specs(num_metals: int) -> list[tuple[str, str]]:
    """The ``(layer_name, description)`` pairs one MoM-capacitor extractor
    defines between its ``core`` and ``dev_mk`` marker layers, in the exact
    order :meth:`setup` must define them (issue #2435).

    The whole ``m1p``..``mNp`` *port* run comes first -- that is upstream's
    own ``define_layers`` order, and keeping it unbroken leaves upstream's
    ``core``/``m<n>p`` layer indices byte-for-byte what they were before the
    finger-stack measurement existed. The ``m1d``..``mNd``
    *drawn-conductor* run this issue adds follows it, so
    :meth:`get_connectivity` can address both with one contiguous
    ``layers[1 : 1 + 2 * num_metals]`` slice.
    """
    port_layers = [
        (f"m{metal_number}p", f"Metal{metal_number} pin ports")
        for metal_number in range(1, num_metals + 1)
    ]
    drawn_layers = [
        (
            f"m{metal_number}d",
            f"Metal{metal_number} drawn finger geometry inside the marker",
        )
        for metal_number in range(1, num_metals + 1)
    ]
    return port_layers + drawn_layers


def _mom_finger_stack_metal_range(
    port_metal_indices: Iterable[int],
    drawn_metals: Mapping[int, kdb.Region],
    *,
    device_name: str,
    report_gap: Callable[[str, Any], None],
    gap_context: Any,
) -> tuple[int, int]:
    """The inclusive, **1-based** metal-index range one recognised MoM
    capacitor's fingers are drawn on -- the upstream ``.subckt``'s own
    ``mmin``/``mmax`` (issue #2435).

    ``drawn_metals`` maps each 1-based metal level to that level's drawn
    conductor geometry lying **entirely inside** this device's recognition
    marker (the caller does the containment narrowing); a level the deck
    does not let this device family reach carries an empty region and is
    therefore never counted. ``port_metal_indices`` are the levels the two
    recognised ports sit on.

    The two are **unioned** rather than the drawn geometry being taken
    alone. Both pins always land on a level inside the drawn range (the
    PCell puts them on ``mmax``, or on ``mmax``/``mmax-1`` stacked for the
    ``same`` feed), so a port level can only ever confirm the drawn range,
    never widen it past what was drawn -- while keeping the measurement
    well-defined for a pin-only abstraction whose routing stubs all leave
    the marker, so that nothing at all is *enclosed* by it.

    A *gap* in the measured range is reported through ``report_gap`` (called
    as ``report_gap(message, gap_context)``, which is how the extractor
    binds its own ``self.error``/marker component to it) rather than
    resolved here: a real finger stack is contiguous by construction (the
    PCell paints every level in ``mmin..mmax``), so a hole means the marker
    encloses something this measurement cannot tell from a finger. The
    observed min/max is still returned, so the written card never silently
    regresses to a PDK default.
    """
    populated_levels = sorted(
        set(port_metal_indices)
        | {
            metal_index
            for metal_index, drawn_region in drawn_metals.items()
            if not drawn_region.is_empty()
        }
    )
    mmin, mmax = populated_levels[0], populated_levels[-1]
    missing = [
        f"Metal{level}"
        for level in range(mmin, mmax + 1)
        if level not in populated_levels
    ]
    if missing:
        report_gap(
            f"{device_name}: drawn finger geometry under its recognition "
            f"marker spans Metal{mmin}..Metal{mmax} but is missing on "
            f"{', '.join(missing)} -- a real finger stack is contiguous, so "
            "mmin/mmax may be measuring non-finger geometry enclosed by the "
            f"marker. Reported as mmin={mmin}, mmax={mmax} anyway.",
            gap_context,
        )
    return mmin, mmax


def _emit_mom_device(
    extractor: kdb.GenericDeviceExtractor,
    component: kdb.Polygon,
    core: kdb.Region,
    ports: list[tuple[kdb.Polygon, int]],
    drawn_metals: Mapping[int, kdb.Region],
    terminal_ids: tuple[int, int],
    parameter_ids: Mapping[str, int],
) -> None:
    """Measure one marker component and attach its two ports to their metal nets."""
    if len(ports) != 2:
        extractor.error(
            f"{extractor.name}: expected exactly 2 port regions under its recognition "
            f"marker, found {len(ports)}. The device is not extracted. Check "
            "for markers of adjacent devices touching or overlapping.",
            component,
        )
        return

    device = extractor.create_device()
    # Upstream maps the marker's X extent to L and its Y extent to W.
    bbox = core.merged().bbox()
    device.set_parameter(parameter_ids["L"], bbox.width() * extractor.dbu())
    device.set_parameter(parameter_ids["W"], bbox.height() * extractor.dbu())

    mmin, mmax = _mom_finger_stack_metal_range(
        (level for _, level in ports),
        drawn_metals,
        device_name=extractor.name,
        report_gap=extractor.error,
        gap_context=component,
    )
    device.set_parameter(parameter_ids["MMIN"], float(mmin))
    device.set_parameter(parameter_ids["MMAX"], float(mmax))
    _set_mom_feed_parameter(device, parameter_ids.get("FEED"), ports, bbox)

    # A/B are equivalent. Break position ties by metal so stacked ports
    # have deterministic terminal assignments and keep their own nets.
    (a_polygon, a_level), (b_polygon, b_level) = sorted(
        ports,
        key=lambda port: (
            port[0].bbox().center().x,
            port[0].bbox().center().y,
            port[1],
        ),
    )
    extractor.define_terminal(device, terminal_ids[0], a_level, a_polygon)
    extractor.define_terminal(device, terminal_ids[1], b_level, b_polygon)


def _extract_mom_devices(
    extractor: kdb.GenericDeviceExtractor,
    layer_geometry: list[kdb.Region],
    metal_count: int,
    terminal_ids: tuple[int, int],
    parameter_ids: Mapping[str, int],
) -> None:
    """Read the clustered port and finger layers in their declared, 1-based order."""
    core = layer_geometry[0]
    port_layers = layer_geometry[1 : 1 + metal_count]
    ports: list[tuple[kdb.Polygon, int]] = [
        (polygon, level)
        for level, region in enumerate(port_layers, start=1)
        for polygon in region.each()
    ]
    drawn_metals = dict(enumerate(layer_geometry[1 + metal_count : -1], start=1))
    for component in layer_geometry[-1].merged().each():
        _emit_mom_device(
            extractor, component, core, ports, drawn_metals, terminal_ids, parameter_ids
        )


def _build_mom_capacitor_extractor(
    name: str, metal_count: int
) -> kdb.GenericDeviceExtractor:
    """Build a fresh ``kdb.GenericDeviceExtractor`` subclass instance that
    recognises one :class:`MomCapacitorDevice` entry (issue #1466) --
    IHP's ``cap_cmomi``/``cap_cmomf`` MoM (Metal-oxide-Metal) capacitors, and
    structurally any future device with the same "single marker, per-metal
    multi-port, position-split terminals, no computed value" shape.

    Layer setup, marker clustering, and two-port recognition follow IHP's
    ``CapMomExtractor`` in ``custom_mom_extractor.lvs``. See
    :class:`~klayout_tools.decks.MomCapacitorDevice` for the deck declaration.

    ``name`` becomes the extracted ``devices[].class`` value (and the
    device extractor/class name KLayout error/log messages cite).
    ``metal_count`` is the number of per-metal port layers to define --
    always ``len(deck.metals)`` for the owning :class:`MomCapacitorDevice`
    entry's deck, so a fresh instance's layer set lines up index-for-index
    with the caller's own ``metal_pins``/``metals`` regions (an empty
    ``kdb.Region`` at every index the entry's ``metal_pins`` left ``None``).

    For finger-stack recovery (issue #2435), alongside the
    ``m1p``..``mNp`` *port* layers upstream defines, this instance defines
    ``m1d``..``mNd`` -- the deck's own drawn ``metals[i]`` conductor
    geometry lying **entirely inside** the recognition marker (the caller
    does that containment narrowing; see ``_extract_netlist``'s own
    ``mom_capacitors`` loop). ``MMIN``/``MMAX`` are then the lowest/highest
    1-based metal index populated by either a drawn finger shape or one of
    the two recognised ports, which is exactly the PCell's own
    ``mmin``/``mmax``: every metal level in ``mmin..mmax`` carries the same
    bar/tooth pattern (``cmomi_code.py``'s own "Every metal layer
    mmin..mmax carries the same pattern" comment), and both pins land on a
    level inside that range (``mmax``, or ``mmax``/``mmax-1`` stacked for
    the ``same`` feed) -- so unioning the port levels in can never widen the
    measured range beyond the drawn one, while keeping the measurement
    well-defined for a pin-only abstraction that draws no conductor inside
    the marker at all.

    For classes with a feed parameter, port placement also identifies the
    PCell feed variant (issue #2445).

    A fresh instance is required per device *name* (not just per deck):
    ``kdb.GenericDeviceExtractor.setup()`` sets this extractor's own
    ``name``/registers its own device class once, so reusing one instance
    across ``cap_cmomi`` and ``cap_cmomf`` would register a second device
    class under the first one's name instead of two independent ones --
    mirroring why upstream's own ``cap_extraction.lvs`` constructs a fresh
    ``CapMomExtractor.new(...)`` per device too, despite both sharing the
    same Ruby class.
    """
    import klayout.db as kdb

    class _MomCapacitorExtractor(kdb.GenericDeviceExtractor):
        def setup(self) -> None:
            # Mirrors upstream's private `define_layers`: `core` (the
            # marker), one per-metal port layer per declared metal level,
            # then `dev_mk` (the same marker again, kept as its own layer
            # for 1:1 parity with upstream's `core`/`dev_mk` split -- see
            # `custom_mom_extractor.lvs`'s own `define_layers`). The
            # `m<n>d` drawn-conductor block between the ports and `dev_mk`
            # is issue #2435's own addition (see this builder's docstring);
            # keeping it *after* the whole `m<n>p` run leaves upstream's own
            # `core`/`m<n>p` layer indices unchanged.
            self.name = name
            self.define_layer("core", f"{name} recognition marker")
            for layer_name, description in _mom_extractor_metal_layer_specs(
                metal_count
            ):
                self.define_layer(layer_name, description)
            self.define_layer("dev_mk", "Device marker")

            # `DeviceCustomMIM`'s shape (`custom_mim_extractor.lvs`) --
            # built by `mom_capacitor_device_class` (shared with the
            # round-trip reader-side recognition `netlist_capacitor_
            # recovery.py` registers for the same name, issue #1942) so
            # both sides agree on the exact same terminal/parameter shape.
            # Terminal/parameter ids are read back off the returned
            # object's own definitions rather than assumed, mirroring
            # `mom_capacitor_device_class`'s own docstring note on why
            # (`add_terminal()`/`add_parameter()` write the id onto the
            # *argument* object, not the call's own return value).
            device_class = mom_capacitor_device_class(name)
            terminal_a, terminal_b = device_class.terminal_definitions()
            self._terminal_ids = (terminal_a.id(), terminal_b.id())
            self._parameter_ids = {
                definition.name: definition.id()
                for definition in device_class.parameter_definitions()
            }
            self.register_device_class(device_class)

        def get_connectivity(
            self, layout: kdb.Layout, layers: list[int]
        ) -> kdb.Connectivity:
            # Mirrors upstream's own `get_connectivity`: the marker
            # self-merges, and every per-metal port layer is scoped to
            # shapes touching the (duplicate) device-marker layer -- purely
            # an *internal* clustering connectivity for this extractor's own
            # marker-to-ports grouping, entirely separate from (and never
            # wired into) the outer `LayoutToNetlist` connectivity graph the
            # caller builds with its own `l2n.connect()` calls.
            core = layers[0]
            # Every per-metal layer -- upstream's `m<n>p` ports plus issue
            # #2435's own `m<n>d` drawn-conductor layers -- is scoped to the
            # marker the same way, so one slice covers both. The drawn half
            # is safe to cluster on: the caller hands us only conductor
            # polygons lying *entirely inside* a marker, so a route crossing
            # over a MoM cap (or joining two of them) is never in this
            # geometry and cannot merge two markers' clusters into one --
            # the "found N != 2 ports, drop both devices" failure that
            # merging causes.
            marker_scoped_layers = layers[1 : 1 + 2 * metal_count]
            dev_mk = layers[-1]
            conn = kdb.Connectivity()
            conn.connect(core, core)
            conn.connect(core, dev_mk)
            for marker_scoped_layer in marker_scoped_layers:
                conn.connect(marker_scoped_layer, dev_mk)
            return conn

        def extract_devices(self, layer_geometry: list[kdb.Region]) -> None:
            _extract_mom_devices(
                self,
                layer_geometry,
                metal_count,
                self._terminal_ids,
                self._parameter_ids,
            )

    return _MomCapacitorExtractor()


def register_mom_capacitors(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    metals: list[kdb.Region],
    dummy: kdb.Region,
) -> tuple[dict[str, kdb.Region], list[kdb.Region], int]:
    """Register, wire and extract each of ``deck.mom_capacitors`` on ``l2n``.

    MoM (Metal-oxide-Metal) capacitor device recognition (issue #1466): each
    of the deck's ``mom_capacitors`` entries (``MomCapacitorDevice``) is
    recognised by one marker layer covering the whole device footprint,
    holding exactly two per-metal port shapes told apart by *position* --
    unlike the MiM ``capacitors`` mechanism (two drawn plate layers,
    capacitance from their overlap). :func:`_build_mom_capacitor_extractor` (a
    transcription of upstream's ``CapMomExtractor``) reports ``W``/``L`` (the
    marker's bounding box) and ``MMIN``/``MMAX`` (the finger stack's metal
    range, issue #2435), but no capacitance: the SPICE/Verilog-A model has
    ``C``. ``metals`` is index-aligned with ``deck.metals``; ``dummy`` is the
    deck's dummy-device marker.

    Returns ``(markers, registered, dummy_devices_dropped)``: the recognition
    marker region of each entry drawn on this layout, keyed by name; every
    region registered on ``l2n``, which the caller must hold for ``l2n``'s
    lifetime; and the number of marker components suppressed by ``dummy``.
    """
    import klayout.db as kdb

    markers: dict[str, kdb.Region] = {}
    registered: list[kdb.Region] = []
    dummy_devices_dropped = 0
    for mom_capacitor in deck.mom_capacitors:
        # Deck-authoring validation (mirrors the capacitor block's own
        # `top_plate_via`/`top_plate_via_metal` pairing check above):
        # checked unconditionally so a mistake in a deck module is caught
        # even on a MoM-cap-free layout, since `metal_pins` must line up
        # index-for-index with `deck.metals` for the per-metal connectivity
        # wiring below to attach each port to the *right* metal level.
        if len(mom_capacitor.metal_pins) != len(deck.metals):
            raise ExtractError(
                f"mom_capacitor '{mom_capacitor.name}': metal_pins has "
                f"{len(mom_capacitor.metal_pins)} entries, but this deck "
                f"declares {len(deck.metals)} metals -- metal_pins must have "
                "exactly one entry (or None) per deck.metals level"
            )

        marker_region = _region(layout, top_cell, mom_capacitor.marker)

        # Dummy-device suppression (issue #295, extended to capacitors above
        # and to MoM capacitors here): count and cut whole recognised marker
        # components covered by the deck's `dummy` marker, the same
        # "component fully covered is dropped, partially covered is a clean
        # geometric cut" rule every other device family in this loop
        # applies.
        if not dummy.is_empty():
            for component in marker_region.merged().each():
                if (kdb.Region(component) - dummy).is_empty():
                    dummy_devices_dropped += 1
            marker_region = marker_region - dummy

        if marker_region.is_empty():
            # No PDK MoM-cap marker drawn anywhere on this layout -- the
            # common case. Registering/extracting an empty device would be
            # a no-op anyway, but skipping it entirely keeps a MoM-cap-free
            # layout's extraction bit-for-bit what it was before this
            # feature existed, the same guard the MiM capacitor block above
            # applies.
            continue

        # Per-metal port regions, index-aligned with `deck.metals`/`metals`
        # (an empty `Region` at every index `metal_pins` left `None` -- the
        # extractor below simply never finds a port there).
        port_regions = [
            _region(layout, top_cell, pin) if pin is not None else kdb.Region()
            for pin in mom_capacitor.metal_pins
        ]

        # Drawn finger geometry per metal level (issue #2435), index-aligned
        # with `deck.metals`/`metals` exactly like `port_regions` above.
        #
        # Two deliberate narrowings, both load-bearing:
        #
        # * only levels the entry declares a `metal_pins` layer for are read
        #   -- that tuple is the deck's own statement of which levels this
        #   device family can reach, so a level it leaves `None` (cmos5l's
        #   `TopMetal1`, sg13g2's `TopMetal1`/`TopMetal2`) is never mistaken
        #   for a finger level by a design that merely routes across the
        #   capacitor up there;
        # * `inside()`, not `&` -- only conductor polygons lying *entirely*
        #   within the marker count. Ordinary routing that crosses the
        #   device (or lands on it and continues out) leaves the marker
        #   footprint and is excluded, while the PCell's own bars/teeth are
        #   enclosed by construction (the marker is painted over the full
        #   device extent). This is also what keeps the extractor's own
        #   marker-to-geometry clustering from bridging two devices joined
        #   by a shared route.
        merged_marker = marker_region.merged()
        drawn_metal_regions = [
            metals[metal_level].inside(merged_marker)
            if pin is not None
            else kdb.Region()
            for metal_level, pin in enumerate(mom_capacitor.metal_pins)
        ]

        l2n.register(marker_region, f"{mom_capacitor.name}_marker")
        markers[mom_capacitor.name] = marker_region
        registered.append(marker_region)
        layer_geometry: dict[str, kdb.ShapeCollection] = {
            "core": marker_region,
            "dev_mk": marker_region,
        }
        for metal_level, (port_region, drawn_region) in enumerate(
            zip(port_regions, drawn_metal_regions, strict=True)
        ):
            port_layer_name = f"m{metal_level + 1}p"
            l2n.register(port_region, f"{mom_capacitor.name}_{port_layer_name}")
            layer_geometry[port_layer_name] = port_region

            # The drawn-finger layers are registered but deliberately never
            # `connect`ed (issue #2435): this geometry is already part of
            # `metals[metal_level]`, which the generic `metals[i]`/`vias[i]`
            # loop wires up on its own, so they are purely input layers for
            # this extractor's own `mmin`/`mmax` measurement.
            drawn_layer_name = f"m{metal_level + 1}d"
            l2n.register(drawn_region, f"{mom_capacitor.name}_{drawn_layer_name}")
            layer_geometry[drawn_layer_name] = drawn_region
            registered.extend((port_region, drawn_region))

            # Per-metal port connectivity (mirrors upstream's own
            # `cap_cmomi_connections.lvs`/`cap_cmomf_connections.lvs`): tie
            # each port *only* to its own metal's routed conductor, never to
            # every metal at once -- a merged "all ports to all metals"
            # connect would bridge two ports the real device keeps
            # electrically independent (the `same`-feed stacked-pin PCell
            # configuration in particular).
            if not port_region.is_empty():
                l2n.connect(port_region, metals[metal_level])

        l2n.extract_devices(
            _build_mom_capacitor_extractor(mom_capacitor.name, len(deck.metals)),
            layer_geometry,
        )
    return markers, registered, dummy_devices_dropped
