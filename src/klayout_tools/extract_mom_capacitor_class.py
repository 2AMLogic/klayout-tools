"""MoM capacitor device classes and feed-variant measurement."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

from .extract_base import (
    MOM_FEED_DOUBLE,
    MOM_FEED_NONE,
    MOM_FEED_SAME,
    MOM_FEED_UNMEASURED,
)

if TYPE_CHECKING:
    import klayout.db as kdb


#: Device-class names whose upstream ``.subckt`` declares a ``feed``
#: parameter. Exactly ``cap_cmomi`` -- ``cap_cmomf`` has no ``feed`` at all
#: (archived ``IHP-GmbH/ihp-sg13cmos5l``;
#: now IHP-Open-PDK ``ihp-sg13cmos5l/``; ``libs.tech/ngspice/models/cap_cmomf.lib:53``),
#: so it must never gain the ``FEED`` parameter or token.
_MOM_FEED_CLASS_NAMES = frozenset({"cap_cmomi"})


def mom_capacitor_has_feed(name: str) -> bool:
    """Whether the MoM-capacitor device class ``name`` carries the ``FEED``
    parameter (issue #2445) -- only ``cap_cmomi`` does."""
    return name in _MOM_FEED_CLASS_NAMES


#: The ``cap_cmomi`` PCell's unit tile per extracted parameter, as
#: ``(tile_um, fewest tiles drawn)``: ``L`` (X) is columns of ``l``, ``W`` (Y)
#: rows of ``w`` (issue #11789). From ``genLayout`` in IHP-Open-PDK
#: ``f7bca326``: ``ihp-sg13cmos5l``'s ``cap_cmomi_code.py`` and
#: ``ihp-sg13g2``'s ``cmomi_code.py``, which draw the same geometry.
_MOM_TILES = {"L": (0.84, 1), "W": (0.89, 2)}
_MOM_TILE_EPSILON = 1e-6

#: Per ``FEED`` code, how far that PCell's recognition marker extends past its
#: tiles, in um (feed pads and bar overhang).
_MOM_MARKER_OVERHANG_UM = {
    MOM_FEED_NONE: {"L": 0.1, "W": 0.0},
    MOM_FEED_SAME: {"L": 1.25, "W": 0.42},
    MOM_FEED_DOUBLE: {"L": 1.8, "W": 0.64},
}


class MomMarkerAxis(NamedTuple):
    """One axis of a ``cap_cmomi`` PCell marker, whose extent is
    ``tiles * tile_um + overhang_um``."""

    tiles: int
    tile_um: float
    overhang_um: float
    min_tiles: int

    def requested_tiles(self, value_um: float) -> int:
        """Tiles the PCell draws for a requested ``w``/``l`` of ``value_um``."""
        return max(
            self.min_tiles, math.floor(value_um / self.tile_um + _MOM_TILE_EPSILON)
        )

    def tile_count_formula(self, parameter: str) -> str:
        """Render the same rule as :meth:`requested_tiles` for a report."""
        return (
            f"max({self.min_tiles}, "
            f"floor({parameter}/{self.tile_um:g} + {_MOM_TILE_EPSILON:g}))"
        )


def mom_marker_axes(
    feed: int, extents_um: Mapping[str, float]
) -> dict[str, MomMarkerAxis]:
    """Read a ``cap_cmomi`` marker's ``{"W": ..., "L": ...}`` extents back as
    PCell tile counts, keyed the same way (issue #11789).

    Return counts when the feed is measured and both extents fit their
    labelled axes within 1 nm. If swapping the extents also fits and yields
    different counts, return an empty mapping because the axes are ambiguous.
    """
    overhangs = _MOM_MARKER_OVERHANG_UM.get(feed)
    if overhangs is None:
        return {}
    axes = _fit_mom_marker_axes(extents_um, overhangs)
    if not axes:
        return {}
    swapped_axes = _fit_mom_marker_axes(
        {"W": extents_um["L"], "L": extents_um["W"]}, overhangs
    )
    if swapped_axes and swapped_axes != axes:
        return {}
    return axes


def _fit_mom_marker_axes(
    extents_um: Mapping[str, float], overhangs: Mapping[str, float]
) -> dict[str, MomMarkerAxis]:
    axes: dict[str, MomMarkerAxis] = {}
    for name, (tile_um, min_tiles) in _MOM_TILES.items():
        overhang_um = overhangs[name]
        tiles = round((extents_um[name] - overhang_um) / tile_um)
        drawn_um = tiles * tile_um + overhang_um
        if tiles < min_tiles or abs(drawn_um - extents_um[name]) > 1e-3:
            return {}
        axes[name] = MomMarkerAxis(tiles, tile_um, overhang_um, min_tiles)
    return axes


def _mom_feed_variant(ports: list[tuple[Any, int]], marker_bbox: kdb.Box) -> int:
    """Classify the ``cap_cmomi`` PCell's ``feed`` variant (issue #2445) from
    the two recognised port polygons and the recognition marker's bounding
    box, returning a ``MOM_FEED_*`` code, or ``MOM_FEED_UNMEASURED`` when the
    port layout matches none of the three PCell signatures.

    What each ``feed`` value draws (IHP ``cap_cmomi_code.py`` at
    ``607e18d4bd9214a52575c194b4181ef449f9252f``, ``genLayout`` /
    ``_place_pins``), and so what is separable:

    * ``same`` -- two **stacked** pads, PLUS on ``mmax`` and MINUS on
      ``mmax-1``, with both pins placed at the *same* pad centre. The two
      ports sit on different metals and overlap in x/y.
    * ``double`` -- PLUS pad left, MINUS pad right, both on ``mmax``, both
      pins at the pad centre height. The two ports sit on one metal, at the
      same y (mid-height of the marker), far apart in x.
    * ``none`` -- no feed pads; pins sit inside the outer ``mmax`` bars, PLUS
      on the bottom bar and MINUS on the top bar. The two ports sit on one
      metal at *opposite* y edges of the marker.

    So the three are told apart by port metal levels and the ports' relative
    placement inside the marker, all of which this step already has. The
    thresholds are wide (``0.25``/``0.75`` of the marker height (the PCell's
    ``none`` pins are centred on the marker's own y edges, so a pin clipped to
    the marker lands slightly inside them), ``0.5`` of its
    width) because the PCell's own geometry sits at the extremes (``dy`` is
    exactly ``0`` or the whole marker height); a port layout in between --
    typically a hand-drawn abstraction, not this PCell's output -- is left
    unmeasured rather than forced into the nearest variant, the same "never
    guess" rule issue #2408 set.
    """
    (poly_a, metal_a), (poly_b, metal_b) = ports
    box_a, box_b = poly_a.bbox(), poly_b.bbox()
    if metal_a != metal_b:
        return MOM_FEED_SAME if box_a.overlaps(box_b) else MOM_FEED_UNMEASURED
    height, width = marker_bbox.height(), marker_bbox.width()
    if height <= 0 or width <= 0:
        return MOM_FEED_UNMEASURED
    dx = abs(box_a.center().x - box_b.center().x)
    dy = abs(box_a.center().y - box_b.center().y)
    if dx < 0.5 * width:
        return MOM_FEED_UNMEASURED
    if dy <= 0.25 * height:
        return MOM_FEED_DOUBLE
    if dy >= 0.75 * height:
        return MOM_FEED_NONE
    return MOM_FEED_UNMEASURED


def _set_mom_feed_parameter(
    device: kdb.Device,
    param_feed: int | None,
    ports: list[tuple[Any, int]],
    marker_bbox: kdb.Box,
) -> None:
    """Write the ``FEED`` parameter (issue #2445) onto one extracted MoM
    capacitor ``device`` -- a no-op when ``param_feed`` is ``None`` (the
    device class carries no ``FEED`` parameter; see
    :func:`mom_capacitor_has_feed`).
    """
    if param_feed is None:
        return
    device.set_parameter(param_feed, float(_mom_feed_variant(ports, marker_bbox)))


def mom_capacitor_device_class(name: str) -> kdb.DeviceClass:
    """Build the ``kdb.DeviceClass`` one
    :class:`~klayout_tools.decks.MomCapacitorDevice` entry named ``name``
    registers -- two terminals ``A``/``B`` (declared
    EQUIVALENT, order is arbitrary -- see ``MomCapacitorDevice``'s
    docstring), plus ``W``/``L`` geometry parameters, ``MMIN``/``MMAX``
    finger-stack metal-index parameters, and deliberately no
    capacitance parameter at all (the real device's ``C`` is supplied by the
    SPICE/Verilog-A model, not computed here -- see ``docs/json-contract
    .md``'s "MoM capacitor devices" note for the resulting
    ``devices[].params`` shape). ``W``/``L`` (uppercase) match KLayout's own
    MOS convention so ``extract.py``'s ``_describe_devices`` reports them as
    ``w_um``/``l_um`` with no code change needed there.

    ``MMIN``/``MMAX`` (issue #2435) are the inclusive **1-based metal index
    range** the device's fingers are drawn on -- the upstream ``.subckt``'s
    own ``mmin``/``mmax`` parameters, whose layer count ``N = mmax - mmin +
    1`` keys the compact model's capacitance density, so they are a
    value-bearing measurement rather than bookkeeping. Measured from drawn
    geometry by :func:`_build_mom_capacitor_extractor` and reported as
    ``devices[].params``' ``mmin``/``mmax`` (see ``_describe_devices``).

    ``cap_cmomi`` alone additionally carries ``FEED`` (issue #2445): the
    PCell's feed variant, an integer enum (``MOM_FEED_*``) in the parameter's
    ``double``, ``0`` meaning unmeasured. ``cap_cmomf`` has no ``feed`` in its
    upstream ``.subckt`` and so never registers it
    (:func:`mom_capacitor_has_feed`).

    ``MMIN``/``MMAX`` (and ``FEED``) are declared **non-primary**
    (``is_primary=False``, KLayout's
    "secondary parameter" flag): they are extracted and written, but never
    compared by ``kdb.NetlistComparer``. A reference netlist's own
    ``cap_cmom*`` instantiation is free to leave ``mmin``/``mmax`` at the
    ``.subckt`` defaults, and a schematic-side card that does is not a
    different *device* from the drawn one -- turning a metal-range
    difference into an LVS device-parameter mismatch would report a
    modelling discrepancy as a connectivity failure. ``W``/``L`` stay
    primary exactly as before, so this addition cannot change any existing
    compare's verdict (verified by ``tests/test_lvs.py``'s own
    ``cap_cmomi`` round-trip tests, whose reference cards carry neither
    parameter).

    Shared by :func:`_build_mom_capacitor_extractor`'s own
    ``GenericDeviceExtractor.setup()`` (the layout-extraction side, which
    calls this once per fresh instance and reads the ids it needs back off
    the returned object's own terminal/parameter definitions) and
    :mod:`klayout_tools.netlist_capacitor_recovery`'s round-trip reader-side
    recognition (issue #1942) -- both sides register a structurally
    identical ``DeviceClass`` for the same ``name``, one call to build it, so
    they cannot silently drift apart.
    """
    import klayout.db as kdb

    device_class = kdb.DeviceClass()
    device_class.name = name
    terminal_a = kdb.DeviceTerminalDefinition("A", "Terminal A")
    device_class.add_terminal(terminal_a)
    terminal_b = kdb.DeviceTerminalDefinition("B", "Terminal B")
    device_class.add_terminal(terminal_b)
    device_class.equivalent_terminal_id(terminal_a.id(), terminal_b.id())
    param_w = kdb.DeviceParameterDefinition("W", "Width")
    device_class.add_parameter(param_w)
    param_l = kdb.DeviceParameterDefinition("L", "Length")
    device_class.add_parameter(param_l)
    # `is_primary=False` (the 4th positional argument): extracted and
    # written, never compared -- see this function's own docstring for why.
    param_mmin = kdb.DeviceParameterDefinition(
        "MMIN", "Lowest metal index carrying finger geometry", 0.0, False
    )
    device_class.add_parameter(param_mmin)
    param_mmax = kdb.DeviceParameterDefinition(
        "MMAX", "Highest metal index carrying finger geometry", 0.0, False
    )
    device_class.add_parameter(param_mmax)
    if mom_capacitor_has_feed(name):
        # Issue #2445: also non-primary, for the same reason -- a reference
        # card is free to leave `feed` at the `.subckt` default.
        param_feed = kdb.DeviceParameterDefinition(
            "FEED",
            "Feed variant code (1=none, 2=same, 3=double, 0=unmeasured)",
            0.0,
            False,
        )
        device_class.add_parameter(param_feed)
    return device_class
