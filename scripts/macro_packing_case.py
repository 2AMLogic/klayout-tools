"""Case-manifest and placement-CSV model for the macro-packing verifier (#9278).

The data model (:class:`Rect`, :class:`Footprint`, :class:`Placement`,
:class:`Case`) and the loaders that build it from a case manifest
(``schema_version`` 1) and a placement CSV (header
``id,x_nm,y_nm,width_nm,height_nm``). ``verify_macro_packing.py`` re-exports
every name here, so callers keep importing them from the verifier; this
module only holds the half that parses and validates inputs, which keeps the
verifier under the per-file size limit.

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

SCHEMA_VERSION = 1
CSV_COLUMNS = ("id", "x_nm", "y_nm", "width_nm", "height_nm")
_INTEGER = re.compile(r"-?\d+")


class InputError(Exception):
    """An input that cannot be evaluated at all, so no verdict exists."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _fail(code: str, message: str) -> None:
    """Raise :class:`InputError`; a call, so a check fits on one line."""
    raise InputError(code, message)


@dataclass(frozen=True)
class Rect:
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def area(self) -> int:
        return (self.x1 - self.x0) * (self.y1 - self.y0)


@dataclass(frozen=True)
class Footprint:
    id: str
    kind: str
    width: int
    height: int
    orientations: tuple[str, ...] = ("none",)

    def at(self, x: int, y: int) -> Rect:
        """The footprint's rectangle when its lower-left corner is ``(x, y)``."""
        return Rect(x, y, x + self.width, y + self.height)


@dataclass(frozen=True)
class Placement:
    id: str
    x: int
    y: int
    width: int
    height: int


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


# --- inputs -------------------------------------------------------------------


def _need(doc: dict, key: str, where: str) -> Any:
    if key not in doc:
        _fail("missing_field", f"{where} is missing '{key}'")
    return doc[key]


def _integer(value: Any, where: str) -> int:
    # ``bool`` is an ``int`` subclass; a JSON ``true`` is not a length.
    if isinstance(value, bool) or not isinstance(value, int):
        _fail("invalid_integer", f"{where} must be an integer, got {value!r}")
    return value


def _name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        _fail("invalid_name", f"{where} must be a non-empty string")
    return value


def _rectangle(value: Any, where: str) -> Rect:
    if not isinstance(value, list) or len(value) != 4:
        _fail("invalid_rectangle", f"{where} must be [x0, y0, x1, y1]")
    x0, y0, x1, y1 = (_integer(v, where) for v in value)
    if x0 >= x1 or y0 >= y1:
        _fail("invalid_rectangle", f"{where} needs x0 < x1 and y0 < y1")
    return Rect(x0, y0, x1, y1)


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
        out[footprint_id] = Footprint(
            footprint_id,
            kind,
            width,
            height,
            tuple(_name(o, where) for o in orientations),
        )
    return out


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
    return Case(
        case_id=_name(doc.get("case_id"), "case_id"),
        core=core,
        regions={
            _name(n, "regions_nm key"): _rectangle(r, f"regions_nm['{n}']")
            for n, r in regions.items()
        },
        clearance=clearance,
        target=_target(doc),
        footprints=footprints,
        fixed=_fixed(doc, footprints),
        aspect=aspect,
        inclusive=doc["target"].get("comparison") == "inclusive",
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
    return Placement(_name(text["id"], f"{where} id"), x, y, width, height)


def load_placement(path: Path) -> list[Placement]:
    """Parse a placement CSV: one translation per row, IDs kept as strings."""
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle, strict=True)
            header = reader.fieldnames or []
            if header != list(CSV_COLUMNS):
                _fail(
                    "invalid_csv",
                    f"{path}: header must be {','.join(CSV_COLUMNS)}, "
                    f"got {','.join(header)}",
                )
            return [_row(row, f"{path} row {n}") for n, row in enumerate(reader, 2)]
    except OSError as exc:
        _fail("unreadable_input", f"cannot read {path}: {exc.strerror}")
    except (csv.Error, UnicodeDecodeError) as exc:
        _fail("invalid_csv", f"{path}: {exc}")
