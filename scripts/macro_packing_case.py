"""Case-manifest and placement-CSV model for the macro-packing verifier (#9278).

The data model (:class:`Footprint`, :class:`Placement`, :class:`Case`) and the
loaders that build it from a case manifest (``schema_version`` 1) and a
placement CSV (header ``id,x_nm,y_nm,width_nm,height_nm``).
``verify_macro_packing.py`` re-exports every name here, so callers keep
importing them from the verifier; this module only holds the half that parses
and validates inputs, which keeps the verifier under the per-file size limit.
Rectangles, variants and the validators both modules share live in the
sibling ``macro_packing_variants.py``.

A footprint may offer further realizable rectangles, its :class:`Variant`
set (#9395). A footprint without variants is one fixed rectangle, so an
electrically matched group stays atomic unless its author supplies them.
A group declared ``flexible`` is placed and judged by the leaves of the
rectangle it takes (#9985), so a neighbour may interlock with it; every
other footprint stays one rectangle whatever its leaves declare. A
placement row names the rectangle it places by its size, or by the optional
``variant`` column when two share one.

A case may declare the routing space a router needs (#10004): channels
between two footprints, reserved corridors and the depth of a pin's access
window, the last read per pin from the sides its port permits. The model
is the sibling ``macro_packing_routing.py``; :meth:`Footprint.pin_access`
places a pin's windows, and :attr:`Case.routing` carries the declaration
into every flat case a variant selection reduces a case to.

A case may also declare the routing and project-check flow its legal
candidates are fed through (#10005): :attr:`Case.connectivity`, the nets to
route between block ports, :attr:`Case.router` and :attr:`Case.checks`. The
sibling ``macro_packing_flow.py`` reads them; the verifier ignores them, and
a case that declares none is exactly the case it was.

Standard library only, like the verifier: ``python3
scripts/verify_macro_packing.py`` runs from a clean checkout with a bare
interpreter. Every failure to read or validate an input raises
:class:`InputError`, which carries the ``docs/json-contract.md`` error code.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from macro_packing_flow import Net, load_flow
from macro_packing_routing import (  # noqa: F401  (re-exported for the other scripts)
    Routing,
    load_routing,
    window_open,
    windows,
)
from macro_packing_variants import (  # noqa: F401  (re-exported for the other scripts)
    DEFAULT_VARIANT,
    FLIPS_X,
    FLIPS_Y,
    ORIENTATIONS,
    InputError,
    Leaf,
    Port,
    Rect,
    Variant,
    _fail,
    _integer,
    _is_int,
    _layout,
    _leaves,
    _name,
    _need,
    _ports,
    _rectangle,
    _unique,
    _variants,
    oriented,
)

SCHEMA_VERSION = 1
CSV_COLUMNS = ("id", "x_nm", "y_nm", "width_nm", "height_nm")
#: An optional trailing column naming the rectangle each row places (#9985).
VARIANT_COLUMN = "variant"
_INTEGER = re.compile(r"-?\d+")


@dataclass(frozen=True)
class Footprint:
    id: str
    kind: str
    width: int
    height: int
    orientations: tuple[str, ...] = ("none",)
    #: Alternatives the author supplied beyond the footprint's own rectangle.
    variants: tuple[Variant, ...] = ()
    layout: dict[str, Any] | None = None
    ports: tuple[Port, ...] = ()
    leaves: tuple[Leaf, ...] = ()
    #: A group with a flexible boundary (#9985): it is placed and judged by
    #: its leaves, so a neighbour may settle into the space they leave open.
    flexible: bool = False

    def at(self, x: int, y: int) -> Rect:
        """The footprint's rectangle when its lower-left corner is ``(x, y)``."""
        return Rect(x, y, x + self.width, y + self.height)

    @property
    def default(self) -> Variant:
        """The footprint's own rectangle, as the variant named ``default``."""
        return Variant(
            DEFAULT_VARIANT,
            self.width,
            self.height,
            self.orientations,
            self.layout,
            self.ports,
            self.leaves,
        )

    @property
    def shapes(self) -> tuple[Variant, ...]:
        """Every declared rectangle, the default first."""
        return (self.default, *self.variants)

    @property
    def sizes(self) -> frozenset[tuple[int, int]]:
        """The ``(width, height)`` a placement row may carry for this footprint."""
        return frozenset((v.width, v.height) for v in self.shapes)

    def shape(self, row: Placement) -> Variant:
        """The declared rectangle a row places, or the default when it names none.

        A row names it by its ``variant``, or else by its ``(width, height)``
        (#9395), which cannot tell apart two rectangles of one size (#9985).
        """
        if row.variant:
            return next((v for v in self.shapes if v.name == row.variant), self.default)
        placed = (row.width, row.height)
        return next(
            (v for v in self.shapes if (v.width, v.height) == placed), self.default
        )

    def leaf_ids(self, shape: Variant) -> frozenset[str]:
        """Physical leaf IDs, inherited when the shape omits its leaf geometry."""
        leaves = self.leaves if shape.leaves is None else shape.leaves
        return frozenset(leaf.id for leaf in leaves)

    def leaves_at(self, row: Placement) -> list[tuple[str, Rect]]:
        """The oriented leaves of the rectangle a row places, in top coordinates."""
        shape = self.shape(row)
        turn = shape.orientations[0]
        return [
            (
                leaf.id,
                oriented(leaf.rect, shape.width, shape.height, turn).moved(
                    row.x, row.y
                ),
            )
            for leaf in shape.leaves or ()
        ]

    def occupied(self, row: Placement) -> list[tuple[str | None, Rect]]:
        """What a placed row covers, in top coordinates.

        Each entry is ``(leaf id or None, rectangle)``. A flexible group covers
        the oriented leaves of the rectangle it takes; every other footprint
        is one rectangle, whatever its leaves.
        """
        shape = self.shape(row)
        if not self.flexible or not shape.leaves:
            return [
                (None, Rect(row.x, row.y, row.x + shape.width, row.y + shape.height))
            ]
        return self.leaves_at(row)

    def pin_access(
        self, row: Placement, depth: int
    ) -> list[tuple[str, tuple[str, ...], tuple[Rect, ...]]]:
        """``(port, sides, windows)`` for each pin the placed rectangle
        declares access sides for, in top coordinates.

        Each window lies outside the rectangle on a side the port permits,
        read under the rectangle's first orientation as its leaves are.
        """
        shape = self.shape(row)
        out = []
        for port in shape.ports:
            if port.access_sides:
                placed = windows(port, shape, depth)
                out.append(
                    (
                        port.name,
                        tuple(side for side, _ in placed),
                        tuple(rect.moved(row.x, row.y) for _, rect in placed),
                    )
                )
        return out


@dataclass(frozen=True)
class Placement:
    id: str
    x: int
    y: int
    width: int
    height: int
    #: The name of the rectangle placed, when the row names it; empty when
    #: the row's size alone selects it.
    variant: str = ""


@dataclass(frozen=True)
class Case:
    case_id: str
    core: Rect | None
    regions: dict[str, Rect]
    clearance: int
    target: tuple[int, int]
    footprints: dict[str, Footprint]
    fixed: dict[str, tuple[int, int]] = field(default_factory=dict)
    aspect: tuple[Fraction, Fraction] | None = None
    inclusive: bool = False
    #: ``(net, block, port)``: the parent's top-level pins, as ``klt
    #: gen-compose`` ``pins[]`` names them.
    pins: tuple[tuple[str, str, str], ...] = ()
    #: The ``klt gen-compose`` ``pdk`` object a replay request carries.
    pdk: dict[str, Any] | None = None
    #: The routing space the case declares (#10004); empty when it declares none.
    routing: Routing = field(default_factory=Routing)
    #: The flow the legal candidates are fed through (#10005): the nets to
    #: route, the ``klt gen-compose`` ``routing`` object and the project checks
    #: on the routed stream. All empty when the case declares no flow.
    connectivity: tuple[Net, ...] = ()
    router: dict[str, Any] | None = None
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def has_variants(self) -> bool:
        """Whether any footprint offers a rectangle beyond its own."""
        return any(fp.variants for fp in self.footprints.values())


# --- inputs -------------------------------------------------------------------


def _target(doc: dict) -> tuple[int, int]:
    """``target`` as an exact ``(numerator, denominator)`` open-fraction cap."""
    target = _need(doc, "target", "case")
    if not isinstance(target, dict):
        _fail("invalid_target", "target must be an object")
    if target.get("comparison", "strict") not in ("strict", "inclusive"):
        _fail("invalid_target", "target.comparison must be 'strict' or 'inclusive'")
    ratio = target.get("open_fraction_max")
    if not isinstance(ratio, list) or len(ratio) != 2:
        _fail("invalid_target", "target.open_fraction_max must be [num, den]")
    numerator, denominator = (_integer(v, "target.open_fraction_max") for v in ratio)
    if numerator < 0 or denominator <= 0:
        _fail("invalid_target", "target needs numerator >= 0 and denominator > 0")
    return numerator, denominator


def _footprints(doc: dict) -> dict[str, Footprint]:
    declared = _need(doc, "footprints", "case")
    if not isinstance(declared, dict) or not declared:
        _fail("invalid_footprints", "footprints must be a non-empty object")
    out: dict[str, Footprint] = {}
    for footprint_id, entry in declared.items():
        where = f"footprints['{footprint_id}']"
        if not isinstance(entry, dict):
            _fail("invalid_footprints", f"{where} must be an object")
        width = _integer(_need(entry, "width_nm", where), f"{where}.width_nm")
        height = _integer(_need(entry, "height_nm", where), f"{where}.height_nm")
        if width <= 0 or height <= 0:
            _fail("invalid_footprints", f"{where} needs positive width and height")
        kind = _name(entry.get("kind"), f"{where}.kind")
        orientations = entry.get("orientations", ["none"])
        if not isinstance(orientations, list) or not orientations:
            _fail(
                "invalid_orientations", f"{where}.orientations needs a non-empty list"
            )
        fp = Footprint(
            footprint_id,
            kind,
            width,
            height,
            tuple(_name(o, where) for o in orientations),
            variants=_variants(entry, where),
            layout=_layout(entry.get("layout"), where),
            ports=_ports(entry.get("ports"), where, width, height),
            leaves=_leaves(entry.get("leaves"), where, width, height) or (),
            flexible=entry.get("flexible", False),
        )
        _validate_shapes(fp, where)
        out[footprint_id] = fp
    return out


def _validate_shapes(fp: Footprint, where: str) -> None:
    """Validate geometry that depends on the rectangle's orientation."""
    if not isinstance(fp.flexible, bool):
        _fail("invalid_flexible", f"{where}.flexible must be true or false")
    for shape in fp.shapes:
        if fp.flexible and not shape.leaves:
            _fail(
                "invalid_flexible",
                f"{where}: rectangle '{shape.name}' of a flexible group "
                "declares no leaves",
            )
        if not (fp.flexible or shape.has_pin_access):
            continue
        if not set(shape.orientations).issubset(ORIENTATIONS):
            _fail(
                "invalid_orientations",
                f"{where}: rectangle '{shape.name}' declares an orientation other "
                f"than {', '.join(ORIENTATIONS)}",
            )


def _fixed(doc: dict, footprints: dict[str, Footprint]) -> dict[str, tuple[int, int]]:
    fixed = doc.get("fixed_nm", {})
    if not isinstance(fixed, dict):
        _fail("invalid_fixed", "fixed_nm must map footprint IDs to [x, y]")
    result = {}
    for name, xy in fixed.items():
        if name not in footprints or not isinstance(xy, list) or len(xy) != 2:
            _fail(
                "invalid_fixed", f"expected a known ID and [x, y] for fixed_nm.{name}"
            )
        result[name] = (_integer(xy[0], name), _integer(xy[1], name))
    return result


def _aspect(doc: dict) -> tuple[Fraction, Fraction] | None:
    if "aspect_ratio_range" not in doc:
        return None
    values = doc["aspect_ratio_range"]
    if not isinstance(values, list) or len(values) != 2:
        _fail("invalid_aspect", "aspect_ratio_range must be [min, max]")
    try:
        low, high = (Fraction(str(value)) for value in values)
    except (ValueError, ZeroDivisionError) as exc:
        raise InputError(
            "invalid_aspect", "aspect bounds must be finite ratios"
        ) from exc
    if not 0 < low <= high:
        _fail("invalid_aspect", "aspect bounds must satisfy 0 < min <= max")
    return low, high


def _pins(
    doc: dict, footprints: dict[str, Footprint]
) -> tuple[tuple[str, str, str], ...]:
    """``pins[]`` as ``(net, block, port)``; the port is declared by every variant."""
    raw = doc.get("pins", [])
    if not isinstance(raw, list):
        _fail("invalid_pins", "pins must be an array")
    out = []
    for index, entry in enumerate(raw):
        at = f"pins[{index}]"
        if not isinstance(entry, dict):
            _fail("invalid_pins", f"{at} must be an object")
        net = _name(entry.get("net"), f"{at}.net")
        block = _name(entry.get("block"), f"{at}.block")
        port = _name(entry.get("port"), f"{at}.port")
        if block not in footprints:
            _fail("invalid_pins", f"{at} names unknown footprint '{block}'")
        undeclared = [
            v.name
            for v in footprints[block].shapes
            if port not in {p.name for p in v.ports}
        ]
        if undeclared:
            _fail(
                "invalid_pins",
                f"{at}: variant '{undeclared[0]}' of '{block}' declares no port "
                f"'{port}'",
            )
        out.append((net, block, port))
    return tuple(out)


def _pdk(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        _fail("invalid_pdk", "pdk must be an object")
    return value


def load_case(path: Path) -> Case:
    """Parse and validate a case manifest."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        _fail("unreadable_input", f"cannot read {path}: {exc.strerror}")
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError
        _fail("invalid_json", f"{path} is not valid JSON: {exc}")
    if not isinstance(doc, dict):
        _fail("invalid_case", f"{path} must be a JSON object")
    version = doc.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        _fail("unsupported_schema_version", f"{path}: schema_version {version!r}")
    clearance = _integer(_need(doc, "clearance_nm", "case"), "clearance_nm")
    if clearance < 0:
        _fail("invalid_clearance", "clearance_nm must be >= 0")
    regions = doc.get("regions_nm", {})
    if not isinstance(regions, dict):
        _fail("invalid_regions", "regions_nm must be an object")
    footprints = _footprints(doc)
    aspect = _aspect(doc)
    core = (
        None
        if aspect and "core_nm" not in doc
        else _rectangle(_need(doc, "core_nm", "case"), "core_nm")
    )
    regions = {
        _name(n, "regions_nm key"): _rectangle(r, f"regions_nm['{n}']")
        for n, r in regions.items()
    }
    nets, router, checks = load_flow(doc, footprints)
    return Case(
        case_id=_name(doc.get("case_id"), "case_id"),
        core=core,
        regions=regions,
        clearance=clearance,
        target=_target(doc),
        footprints=footprints,
        fixed=_fixed(doc, footprints),
        aspect=aspect,
        inclusive=doc["target"].get("comparison") == "inclusive",
        pins=_pins(doc, footprints),
        pdk=_pdk(doc.get("pdk")),
        routing=load_routing(doc, footprints, core, regions),
        connectivity=nets,
        router=router,
        checks=checks,
    )


def _csv_integer(text: str, where: str) -> int:
    if not _INTEGER.fullmatch(text):
        _fail("invalid_integer", f"{where} must be an integer, got {text!r}")
    try:
        return int(text)
    except ValueError as exc:
        raise InputError("invalid_integer", f"{where}: {exc}") from exc


def _row(fields: dict[str | None], where: str) -> Placement:
    if None in fields or any(fields.get(c) is None for c in CSV_COLUMNS):
        _fail("invalid_csv", f"{where}: expected the columns {','.join(CSV_COLUMNS)}")
    text = {c: fields[c].strip() for c in CSV_COLUMNS}
    x, y, width, height = (
        _csv_integer(text[c], f"{where} {c}") for c in CSV_COLUMNS[1:]
    )
    return Placement(
        _name(text["id"], f"{where} id"),
        x,
        y,
        width,
        height,
        fields.get(VARIANT_COLUMN) or "",
    )


def load_placement(path: Path) -> list[Placement]:
    """Parse a placement CSV: one translation per row, IDs kept as strings.

    The header is ``CSV_COLUMNS``, optionally followed by ``variant``.
    """
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle, strict=True)
            header = reader.fieldnames or []
            named = [*CSV_COLUMNS, VARIANT_COLUMN]
            if header not in (list(CSV_COLUMNS), named):
                _fail(
                    "invalid_csv",
                    f"{path}: header must be {','.join(CSV_COLUMNS)} or "
                    f"{','.join(named)}, got {','.join(header)}",
                )
            return [_row(row, f"{path} row {n}") for n, row in enumerate(reader, 2)]
    except OSError as exc:
        _fail("unreadable_input", f"cannot read {path}: {exc.strerror}")
    except (csv.Error, UnicodeDecodeError) as exc:
        _fail("invalid_csv", f"{path}: {exc}")
