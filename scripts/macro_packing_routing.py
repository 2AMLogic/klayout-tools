"""Routing-space model for the macro-packing manifest (#10004).

The space a router needs, declared on a case and read alike by the verifier,
the placer and the slide: :class:`Channel`, a clearance two footprints keep
for what runs between them; :class:`Routing`, the case's channels, its
reserved corridors -- rails and breakouts no footprint may cover -- and the
depth of a pin's access window. :func:`windows` is that window, read under
the rectangle's orientation as a leaf is. The verifier, the placer and the
slide each apply the rules in their own terms; this module only declares
them. Standard library only, like the verifier: ``python3
scripts/verify_macro_packing.py`` runs from a clean checkout with a bare
interpreter. Every failure to validate a declaration raises
:class:`InputError`, which carries the ``docs/json-contract.md`` error code.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from macro_packing_variants import (
    FLIPS_X,
    FLIPS_Y,
    Port,
    Rect,
    Variant,
    _fail,
    _integer,
    _is_int,
    _name,
    _need,
    _rectangle,
    oriented,
)


@dataclass(frozen=True)
class Channel:
    """A clearance two footprints keep for the routing between them."""

    name: str
    between: tuple[str, str]
    clearance: int


@dataclass(frozen=True)
class Routing:
    """The routing space a case declares.

    ``access`` is the depth in nm of a pin's access window, ``None`` until a
    case declares it. A case that declares nothing has one empty
    :class:`Routing`, which is false.
    """

    access: int | None = None
    channels: tuple[Channel, ...] = ()
    corridors: dict[str, Rect] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.access is not None or bool(self.channels or self.corridors)

    def clearance(self, a: str, b: str) -> int | None:
        """The widest channel between two footprints, or ``None``."""
        declared = [
            c.clearance
            for c in self.channels
            if a in c.between and b in c.between and a != b
        ]
        return max(declared) if declared else None


def side_after(side: str, orientation: str) -> str:
    """The side a window leaves by once its rectangle takes ``orientation``."""
    if side in ("left", "right") and orientation in FLIPS_X:
        return "right" if side == "left" else "left"
    if side in ("bottom", "top") and orientation in FLIPS_Y:
        return "top" if side == "bottom" else "bottom"
    return side


def windows(port: Port, variant: Variant, access: int) -> list[tuple[str, Rect]]:
    """A pin's access windows in its rectangle's own frame, each with the
    side it leaves by.

    A window is ``access`` nm deep and twice that wide, centred on the pin
    and outside the rectangle on a side the port permits. The rectangle's
    first orientation moves it as it moves a leaf, and renames its side.
    """
    x, y, d = port.x, port.y, access
    local = {
        "left": Rect(-d, y - d, 0, y + d),
        "right": Rect(variant.width, y - d, variant.width + d, y + d),
        "bottom": Rect(x - d, -d, x + d, 0),
        "top": Rect(x - d, variant.height, x + d, variant.height + d),
    }
    turn = variant.orientations[0]
    return [
        (
            side_after(side, turn),
            oriented(local[side], variant.width, variant.height, turn),
        )
        for side in port.access_sides
    ]


# --- the declaration -------------------------------------------------------------


def _inside(outer: Rect, inner: Rect) -> bool:
    return (
        outer.x0 <= inner.x0
        and outer.y0 <= inner.y0
        and outer.x1 >= inner.x1
        and outer.y1 >= inner.y1
    )


def overlaps(a: Rect, b: Rect) -> bool:
    """Whether two rectangles share area; touching edges are clear."""
    return a.x0 < b.x1 and b.x0 < a.x1 and a.y0 < b.y1 and b.y0 < a.y1


def window_open(
    window: Rect,
    owner: str,
    rects: list[tuple[str, Any, Rect]],
    core: Rect | None,
    regions: Iterable[Rect],
) -> bool:
    """Whether a pin's access window is free: inside ``core`` when the case
    has one, and covered by no rectangle of another footprint and no
    reserved region. A corridor is routing space and does not cover it."""
    margins = (
        (0,)
        if core is None
        else (
            window.x0 - core.x0,
            window.y0 - core.y0,
            core.x1 - window.x1,
            core.y1 - window.y1,
        )
    )
    covering = [rect for other, _, rect in rects if other != owner]
    return min(margins) >= 0 and not any(
        overlaps(window, rect) for rect in [*covering, *regions]
    )


def _pair(raw: dict, at: str, footprints: dict) -> tuple[str, str]:
    """``between``: two distinct footprints the channel joins."""
    between = _need(raw, "between", at)
    if not isinstance(between, list) or len(between) != 2:
        _fail("invalid_routing", f"{at}.between must name two footprints")
    pair = tuple(_name(b, f"{at}.between") for b in between)
    unknown = [b for b in pair if b not in footprints]
    if unknown:
        _fail("invalid_routing", f"{at} names unknown footprint '{unknown[0]}'")
    if pair[0] == pair[1]:
        _fail("invalid_routing", f"{at} channels a footprint to itself")
    return pair


def _channel(raw: Any, index: int, footprints: dict) -> Channel:
    at = f"routing.channels[{index}]"
    if not isinstance(raw, dict):
        _fail("invalid_routing", f"{at} must be an object")
    name = _name(raw.get("name"), f"{at}.name")
    clearance = _integer(_need(raw, "clearance_nm", at), f"{at}.clearance_nm")
    if clearance < 0:
        _fail("invalid_routing", f"{at}.clearance_nm must be >= 0")
    return Channel(name, _pair(raw, at, footprints), clearance)


def _channels(value: Any, footprints: dict) -> tuple[Channel, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        _fail("invalid_routing", "routing.channels must be an array")
    out = [_channel(raw, index, footprints) for index, raw in enumerate(value)]
    names = [channel.name for channel in out]
    if len(set(names)) != len(names):
        _fail("invalid_routing", "routing repeats a channel name")
    pairs = [frozenset(channel.between) for channel in out]
    if len(set(pairs)) != len(pairs):
        _fail("invalid_routing", "routing declares two channels between one pair")
    return tuple(out)


def _corridors(
    value: Any, core: Rect | None, regions: dict[str, Rect]
) -> dict[str, Rect]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        _fail(
            "invalid_routing", "routing.corridors_nm must map names to [x0, y0, x1, y1]"
        )
    out = {}
    for name, raw in value.items():
        where = f"routing.corridors_nm['{name}']"
        rect = _rectangle(raw, where, "invalid_routing")
        if core is not None and not _inside(core, rect):
            _fail("invalid_routing", f"{where} lies outside the core")
        out[_name(name, "routing.corridors_nm key")] = rect
    for name, rect in out.items():
        blocked = [region for region, r in regions.items() if overlaps(rect, r)]
        if blocked:
            where = f"routing.corridors_nm['{name}']"
            _fail("invalid_routing", f"{where} overlaps reserved region '{blocked[0]}'")
    return out


def load_routing(
    doc: dict, footprints: dict, core: Rect | None, regions: dict[str, Rect]
) -> Routing:
    """``routing`` as a case declares it, or an empty space when it has none."""
    raw = doc.get("routing")
    if raw is None:
        return Routing()
    if not isinstance(raw, dict):
        _fail("invalid_routing", "routing must be an object")
    unknown = sorted(set(raw) - {"access_nm", "channels", "corridors_nm"})
    if unknown:
        _fail("invalid_routing", f"routing has no field '{unknown[0]}'")
    access = raw.get("access_nm")
    if access is not None and (not _is_int(access) or access <= 0):
        _fail("invalid_routing", "routing.access_nm must be a positive integer")
    pinned = any(
        port.access_sides
        for fp in footprints.values()
        for shape in fp.shapes
        for port in shape.ports
    )
    if pinned and access is None:
        _fail("invalid_routing", "a port with access_sides needs routing.access_nm")
    return Routing(
        access,
        _channels(raw.get("channels"), footprints),
        _corridors(raw.get("corridors_nm"), core, regions),
    )
