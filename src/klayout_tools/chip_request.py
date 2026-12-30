"""The ``klt.chip.request/1`` chip request (issue #11568): intent, and no
geometry.

:func:`validate_request` checks a decoded document against
``docs/schemas/chip-request.schema.json`` (design note section 3.3) before any
file it names is opened. A request that carries slot geometry is a
``chip.request_geometry_not_allowed`` finding naming the key (section 3.4);
any other structural problem is a :class:`~.chip_model.ChipError`.

A leaf of the ``klt chip`` verb group: no file is opened, no ``klayout.db``.
"""

from __future__ import annotations

import re
from typing import Any

from ._jsonnum import is_finite_number
from .chip_model import (
    HASH_PATTERN,
    IDENTIFIER_PATTERN,
    ChipError,
    array,
    strict_object,
    text,
)
from .io_library_description import IO_TYPES, finding

REQUEST_SCHEMA = "klt.chip.request/1"

_REQUEST_IO_TYPES = (*IO_TYPES, "unused")

#: Keys that would state die or slot geometry. ``minimum_block_gap_um`` is a
#: request field, so it is never an unknown key and never reaches this test.
_GEOMETRY_KEY = re.compile(
    r"(_um$|^(x|y|origin|size|outline|cent(er|re)|width|height|position|"
    r"location|bbox|area|diearea|orientation|rotation|side)$)"
)


def _geometry_keys(value: Any, where: str) -> list[tuple[str, str]]:
    """``(path, key)`` of every geometry key anywhere a request object could
    carry one."""
    found: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            path = f"{where}.{key}" if where else key
            if key == "minimum_block_gap_um" and not where:
                continue
            if _GEOMETRY_KEY.search(key):
                found.append((path, key))
            # Free-form maps: their keys are pin and terminal names.
            elif key not in ("supplies", "cell_overrides") or isinstance(item, list):
                found += _geometry_keys(item, path)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found += _geometry_keys(item, f"{where}[{index}]")
    return found


def geometry_findings(data: Any) -> list[dict[str, Any]]:
    """One ``chip.request_geometry_not_allowed`` finding per geometry key."""
    return [
        finding(
            "chip.request_geometry_not_allowed",
            f"the request carries geometry at '{path}'; slot geometry lives "
            "only in the die file",
        )
        for path, _ in _geometry_keys(data, "")
    ]


def _file(value: Any, where: str, *, hashed: bool = False) -> None:
    required = ("path", "content_hash") if hashed else ("path",)
    item = strict_object(value, where, required, () if hashed else ("content_hash",))
    text(item["path"], f"{where}.path")
    if "content_hash" in item:
        text(item["content_hash"], f"{where}.content_hash", HASH_PATTERN)


def _strings(value: Any, where: str) -> None:
    if not isinstance(value, dict):
        raise ChipError(f"{where}: expected an object")
    for key, item in value.items():
        text(item, f"{where}.{key}")


def _number(value: Any, where: str) -> None:
    if not is_finite_number(value) or value < 0:
        raise ChipError(f"{where}: expected a number >= 0")


def _domain(value: Any, where: str) -> None:
    domain = strict_object(value, where, ("name", "supplies"), ("pads",))
    text(domain["name"], f"{where}.name", IDENTIFIER_PATTERN)
    for i, raw in enumerate(array(domain["supplies"], f"{where}.supplies", minimum=1)):
        at = f"{where}.supplies[{i}]"
        supply = strict_object(raw, at, ("rail", "net"), ("fed_by",))
        text(supply["rail"], f"{at}.rail")
        text(supply["net"], f"{at}.net", IDENTIFIER_PATTERN)
        if "fed_by" in supply:
            text(supply["fed_by"], f"{at}.fed_by")
    for i, raw in enumerate(array(domain.get("pads", []), f"{where}.pads")):
        at = f"{where}.pads[{i}]"
        pad = strict_object(raw, at, ("slot", "cell", "rail"))
        for key in ("slot", "cell", "rail"):
            text(pad[key], f"{at}.{key}")


def _block(value: Any, where: str) -> None:
    block = strict_object(
        value,
        where,
        ("id", "slot", "domain", "supplies"),
        ("layout", "top", "socket", "reference", "no_connect"),
    )
    text(block["id"], f"{where}.id", IDENTIFIER_PATTERN)
    text(block["slot"], f"{where}.slot")
    text(block["domain"], f"{where}.domain")
    _strings(block["supplies"], f"{where}.supplies")
    if not block["supplies"]:
        raise ChipError(f"{where}.supplies: needs at least one supply pin")
    for key in ("layout", "socket"):
        if key in block:
            _file(block[key], f"{where}.{key}", hashed=True)
    if "layout" in block and "socket" not in block:
        raise ChipError(f"{where}: a block with a layout needs its socket")
    if "top" in block:
        text(block["top"], f"{where}.top")
    if "reference" in block:
        reference = strict_object(
            block["reference"],
            f"{where}.reference",
            ("path", "content_hash"),
            ("top", "form"),
        )
        text(reference["path"], f"{where}.reference.path")
        text(reference["content_hash"], f"{where}.reference.content_hash", HASH_PATTERN)
        if reference.get("form", "plain-element") not in (
            "plain-element",
            "subckt-call",
        ):
            raise ChipError(f"{where}.reference.form: unknown form")
    for pin in array(block.get("no_connect", []), f"{where}.no_connect"):
        text(pin, f"{where}.no_connect[]")


def _pad(value: Any, where: str) -> None:
    pad = strict_object(
        value,
        where,
        ("slot", "io_type"),
        ("cell", "net", "connects", "cell_overrides", "current"),
    )
    text(pad["slot"], f"{where}.slot")
    if pad["io_type"] not in _REQUEST_IO_TYPES:
        raise ChipError(
            f"{where}.io_type: expected one of {', '.join(_REQUEST_IO_TYPES)}"
        )
    if "cell" in pad:
        text(pad["cell"], f"{where}.cell")
    if "net" in pad:
        text(pad["net"], f"{where}.net", IDENTIFIER_PATTERN)
    if "connects" in pad:
        connects = strict_object(pad["connects"], f"{where}.connects", ("block", "pin"))
        text(connects["block"], f"{where}.connects.block")
        text(connects["pin"], f"{where}.connects.pin")
    if "cell_overrides" in pad:
        _strings(pad["cell_overrides"], f"{where}.cell_overrides")
    if "current" in pad:
        current = strict_object(
            pad["current"], f"{where}.current", ("value_ma", "citation")
        )
        _number(current["value_ma"], f"{where}.current.value_ma")
        if not isinstance(current["citation"], str):
            raise ChipError(f"{where}.current.citation: expected a string")


def _unique(values: list[str], what: str) -> None:
    repeated = sorted({v for v in values if values.count(v) > 1})
    if repeated:
        raise ChipError(f"request: {what} used twice: {', '.join(repeated)}")


def validate_request(data: Any) -> dict[str, Any]:
    """The decoded request, validated; :class:`~.chip_model.ChipError` names
    the first structural problem."""
    doc = strict_object(
        data,
        "request",
        ("schema", "name", "die", "io_library", "power_domains", "blocks", "pads"),
        ("pdk", "minimum_block_gap_um"),
    )
    if doc["schema"] != REQUEST_SCHEMA:
        raise ChipError(
            f"request.schema: expected '{REQUEST_SCHEMA}', got {doc['schema']!r}"
        )
    text(doc["name"], "request.name", IDENTIFIER_PATTERN)
    if "pdk" in doc:
        pdk = strict_object(doc["pdk"], "request.pdk", (), ("variant", "root"))
        for key, value in pdk.items():
            if not (isinstance(value, str) or (key == "root" and value is None)):
                raise ChipError(f"request.pdk.{key}: expected a string")
    _file(doc["die"], "request.die")
    _file(doc["io_library"], "request.io_library")
    if "minimum_block_gap_um" in doc:
        _number(doc["minimum_block_gap_um"], "request.minimum_block_gap_um")
    for i, domain in enumerate(
        array(doc["power_domains"], "request.power_domains", minimum=1)
    ):
        _domain(domain, f"request.power_domains[{i}]")
    for i, block in enumerate(array(doc["blocks"], "request.blocks", minimum=1)):
        _block(block, f"request.blocks[{i}]")
    for i, pad in enumerate(array(doc["pads"], "request.pads")):
        _pad(pad, f"request.pads[{i}]")
    _unique([d["name"] for d in doc["power_domains"]], "power domain name")
    _unique([b["id"] for b in doc["blocks"]], "block id")
    return doc


__all__ = ["REQUEST_SCHEMA", "geometry_findings", "validate_request"]
