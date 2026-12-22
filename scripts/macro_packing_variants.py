"""Rectangle, port and variant model for the macro-packing manifest (#9278, #9395).

:class:`Rect` and :class:`InputError`, the validators every manifest loader
shares, and the declarations a footprint may carry beyond its own rectangle:
:class:`Variant`, each a realizable rectangle with the layout that realizes
it, its allowed compose transforms, its pin geometry (:class:`Port`) and the
rectangles its leaves occupy (:class:`Leaf`). :func:`oriented` moves a leaf or
a port inside its variant's rectangle under the variant's orientation, which
is how a flexible group's leaves are read (#9985). ``macro_packing_case.py``
builds the case model on these and re-exports every name. The routing space
a case declares (#10004) is the sibling ``macro_packing_routing.py``.

Standard library only, like the verifier: ``python3
scripts/verify_macro_packing.py`` runs from a clean checkout with a bare
interpreter. Every failure to validate an input raises :class:`InputError`,
which carries the ``docs/json-contract.md`` error code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: The name of a footprint's own rectangle among its variants.
DEFAULT_VARIANT = "default"
#: The compose orientations that negate a local x, respectively a local y.
FLIPS_X = ("mirror_x", "rotate_180")
FLIPS_Y = ("mirror_y", "rotate_180")
#: Every compose orientation: each keeps an axis-aligned rectangle's spans.
ORIENTATIONS = ("none", "mirror_x", "mirror_y", "rotate_180")
#: The sides of a rectangle a pin may be reached from.
SIDES = ("left", "right", "bottom", "top")


class InputError(Exception):
    """An input that cannot be evaluated at all, so no verdict exists."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Rect:
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def area(self) -> int:
        return (self.x1 - self.x0) * (self.y1 - self.y0)

    def moved(self, dx: int, dy: int) -> Rect:
        """The rectangle translated by ``(dx, dy)``."""
        return Rect(self.x0 + dx, self.y0 + dy, self.x1 + dx, self.y1 + dy)

    def contains(self, other: Rect) -> bool:
        """Whether ``other`` lies inside, an edge shared with this one included."""
        return (
            self.x0 <= other.x0
            and self.y0 <= other.y0
            and self.x1 >= other.x1
            and self.y1 >= other.y1
        )


@dataclass(frozen=True)
class Port:
    """A pin a variant declares: ``x``/``y`` in nm from the rectangle's lower left.

    ``access_sides`` names the sides a router may reach the pin from
    (#10004); empty when the case declares none.
    """

    name: str
    x: int
    y: int
    layer: tuple[int, int]
    width_um: float | None = None
    direction_deg: int | None = None
    access_sides: tuple[str, ...] = ()


@dataclass(frozen=True)
class Leaf:
    """One rectangle a variant's leaves occupy, in nm from its lower left."""

    id: str
    rect: Rect


@dataclass(frozen=True)
class Variant:
    """One realizable rectangle of a footprint and the layout that realizes it.

    ``layout`` is the ``klt gen-compose`` ``blocks[].cell`` reference (its
    ``ports`` come from ``ports`` here), or ``None`` for a rectangle with no
    layout to replay.
    """

    name: str
    width: int
    height: int
    orientations: tuple[str, ...] = ("none",)
    layout: dict[str, Any] | None = None
    ports: tuple[Port, ...] = ()
    # A sealed alternative can omit geometry while retaining its default inventory.
    leaves: tuple[Leaf, ...] | None = None

    @property
    def has_pin_access(self) -> bool:
        """Whether any port on this rectangle declares an access window."""
        return any(port.access_sides for port in self.ports)


# --- validators ----------------------------------------------------------------


def _fail(code: str, message: str) -> None:
    """Raise :class:`InputError`; a call, so a check fits on one line."""
    raise InputError(code, message)


def _need(doc: dict, key: str, where: str) -> Any:
    if key not in doc:
        _fail("missing_field", f"{where} is missing '{key}'")
    return doc[key]


def _is_int(value: Any) -> bool:
    # ``bool`` is an ``int`` subclass; a JSON ``true`` is not a length.
    return isinstance(value, int) and not isinstance(value, bool)


def _integer(value: Any, where: str) -> int:
    if not _is_int(value):
        _fail("invalid_integer", f"{where} must be an integer, got {value!r}")
    return value


def _name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        _fail("invalid_name", f"{where} must be a non-empty string")
    return value


def _unique(names: list[str], where: str, kind: str, code: str) -> None:
    if len(set(names)) != len(names):
        repeated = sorted({n for n in names if names.count(n) > 1})[0]
        _fail(code, f"{where} repeats the {kind} name '{repeated}'")


def _rectangle(value: Any, where: str, code: str = "invalid_rectangle") -> Rect:
    if not isinstance(value, list) or len(value) != 4:
        _fail(code, f"{where} must be [x0, y0, x1, y1]")
    x0, y0, x1, y1 = (_integer(v, where) for v in value)
    if x0 >= x1 or y0 >= y1:
        _fail(code, f"{where} needs x0 < x1 and y0 < y1")
    return Rect(x0, y0, x1, y1)


def _outside(at: str, name: str, width: int, height: int) -> str:
    return f"{at} ('{name}') lies outside the {width} x {height} nm rectangle"


def oriented(rect: Rect, width: int, height: int, orientation: str) -> Rect:
    """A rectangle inside a ``width x height`` variant, after ``orientation``.

    The compose orientations only flip signs, so a rectangle keeps its spans
    whatever the layout cell's own origin is.
    """
    x = width - rect.x1 if orientation in FLIPS_X else rect.x0
    y = height - rect.y1 if orientation in FLIPS_Y else rect.y0
    return Rect(x, y, x + rect.x1 - rect.x0, y + rect.y1 - rect.y0)


# --- variant declarations ------------------------------------------------------


def _layout(value: Any, where: str) -> dict[str, Any] | None:
    """A ``klt gen-compose`` ``blocks[].cell`` reference, kept for the replay."""
    if value is None:
        return None
    if not isinstance(value, dict):
        _fail("invalid_layout", f"{where}.layout must be an object")
    for key in ("gds_path", "cell_name"):
        if not isinstance(value.get(key), str) or not value[key]:
            _fail("invalid_layout", f"{where}.layout needs a non-empty string {key!r}")
    return value


def _ports(value: Any, where: str, width: int, height: int) -> tuple[Port, ...]:
    """Declared pins, each on or inside the variant's rectangle."""
    if value is None:
        return ()
    if not isinstance(value, list):
        _fail("invalid_ports", f"{where}.ports must be an array")
    out = []
    for index, raw in enumerate(value):
        at = f"{where}.ports[{index}]"
        if not isinstance(raw, dict):
            _fail("invalid_ports", f"{at} must be an object")
        name = _name(raw.get("name"), f"{at}.name")
        x = _integer(_need(raw, "x_nm", at), f"{at}.x_nm")
        y = _integer(_need(raw, "y_nm", at), f"{at}.y_nm")
        if not (0 <= x <= width and 0 <= y <= height):
            _fail("invalid_ports", _outside(at, name, width, height))
        layer = raw.get("layer")
        if not isinstance(layer, dict) or not all(
            _is_int(layer.get(k)) for k in ("layer", "datatype")
        ):
            _fail("invalid_ports", f"{at} (name '{name}').layer must be two integers")
        direction = raw.get("direction_deg")
        if direction is not None and (
            not _is_int(direction) or direction not in (0, 90, 180, 270)
        ):
            _fail(
                "invalid_ports",
                f"{at} (name '{name}').direction_deg must be 0, 90, 180 or 270",
            )
        port_width = raw.get("width_um")
        if port_width is not None and (
            isinstance(port_width, bool)
            or not isinstance(port_width, (int, float))
            or port_width <= 0
        ):
            _fail("invalid_ports", f"{at} (name '{name}').width_um must be > 0")
        out.append(
            Port(
                name,
                x,
                y,
                (layer["layer"], layer["datatype"]),
                port_width,
                direction,
                _sides(raw.get("access_sides"), at, name),
            )
        )
    _unique([p.name for p in out], where, "port", "invalid_ports")
    return tuple(out)


def _sides(value: Any, at: str, name: str) -> tuple[str, ...]:
    """The sides a pin may be reached from, or none when undeclared."""
    if value is None:
        return ()
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(s, str) and s in SIDES for s in value)
        or len(set(value)) != len(value)
    ):
        _fail(
            "invalid_ports",
            f"{at} (name '{name}').access_sides must name distinct sides among "
            f"{', '.join(SIDES)}",
        )
    return tuple(value)


def _leaves(value: Any, where: str, width: int, height: int) -> tuple[Leaf, ...] | None:
    """Declared rectangles, or None when the shape omits leaf metadata."""
    if value is None:
        return None
    if not isinstance(value, list):
        _fail("invalid_leaves", f"{where}.leaves must be an array")
    out = []
    for index, raw in enumerate(value):
        at = f"{where}.leaves[{index}]"
        if not isinstance(raw, dict):
            _fail("invalid_leaves", f"{at} must be an object")
        leaf_id = _name(raw.get("id"), f"{at}.id")
        rect = _rectangle(_need(raw, "rect_nm", at), f"{at}.rect_nm", "invalid_leaves")
        if rect.x0 < 0 or rect.y0 < 0 or rect.x1 > width or rect.y1 > height:
            _fail("invalid_leaves", _outside(at, leaf_id, width, height))
        out.append(Leaf(leaf_id, rect))
    _unique([leaf.id for leaf in out], where, "leaf", "invalid_leaves")
    return tuple(out)


def _variants(entry: dict, where: str) -> tuple[Variant, ...]:
    """The alternatives a footprint's author supplied, validated as rectangles."""
    declared = entry.get("variants")
    if declared is None:
        return ()
    if not isinstance(declared, list):
        _fail("invalid_variants", f"{where}.variants must be an array")
    out = []
    for index, raw in enumerate(declared):
        at = f"{where}.variants[{index}]"
        if not isinstance(raw, dict):
            _fail("invalid_variants", f"{at} must be an object")
        name = _name(raw.get("name"), f"{at}.name")
        if name == DEFAULT_VARIANT:
            _fail(
                "invalid_variants",
                f"{at}: 'default' names the footprint's own rectangle",
            )
        width = _integer(_need(raw, "width_nm", at), f"{at}.width_nm")
        height = _integer(_need(raw, "height_nm", at), f"{at}.height_nm")
        if width <= 0 or height <= 0:
            _fail("invalid_variants", f"{at} needs positive width and height")
        orientations = raw.get("orientations", ["none"])
        if not isinstance(orientations, list) or not orientations:
            _fail("invalid_orientations", f"{at}.orientations needs a non-empty list")
        out.append(
            Variant(
                name,
                width,
                height,
                tuple(_name(o, at) for o in orientations),
                _layout(raw.get("layout"), at),
                _ports(raw.get("ports"), at, width, height),
                _leaves(raw.get("leaves"), at, width, height),
            )
        )
    _unique([v.name for v in out], where, "variant", "invalid_variants")
    return tuple(out)
