"""The conductor-role keys of a parasitic coefficient file (issues #11237,
#11529): ``sub_metals``, ``cross_layer_sidewalls`` and ``gate_sidewalls``.

Split out of :mod:`klayout_tools.parasitics_file_schema`, which owns the
primitive checks this module reuses and calls into it from
``coefficient_deck``. A role in a coupling row is ``"poly"``, a ``metals``
index or the ``name`` of a ``sub_metals`` level; a gate-sidewall row's other
role may also be ``"contact"``, the deck's own contact cut layer. The layer
declarations in ``correspondence_ignore_layers`` (issue #11907) are checked
here too, against the layers the effective deck reads.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ._annotation import is_reserved_annotation_layer
from ._jsonnum import is_int
from .decks.extraction import ExtractionDeck
from .decks.extraction_sub_metal import (
    JOINS_DIFFUSION,
    JOINS_POLY,
    SubMetalCut,
    SubMetalLevel,
)
from .decks.parasitics import (
    CONTACT_ROLE,
    GATE_ROLE,
    POLY_ROLE,
    CrossLayerRC,
    LayerRC,
    ParasiticsDeck,
)
from .parasitics_file_schema import (
    UNBOUND_LAYER,
    ParasiticsFileError,
    _layer,
    _layer_rc,
    _number,
    _object,
    _reject_unknown,
    _require_keys,
    _text,
)

_ROLE_NAMES = frozenset({POLY_ROLE, GATE_ROLE, CONTACT_ROLE})
#: ``by_layer[].layer`` spellings the ground pass already uses.
_RESERVED_NAME = re.compile(r"diffusion|[np]fet_sd|metal\d+|[0-9]+")
_SUB_METAL_RC_KEYS = ("sheet_res_ohm_sq", "cap_area_ff_um2", "cap_perim_ff_um")
_SUB_METAL_KEYS = frozenset(
    {
        "name",
        "layer",
        "cuts",
        *_SUB_METAL_RC_KEYS,
        "sheet_res_high_ohm_sq",
        "sheet_res_low_ohm_sq",
    }
)
_SUB_METAL_CUT_KEYS = ("name", "layer", "joins")
_CROSS_KEYS = ("role_a", "role_b", "cap_ff_um", "lookback_um")
_GATE_KEYS = ("role", "cap_ff_um", "lookback_um")


def _sub_metal_cut(where: str, value: Any, n_metals: int) -> SubMetalCut:
    """One cut entry; a ``joins`` that is a ``sub_metals`` name is checked
    against the other levels by :func:`_check_cut_joins`."""
    obj = _object(where, value)
    _reject_unknown(where, obj, _SUB_METAL_CUT_KEYS)
    _require_keys(where, obj, _SUB_METAL_CUT_KEYS)
    joins = obj["joins"]
    if (
        joins not in (JOINS_POLY, JOINS_DIFFUSION)
        and not (is_int(joins) and 0 <= joins < n_metals)
        and not (isinstance(joins, str) and joins not in _ROLE_NAMES)
    ):
        raise ParasiticsFileError(
            f"{where}.joins must be 'poly', 'diffusion', a metal index from 0 "
            f"to {n_metals - 1}, or another sub_metals name (got {joins!r})"
        )
    return SubMetalCut(
        name=_text(f"{where}.name", obj["name"]),
        layer=_layer(f"{where}.layer", obj["layer"]),
        joins=joins,
    )


def _check_cut_joins(levels: list[SubMetalLevel]) -> None:
    """Cut names are unique per level, and a ``joins`` that names a level
    names one that exists and is not the cut's own."""
    names = {level.name for level in levels}
    for index, level in enumerate(levels):
        seen: set[str] = set()
        for j, cut in enumerate(level.cuts):
            where = f"sub_metals[{index}].cuts[{j}]"
            if cut.name in seen:
                raise ParasiticsFileError(
                    f"{where}.name {cut.name!r} is declared twice"
                )
            seen.add(cut.name)
            joins = cut.joins
            if isinstance(joins, str) and joins not in (JOINS_POLY, JOINS_DIFFUSION):
                if joins not in names:
                    raise ParasiticsFileError(f"{where}.joins names no level {joins!r}")
                if joins == level.name:
                    raise ParasiticsFileError(
                        f"{where}.joins must not name its own level"
                    )


def _sub_metal_levels(
    value: Any, n_metals: int
) -> tuple[tuple[SubMetalLevel, ...], tuple[LayerRC | None, ...]]:
    """``sub_metals``: ``(levels, ground R/C)`` -- each entry's layer binding
    and joining cuts in the first tuple, its coefficients (``None`` where it
    declares none) index-aligned in the second."""
    if value is None:
        return (), ()
    if not isinstance(value, list):
        raise ParasiticsFileError("sub_metals must be an array of levels")
    levels: list[SubMetalLevel] = []
    rcs: list[LayerRC | None] = []
    names: set[str] = set()
    for index, entry in enumerate(value):
        where = f"sub_metals[{index}]"
        obj = _object(where, entry)
        _reject_unknown(where, obj, _SUB_METAL_KEYS)
        _require_keys(where, obj, ("name", "layer", "cuts"))
        name = _text(f"{where}.name", obj["name"])
        if name in _ROLE_NAMES or _RESERVED_NAME.fullmatch(name) or "/" in name:
            raise ParasiticsFileError(
                f"{where}.name must not be the reserved role {name!r}"
            )
        if name in names:
            raise ParasiticsFileError(f"{where}.name {name!r} is declared twice")
        names.add(name)
        if not isinstance(obj["cuts"], list) or not obj["cuts"]:
            raise ParasiticsFileError(
                f"{where}.cuts must be a non-empty array of the cut layers that "
                "join this level to its neighbours"
            )
        levels.append(
            SubMetalLevel(
                name=name,
                layer=_layer(f"{where}.layer", obj["layer"]),
                cuts=tuple(
                    _sub_metal_cut(f"{where}.cuts[{j}]", cut, n_metals)
                    for j, cut in enumerate(obj["cuts"])
                ),
            )
        )
        rc_keys = set(obj) - {"name", "layer", "cuts"}
        rcs.append(
            None
            if not rc_keys
            else _layer_rc(where, {key: obj[key] for key in rc_keys})
        )
    _check_cut_joins(levels)
    return tuple(levels), tuple(rcs)


def _role(
    where: str,
    value: Any,
    n_metals: int,
    names: frozenset[str],
    extra: str | None,
) -> str | int:
    """A coupling role: ``"poly"``, a ``metals`` index or a ``sub_metals``
    name; ``extra`` (``"contact"`` for gate rows) is allowed too."""
    if value == POLY_ROLE or (extra is not None and value == extra):
        return value
    if is_int(value) and 0 <= value < n_metals:
        return value
    if isinstance(value, str) and value in names:
        return value
    allowed = f"'poly', a metal index from 0 to {n_metals - 1}"
    if names:
        allowed += ", " + ", ".join(map(repr, sorted(names)))
    if extra is not None:
        allowed += f", {extra!r}"
    raise ParasiticsFileError(f"{where} must be {allowed} (got {value!r})")


def _rows(
    key: str, value: Any, n_metals: int, names: frozenset[str], *, gate: bool
) -> tuple[CrossLayerRC, ...]:
    """``cross_layer_sidewalls`` (``gate=False``) or ``gate_sidewalls``
    (``gate=True``): the role-pair rows, a repeated pair refused. A gate
    row's first role is always :data:`GATE_ROLE`."""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ParasiticsFileError(f"{key} must be an array of role-pair rows")
    keys = _GATE_KEYS if gate else _CROSS_KEYS
    rows: dict[tuple[str | int, str | int], CrossLayerRC] = {}
    for index, entry in enumerate(value):
        where = f"{key}[{index}]"
        obj = _object(where, entry)
        _reject_unknown(where, obj, keys)
        _require_keys(where, obj, keys)
        if gate:
            roles: tuple[str | int, str | int] = (
                GATE_ROLE,
                _role(f"{where}.role", obj["role"], n_metals, names, CONTACT_ROLE),
            )
            if roles[1] == POLY_ROLE:
                raise ParasiticsFileError(
                    f"{where}.role must not be 'poly': the gate edge is on poly -- "
                    "name the contact conductor it faces"
                )
        else:
            roles = (
                _role(f"{where}.role_a", obj["role_a"], n_metals, names, None),
                _role(f"{where}.role_b", obj["role_b"], n_metals, names, None),
            )
            if roles[0] == roles[1]:
                raise ParasiticsFileError(f"{where}.role_a and role_b must differ")
        row = CrossLayerRC(
            *roles,
            _number(f"{where}.cap_ff_um", obj["cap_ff_um"]),
            _number(f"{where}.lookback_um", obj["lookback_um"]),
        )
        if row.roles in rows:
            raise ParasiticsFileError(
                f"{where} is a duplicate of role pair {row.roles!r}"
            )
        rows[row.roles] = row
    return tuple(rows.values())


def sub_metal_levels(
    document: Mapping[str, Any], n_metals: int
) -> tuple[tuple[SubMetalLevel, ...], tuple[LayerRC | None, ...]]:
    """The file's validated ``sub_metals``: ``(levels, ground R/C)``."""
    return _sub_metal_levels(document.get("sub_metals"), n_metals)


def coupling_rows(
    document: Mapping[str, Any], names: frozenset[str], n_metals: int
) -> tuple[CrossLayerRC, ...]:
    """The file's ``cross_layer_sidewalls`` rows."""
    return _rows(
        "cross_layer_sidewalls",
        document.get("cross_layer_sidewalls"),
        n_metals,
        names,
        gate=False,
    )


def gate_rows(
    document: Mapping[str, Any], names: frozenset[str], n_metals: int
) -> tuple[CrossLayerRC, ...]:
    """The file's ``gate_sidewalls`` rows: gate edge to contact conductor."""
    return _rows(
        "gate_sidewalls", document.get("gate_sidewalls"), n_metals, names, gate=True
    )


def reject_occupied_layers(
    deck: ExtractionDeck, levels: tuple[SubMetalLevel, ...], *, curated: bool
) -> None:
    """Validate sub-metal layers against the effective deck and annotations."""
    occupied = deck.connectivity_layers
    source = "the curated --deck" if curated else "the layers block"
    for i, level in enumerate(levels):
        entries = [(f"sub_metals[{i}].layer", level.layer)]
        entries += [
            (f"sub_metals[{i}].cuts[{j}].layer", cut.layer)
            for j, cut in enumerate(level.cuts)
        ]
        for where, layer in entries:
            if is_reserved_annotation_layer(*layer):
                raise ParasiticsFileError(
                    f"{where} is {layer[0]}/{layer[1]}, a reserved annotation layer"
                )
            if layer in occupied:
                raise ParasiticsFileError(
                    f"{where} is {layer[0]}/{layer[1]}, a layer {source} already reads"
                )


def ignored_correspondence_layers(
    document: Mapping[str, Any], deck: ExtractionDeck
) -> tuple[tuple[int, int], ...]:
    """``correspondence_ignore_layers`` (issue #11907): source layer/datatypes
    the user declares the LVS runset never reads, so the merged ``klt pex``
    route does not compare unnamed runset layers with them. A layer the
    effective deck reads cannot be declared."""
    key = "correspondence_ignore_layers"
    value = document.get(key)
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ParasiticsFileError(
            f"{key} must be an array of '<layer>/<datatype>' strings (got {value!r})"
        )
    pairs: list[tuple[int, int]] = []
    for index, entry in enumerate(value):
        where = f"{key}[{index}]"
        pair = _layer(where, entry)
        if pair in pairs:
            raise ParasiticsFileError(f"{where} {entry!r} is listed twice")
        if pair in deck.connectivity_layers:
            raise ParasiticsFileError(
                f"{where} is {pair[0]}/{pair[1]}, a layer the extraction deck reads"
            )
        pairs.append(pair)
    return tuple(pairs)


def reject_duplicate_layers(deck: ExtractionDeck) -> None:
    """Two conductor roles on one layer/datatype would silently merge nets.
    Label layers can share a conductor layer. Sub-metal bindings are also
    checked against all layers the deck reads, including labels."""
    entries = [("layers.poly", deck.poly), ("layers.contact", deck.contact)]
    entries += [(f"layers.metals[{i}]", layer) for i, layer in enumerate(deck.metals)]
    entries += [(f"layers.cuts[{i}]", layer) for i, layer in enumerate(deck.vias)]
    for i, level in enumerate(deck.sub_metals):
        entries.append((f"sub_metals[{i}].layer", level.layer))
        entries += [
            (f"sub_metals[{i}].cuts[{j}].layer", cut.layer)
            for j, cut in enumerate(level.cuts)
        ]
    if deck.active != UNBOUND_LAYER:
        entries += [("layers.active", deck.active), ("layers.nwell", deck.nwell)]
    seen: dict[tuple[int, int], str] = {}
    for role, layer in entries:
        first = seen.setdefault(layer, role)
        if first != role:
            raise ParasiticsFileError(
                f"{role} duplicates {first} on {layer[0]}/{layer[1]} "
                "-- each role needs its own layer/datatype"
            )


def require_beol_roles(parasitics: ParasiticsDeck, sub_metals: bool) -> None:
    """The FinFET engine registers no poly or diffusion geometry, so it can
    apply coefficients to the metal stack only."""
    bound = [
        key
        for key, modelled in (
            ("diffusion", parasitics.diffusion is not None),
            ("poly", parasitics.poly is not None),
            ("cross_layer_sidewalls", "poly" in parasitics.cross_layer_roles),
            ("gate_sidewalls", bool(parasitics.gate_sidewalls)),
            ("poly_contact", parasitics.poly_contact is not None),
            ("diffusion_contacts", bool(parasitics.diffusion_contacts)),
            ("sub_metals", sub_metals),
        )
        if modelled
    ]
    if bound:
        raise ParasiticsFileError(
            f"{', '.join(map(repr, bound))} cannot be applied with a FinFET "
            "--deck, which extracts metal-stack parasitics only"
        )
