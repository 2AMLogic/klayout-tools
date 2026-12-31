"""The field rules of a ``klt.io_library/1`` description (issue #11567).

:func:`validate_io_library` and every guard and field validator it applies,
split from :mod:`klayout_tools.io_library_description` (the vocabulary) so
each stays small:
the JSON guards (object, string, string list, unknown keys), the ``source``
and ``pdk`` blocks, the library-level optionals, and the per-cell rules --
pad terminal, bond landing (and the companion pad of a split one), modes,
core terminals, ``feeds``/``joins``/
``breaks``/``keeps`` against ``rail_roles``, ``pad_current`` (a ``liberty``
current needs its corner; a ``curated`` one its citation) and ``esd``.
Validation is by hand against ``docs/schemas/io-library.schema.json``; the
cell-level cross-references between documents go one step further than the
schema can, naming the cell.

Pure: takes decoded JSON, returns a normalised copy or raises
:class:`~klayout_tools.io_library_description.IoLibraryError`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any, NoReturn

from ._jsonnum import is_finite_number, is_int
from .io_library_description import (
    IO_LIBRARY_SCHEMA,
    IO_TYPES,
    PAD_ROLES,
    ROLES,
    SIGNAL_ROLES,
    SUPPLY_ROLES,
    IoLibraryError,
)

_TOP_LEVEL_KEYS = (
    "schema",
    "name",
    "pdk",
    "source",
    "rail_roles",
    "bond_landing",
    "pad_label",
    "core_label",
    "unused_cell",
    "filler_policy",
    "cells",
)
_CELL_KEYS = (
    "name",
    "role",
    "pad_terminal",
    "bond_landing",
    "modes",
    "core_terminals",
    "feeds",
    "joins",
    "pad_current",
    "esd",
    "breaks",
    "keeps",
)
_COMPANION_KEYS = (
    "gds_path",
    "cell",
    "outset_um",
    "opening_layer",
    "min_opening_um",
)
_SOURCE_KEYS = {
    "pdk_library": ("kind", "library"),
    "stream": (
        "kind",
        "gds_path",
        "lef_paths",
        "liberty_paths",
        "spice_paths",
        "content_hash",
    ),
}


def _fail(message: str) -> NoReturn:
    raise IoLibraryError(f"I/O library description {message}")


def _require_object(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(f"{what} must be a JSON object")
    return value


def _require_string(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail(f"{what} must be a non-empty string")
    return value


def _require_strings(value: Any, what: str, *, min_items: int = 0) -> list[str]:
    ok = isinstance(value, list) and len(value) >= min_items
    if not ok or not all(isinstance(item, str) for item in value):
        _fail(f"{what} must be an array of strings")
    return list(value)


def _reject_unknown(obj: dict[str, Any], allowed: Iterable[str], what: str) -> None:
    unknown = sorted(set(obj) - set(allowed))
    if unknown:
        _fail(f"{what} has unknown key(s) {', '.join(repr(k) for k in unknown)}")


def _positive(value: Any, what: str) -> float:
    if not is_finite_number(value) or value <= 0:
        _fail(f"'{what}' must be a number greater than 0")
    return float(value)


def _validate_companion(value: Any, what: str) -> dict[str, Any]:
    """The pad cell of a split bond pad (``bond_landing.companion``)."""
    value = _require_object(value, f"'{what}'")
    _reject_unknown(value, _COMPANION_KEYS, f"'{what}'")
    return {
        "gds_path": _require_string(value.get("gds_path"), f"'{what}.gds_path'"),
        "cell": _require_string(value.get("cell"), f"'{what}.cell'"),
        "outset_um": _positive(value.get("outset_um"), f"{what}.outset_um"),
        "opening_layer": _validate_layer(
            value.get("opening_layer"), f"{what}.opening_layer"
        ),
        "min_opening_um": _positive(
            value.get("min_opening_um"), f"{what}.min_opening_um"
        ),
    }


def validate_landing(value: Any, what: str) -> dict[str, Any]:
    value = _require_object(value, what)
    _reject_unknown(value, ("layer", "min_side_um", "companion"), what)
    layer = _require_string(value.get("layer"), f"'{what}.layer'")
    side = _positive(value.get("min_side_um"), f"{what}.min_side_um")
    out: dict[str, Any] = {"layer": layer, "min_side_um": side}
    if "companion" in value:
        unquoted = what.strip("'")
        out["companion"] = _validate_companion(
            value["companion"], f"{unquoted}.companion"
        )
    return out


def _validate_layer(value: Any, what: str) -> list[int]:
    ok = isinstance(value, list) and len(value) == 2
    if not ok or not all(is_int(v) and v >= 0 for v in value):
        _fail(f"'{what}' must be a [layer, datatype] pair of non-negative integers")
    return [int(value[0]), int(value[1])]


def _validate_current(value: Any, what: str) -> dict[str, Any]:
    value = _require_object(value, what)
    _reject_unknown(value, ("value", "source", "citation", "corner"), what)
    amount = value.get("value")
    if not is_finite_number(amount) or amount <= 0:
        _fail(f"'{what}.value' must be a number greater than 0 (mA)")
    source = value.get("source")
    if source not in ("liberty", "curated"):
        _fail(f"'{what}.source' must be 'liberty' or 'curated'")
    out: dict[str, Any] = {"value": float(amount), "source": source}
    if source == "curated":
        out["citation"] = _require_string(value.get("citation"), f"'{what}.citation'")
    elif "citation" in value:
        _fail(f"'{what}.citation' is only read for source 'curated'")
    if "corner" in value:
        out["corner"] = _require_string(value["corner"], f"'{what}.corner'")
    elif source == "liberty":
        _fail(
            f"'{what}.corner' is required when source is 'liberty' "
            "(it names the Liberty file to read)"
        )
    return out


def _validate_mode(value: Any, what: str) -> dict[str, Any]:
    value = _require_object(value, what)
    _reject_unknown(value, ("data_terminal", "ties"), what)
    ties = _require_object(value.get("ties", {}), f"'{what}.ties'")
    for terminal, constant in ties.items():
        if constant not in ("0", "1"):
            _fail(f'\'{what}.ties.{terminal}\' must be "0" or "1"')
    return {
        "data_terminal": _require_string(
            value.get("data_terminal"), f"'{what}.data_terminal'"
        ),
        "ties": {k: str(v) for k, v in ties.items()},
    }


def _validate_rating(value: Any, what: str) -> dict[str, Any] | None:
    """An ESD rating: ``null``, or ``{model, kv, citation}`` with every field
    present -- only with a citation (design note section 3.2)."""
    if value is None:
        return None
    value = _require_object(value, f"'{what}'")
    _reject_unknown(value, ("model", "kv", "citation"), f"'{what}'")
    prefix = f"'{what}."
    _require_string(value.get("model"), prefix + "model'")
    if not is_finite_number(value.get("kv")) or value["kv"] <= 0:
        _fail(prefix + "kv' must be a number greater than 0")
    _require_string(value.get("citation"), prefix + "citation'")
    return value


def _validate_esd(value: Any, what: str) -> dict[str, Any]:
    if "esd" not in value:
        return {"structures": [], "rating": None}
    esd = _require_object(value["esd"], f"'{what}.esd'")
    _reject_unknown(esd, ("structures", "rating"), f"'{what}.esd'")
    return {
        "structures": _require_strings(
            esd.get("structures"), f"'{what}.esd.structures'"
        ),
        "rating": _validate_rating(esd.get("rating"), f"{what}.esd.rating"),
    }


def _validate_pad(
    value: dict[str, Any], what: str, role: str, pad_bearing: bool
) -> None:
    pad_terminal = value.get("pad_terminal")
    if pad_bearing:
        _require_string(pad_terminal, f"'{what}.pad_terminal'")
    elif "pad_terminal" in value:
        _fail(f"'{what}' has a pad_terminal but role '{role}' bears no pad")
    if "bond_landing" in value:
        validate_landing(value["bond_landing"], f"'{what}.bond_landing'")
    if "pad_current" in value:
        if not pad_bearing:
            _fail(f"'{what}' has pad_current but role '{role}' bears no pad")
        _validate_current(value["pad_current"], f"'{what}.pad_current'")


def _validate_modes(value: dict[str, Any], what: str, role: str) -> None:
    modes = _require_object(value.get("modes", {}), f"'{what}.modes'")
    unknown = sorted(set(modes) - set(IO_TYPES))
    if unknown:
        _fail(f"'{what}.modes' has unknown io_type(s) {', '.join(unknown)}")
    if modes and role not in IO_TYPES:
        _fail(f"'{what}' has modes but role '{role}' serves no io_type")
    for io_type in IO_TYPES:
        if io_type in modes:
            _validate_mode(modes[io_type], f"'{what}.modes.{io_type}'")


def _validate_rail_references(
    value: dict[str, Any], what: str, role: str, rail_roles: dict
) -> None:
    core = _require_strings(value.get("core_terminals", []), f"'{what}.core_terminals'")
    if len(set(core)) != len(core):
        _fail(f"'{what}.core_terminals' names a terminal twice")
    if core and role not in SIGNAL_ROLES:
        _fail(f"'{what}' has core_terminals but role '{role}' wires nothing to a block")
    if "feeds" in value:
        if role not in SUPPLY_ROLES:
            _fail(f"'{what}' has feeds but role '{role}' is not a supply pad")
        _require_string(value["feeds"], f"'{what}.feeds'")
    for key, minimum in (("joins", 2), ("breaks", 0), ("keeps", 0)):
        if key not in value:
            continue
        rails = value[key]
        if key != "joins" and role != "breaker":
            _fail(f"'{what}' has {key} but role '{role}' is not a breaker")
        _require_strings(rails, f"'{what}.{key}'", min_items=minimum)
        for rail in rails:
            if rail not in rail_roles:
                _fail(f"'{what}.{key}' names '{rail}', which rail_roles does not carry")


def validate_cell(value: Any, index: int, rail_roles: dict[str, str]) -> dict[str, Any]:
    what = f"cells[{index}]"
    value = _require_object(value, f"'{what}'")
    _reject_unknown(value, _CELL_KEYS, f"'{what}'")
    name = _require_string(value.get("name"), f"'{what}.name'")
    what = f"cells[{index}] ({name})"
    role = value.get("role")
    if not isinstance(role, str) or role not in ROLES:
        _fail(f"'{what}.role' must be one of {', '.join(sorted(ROLES))}")
    pad_bearing = role in PAD_ROLES
    _validate_pad(value, what, role, pad_bearing)
    _validate_modes(value, what, role)
    _validate_rail_references(value, what, role, rail_roles)
    _validate_esd(value, what)
    out: dict[str, Any] = {"name": name, "role": role}
    if "pad_terminal" in value:
        out["pad_terminal"] = value["pad_terminal"]
    if "bond_landing" in value:
        out["bond_landing"] = validate_landing(
            value["bond_landing"], f"'{what}.bond_landing'"
        )
    out["modes"] = {
        io_type: _validate_mode(value["modes"][io_type], f"'{what}.modes.{io_type}'")
        for io_type in value.get("modes", {})
    }
    out["core_terminals"] = list(value.get("core_terminals", []))
    for key in ("feeds", "joins", "breaks", "keeps"):
        if key in value:
            out[key] = list(value[key]) if isinstance(value[key], list) else value[key]
    if "pad_current" in value:
        out["pad_current"] = _validate_current(
            value["pad_current"], f"'{what}.pad_current'"
        )
    out["esd"] = _validate_esd(value, what)
    return out


def validate_pdk(value: Any) -> dict[str, Any]:
    value = _require_object(value, "'pdk'")
    _reject_unknown(value, ("variant", "root"), "'pdk'")
    out: dict[str, Any] = {}
    if "variant" in value:
        out["variant"] = _require_string(value["variant"], "'pdk.variant'")
    if value.get("root") is not None:  # the schema allows a null root
        out["root"] = _require_string(value["root"], "'pdk.root'")
    return out


def validate_source(value: Any) -> dict[str, Any]:
    source = _require_object(value, "'source'")
    kind = source.get("kind")
    if not isinstance(kind, str) or kind not in _SOURCE_KEYS:
        _fail(f"'source.kind' must be 'pdk_library' or 'stream', got {kind!r}")
    _reject_unknown(source, _SOURCE_KEYS[kind], "'source'")
    out: dict[str, Any] = {"kind": kind}
    if kind == "pdk_library":
        out["library"] = _require_string(source.get("library"), "'source.library'")
        return out
    out["gds_path"] = _require_string(source.get("gds_path"), "'source.gds_path'")
    for key in ("lef_paths", "liberty_paths", "spice_paths"):
        if key in source:
            out[key] = _require_strings(source[key], f"'source.{key}'")
    if "content_hash" in source:
        if not _is_sha256(source["content_hash"]):
            _fail("'source.content_hash' must be a 'sha256:<64 hex>' string")
        out["content_hash"] = source["content_hash"]
    return out


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None
    )


def validate_fields(data: dict[str, Any], out: dict[str, Any]) -> None:
    for key in ("pad_label", "core_label"):
        if key in data:
            out[key] = _validate_layer(data[key], f"'{key}'")
    if "unused_cell" in data:
        out["unused_cell"] = _require_string(data["unused_cell"], "'unused_cell'")
    if "filler_policy" in data:
        policy = _require_object(data["filler_policy"], "'filler_policy'")
        _reject_unknown(policy, ("order",), "'filler_policy'")
        out["filler_policy"] = {
            "order": _require_strings(
                policy.get("order"), "'filler_policy.order'", min_items=1
            )
        }


__all__ = [
    "validate_cell",
    "validate_fields",
    "validate_landing",
    "validate_pdk",
    "validate_source",
    "validate_io_library",
]


def validate_io_library(data: Any) -> dict[str, Any]:
    """Validate an already-decoded I/O library description and normalise it.

    Validates against ``docs/schemas/io-library.schema.json`` (see this
    module's docstring) and returns a normalised copy: every optional field
    is either present with its declared type or absent, ``modes`` and
    ``core_terminals`` always present (``{}``/``[]`` when the description
    says nothing), and the cell-level cross-references the schema cannot
    express (a ``joins``/``breaks``/``keeps`` rail that ``rail_roles`` must
    carry, a ``liberty`` current without a corner) are refused here, naming
    the cell.

    Raises :class:`IoLibraryError` for anything that fails. Reading and
    JSON-decoding the file is the caller's job.
    """
    data = _require_object(data, "'(top level)'")
    _reject_unknown(data, _TOP_LEVEL_KEYS, "'(top level)'")
    if data.get("schema") != IO_LIBRARY_SCHEMA:
        got = data.get("schema")
        _fail(f"'schema' must be {IO_LIBRARY_SCHEMA!r}, got {got!r}")
    rail_roles = _require_object(data.get("rail_roles"), "'rail_roles'")
    for rail, rail_role in rail_roles.items():
        if not isinstance(rail_role, str) or rail_role not in SUPPLY_ROLES:
            _fail(f"'rail_roles.{rail}' must be 'power' or 'ground'")
    raw_cells = data.get("cells")
    if not isinstance(raw_cells, list) or not raw_cells:
        _fail("'cells' must be a non-empty array")
    cells = [validate_cell(cell, i, rail_roles) for i, cell in enumerate(raw_cells)]
    names = [cell["name"] for cell in cells]
    duplicated = sorted({n for n in names if names.count(n) > 1})
    if duplicated:
        _fail(f"names cell(s) twice: {', '.join(duplicated)}")
    pdk = validate_pdk(data["pdk"]) if "pdk" in data else {}
    out: dict[str, Any] = {
        "schema": IO_LIBRARY_SCHEMA,
        "name": _require_string(data.get("name"), "'name'"),
        "source": validate_source(data.get("source")),
        "rail_roles": dict(rail_roles),
        "bond_landing": validate_landing(data.get("bond_landing"), "'bond_landing'"),
        "cells": cells,
    }
    if pdk:
        out["pdk"] = pdk
    validate_fields(data, out)
    return out
