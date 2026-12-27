"""Validation of a parasitic coefficient file's JSON (issue #11236).

The schema half of :mod:`klayout_tools.parasitics_file`, which owns the
loading and report fields. Schema errors name the key at fault.

The rule throughout: nothing is silently zeroed. An unknown or missing key,
a list of the wrong length, a negative or non-numeric value and a role bound
twice are errors; ``null`` is the one way to say a role is not modelled.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

from ._jsonnum import is_finite_number, is_int
from ._layer_spec import parse_layer_datatype_strict
from .decks import (
    CutRC,
    ExtractionDeck,
    LayerRC,
    ParasiticsDeck,
)
from .decks.parasitics import POLY_ROLE, CrossLayerRC, CrossLayerRole

#: Required coefficient keys. The sparse cross-layer table defaults to no rows.
COEFFICIENT_KEYS = (
    "diffusion",
    "poly",
    "metals",
    "metal_overlaps",
    "metal_sidewalls",
    "metal_sidewall_lookback_um",
    "cuts",
    "poly_contact",
    "diffusion_contacts",
)

#: The only deck option a file-built deck defines. Every other
#: ``--deck-option`` key selects a curated device flavour it cannot have.
FILE_DECK_OPTIONS = ("parasitic_corner",)

#: What :attr:`ExtractionDeck.active`/:attr:`ExtractionDeck.nwell` are set to
#: when ``layers`` binds neither: those two fields are not optional, and no
#: stream can carry a negative layer number, so the pair always reads as an
#: empty region (``_layout.region`` returns one for a layer absent from the
#: stream). A name-only layer is ``(-1, -1)`` in KLayout, never this pair.
#: A file cannot name it either: ``parse_layer_datatype_strict`` accepts only
#: unsigned digits.
UNBOUND_LAYER = (-1, 0)

_ROOT = "the file"
_LAYER_RC_KEYS = frozenset(
    {
        "sheet_res_ohm_sq",
        "cap_area_ff_um2",
        "cap_perim_ff_um",
        "sheet_res_high_ohm_sq",
        "sheet_res_low_ohm_sq",
    }
)
_LAYER_RC_REQUIRED = ("sheet_res_ohm_sq", "cap_area_ff_um2", "cap_perim_ff_um")
_CUT_KEYS = frozenset({"name", "nominal_ohm", "high_ohm", "low_ohm"})
_STACK_CUT_KEYS = _CUT_KEYS | {"lower_metal_index"}
_DIFFUSION_ROLES = ("nfet_sd", "pfet_sd")
_LAYER_KEYS = frozenset(
    {
        "poly",
        "contact",
        "metals",
        "cuts",
        "metal_labels",
        "poly_label",
        "substrate_net",
        "active",
        "nwell",
    }
)
_REQUIRED_LAYER_KEYS = ("poly", "contact", "metals", "cuts")


class ParasiticsFileError(Exception):
    """A coefficient file that cannot be used as written.

    :func:`klayout_tools.extract.run_extract` turns it into an
    :class:`~klayout_tools.extract.ExtractError` (a clean exit-1 message
    naming the file), never a traceback.
    """


# --------------------------------------------------------------------------- #
# Scalar and object checks: every message names the key it is about
# --------------------------------------------------------------------------- #


def _reject_unknown(where: str, value: Mapping[str, Any], allowed: Iterable[str]):
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise ParasiticsFileError(
            f"{where} has unknown key(s) {', '.join(map(repr, unknown))} "
            f"(allowed: {', '.join(sorted(allowed))})"
        )


def _require_keys(where: str, value: Mapping[str, Any], keys: Iterable[str]):
    missing = [key for key in keys if key not in value]
    if missing:
        raise ParasiticsFileError(
            f"{where} is missing key(s) {', '.join(map(repr, missing))} -- "
            "write null for a role that is not modelled"
        )


def _object(where: str, value: Any) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise ParasiticsFileError(f"{where} must be a JSON object (got {value!r})")
    return value


def _array(where: str, value: Any, length: int) -> list[Any]:
    if not isinstance(value, list):
        raise ParasiticsFileError(f"{where} must be an array (got {value!r})")
    if len(value) != length:
        raise ParasiticsFileError(
            f"{where} must have {length} entr{'y' if length == 1 else 'ies'} "
            f"(got {len(value)})"
        )
    return value


def _nonempty_array(where: str, value: Any) -> list[Any]:
    if not isinstance(value, list) or not value:
        raise ParasiticsFileError(f"{where} must be a non-empty array (got {value!r})")
    return value


def _number(where: str, value: Any) -> float:
    """A finite JSON number that is not negative (``bool`` is not a number)."""
    if not is_finite_number(value):
        raise ParasiticsFileError(f"{where} must be a number (got {value!r})")
    number = float(value)
    if number < 0.0:
        raise ParasiticsFileError(f"{where} must not be negative (got {value!r})")
    return number


def _optional_number(where: str, owner: Mapping[str, Any], key: str) -> float | None:
    value = owner.get(key)
    return None if value is None else _number(f"{where}.{key}", value)


def _text(where: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ParasiticsFileError(f"{where} must be a non-empty string (got {value!r})")
    return value


#: One SPICE node token: the substrate name goes verbatim into ``.GLOBAL`` and
#: element cards, where a space or ``=``/``(``/``;`` would split the card.
_NODE_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.!<>\[\]:#-]*")


def _node_name(where: str, value: Any) -> str:
    if not isinstance(value, str) or not _NODE_NAME_RE.fullmatch(value):
        raise ParasiticsFileError(
            f"{where} must be one SPICE node name: letters, digits and "
            f"'_.!<>[]:#-', starting with a letter, digit or '_' (got {value!r})"
        )
    return value


def _layer(where: str, value: Any) -> tuple[int, int]:
    if not isinstance(value, str):
        raise ParasiticsFileError(
            f"{where} must be a '<layer>/<datatype>' string (got {value!r})"
        )
    try:
        return parse_layer_datatype_strict(value)
    except ValueError:
        raise ParasiticsFileError(
            f"{where} must be '<layer>/<datatype>' with integer layer/datatype "
            f"(got {value!r})"
        ) from None


def _layer_rc(where: str, value: Any) -> LayerRC | None:
    """A conductor role: ``null``, or the three nominal coefficients plus the
    two optional sheet-resistance corners."""
    if value is None:
        return None
    entry = _object(where, value)
    _reject_unknown(where, entry, _LAYER_RC_KEYS)
    _require_keys(where, entry, _LAYER_RC_REQUIRED)
    return LayerRC(
        sheet_res_ohm_sq=_number(
            f"{where}.sheet_res_ohm_sq", entry["sheet_res_ohm_sq"]
        ),
        cap_area_ff_um2=_number(f"{where}.cap_area_ff_um2", entry["cap_area_ff_um2"]),
        cap_perim_ff_um=_number(f"{where}.cap_perim_ff_um", entry["cap_perim_ff_um"]),
        sheet_res_high_ohm_sq=_optional_number(where, entry, "sheet_res_high_ohm_sq"),
        sheet_res_low_ohm_sq=_optional_number(where, entry, "sheet_res_low_ohm_sq"),
    )


def _check_lower_index(where: str, entry: Mapping[str, Any], index: int) -> None:
    if "lower_metal_index" not in entry:
        return
    value = entry["lower_metal_index"]
    if not is_int(value) or value != index:
        raise ParasiticsFileError(
            f"{where}.lower_metal_index must be {index}, the position this "
            f"entry occupies in cuts (got {value!r})"
        )


def _cut(where: str, value: Any, *, index: int | None) -> CutRC | None:
    """One cut row. ``index`` is the adjacent metal pair a ``cuts`` entry
    sits at (a written ``lower_metal_index`` must agree), ``None`` for a cut
    between no two metals (``poly_contact``, ``diffusion_contacts``), where
    the index has no meaning and the key is not accepted."""
    if value is None:
        return None
    entry = _object(where, value)
    _reject_unknown(where, entry, _STACK_CUT_KEYS if index is not None else _CUT_KEYS)
    _require_keys(where, entry, ("name", "nominal_ohm"))
    if index is not None:
        _check_lower_index(where, entry, index)
    return CutRC(
        name=_text(f"{where}.name", entry["name"]),
        lower_metal_index=0 if index is None else index,
        nominal_ohm=_number(f"{where}.nominal_ohm", entry["nominal_ohm"]),
        high_ohm=_optional_number(where, entry, "high_ohm"),
        low_ohm=_optional_number(where, entry, "low_ohm"),
    )


# --------------------------------------------------------------------------- #
# The coefficient keys
# --------------------------------------------------------------------------- #


def _numbers(where: str, value: Any, length: int) -> list[float | None]:
    return [
        None if entry is None else _number(f"{where}[{index}]", entry)
        for index, entry in enumerate(_array(where, value, length))
    ]


def _check_sidewall_pairs(
    sidewalls: list[float | None], lookbacks: list[float | None]
) -> None:
    for index, (sidewall, lookback) in enumerate(
        zip(sidewalls, lookbacks, strict=True)
    ):
        if (sidewall is None) != (lookback is None):
            raise ParasiticsFileError(
                f"metal_sidewalls[{index}] and "
                f"metal_sidewall_lookback_um[{index}] must be given together: "
                "a lateral coupling coefficient without its lookback distance "
                "(or the reverse) never applies -- write null for both"
            )


def _diffusion_contacts(value: Any) -> tuple[tuple[str, CutRC], ...]:
    if value is None:
        return ()
    block = _object("diffusion_contacts", value)
    _reject_unknown("diffusion_contacts", block, _DIFFUSION_ROLES)
    _require_keys("diffusion_contacts", block, _DIFFUSION_ROLES)
    return tuple(
        (role, cut)
        for role in _DIFFUSION_ROLES
        if (cut := _cut(f"diffusion_contacts.{role}", block[role], index=None))
        is not None
    )


def _cross_role(where: str, value: Any, n_metals: int) -> CrossLayerRole:
    if value == POLY_ROLE or (is_int(value) and 0 <= value < n_metals):
        return value
    raise ParasiticsFileError(
        f"{where} must be 'poly' or a metal index from 0 to {n_metals - 1}"
    )


def _cross_layer_sidewalls(value: Any, n_metals: int) -> tuple[CrossLayerRC, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ParasiticsFileError(
            "cross_layer_sidewalls must be an array of role-pair rows"
        )
    rows: dict[tuple[CrossLayerRole, CrossLayerRole], CrossLayerRC] = {}
    keys = ("role_a", "role_b", "cap_ff_um", "lookback_um")
    for index, entry in enumerate(value):
        where = f"cross_layer_sidewalls[{index}]"
        obj = _object(where, entry)
        _reject_unknown(where, obj, keys)
        _require_keys(where, obj, keys)
        a = _cross_role(f"{where}.role_a", obj["role_a"], n_metals)
        b = _cross_role(f"{where}.role_b", obj["role_b"], n_metals)
        if a == b:
            raise ParasiticsFileError(f"{where}.role_a and role_b must differ")
        row = CrossLayerRC(
            a,
            b,
            _number(f"{where}.cap_ff_um", obj["cap_ff_um"]),
            _number(f"{where}.lookback_um", obj["lookback_um"]),
        )
        if row.roles in rows:
            raise ParasiticsFileError(
                f"{where} is a duplicate of role pair {row.roles!r}"
            )
        rows[row.roles] = row
    return tuple(rows.values())


def coefficient_deck(document: Mapping[str, Any], n_metals: int) -> ParasiticsDeck:
    """The :class:`~klayout_tools.decks.ParasiticsDeck` the document's
    coefficient keys describe, for a stack of ``n_metals`` levels."""
    _reject_unknown(
        _ROOT, document, (*COEFFICIENT_KEYS, "cross_layer_sidewalls", "layers")
    )
    _require_keys(_ROOT, document, COEFFICIENT_KEYS)
    pairs = n_metals - 1
    metals = tuple(
        _layer_rc(f"metals[{index}]", entry)
        for index, entry in enumerate(_array("metals", document["metals"], n_metals))
    )
    sidewalls = _numbers("metal_sidewalls", document["metal_sidewalls"], n_metals)
    lookbacks = _numbers(
        "metal_sidewall_lookback_um", document["metal_sidewall_lookback_um"], n_metals
    )
    _check_sidewall_pairs(sidewalls, lookbacks)
    cuts = [
        _cut(f"cuts[{index}]", entry, index=index)
        for index, entry in enumerate(_array("cuts", document["cuts"], pairs))
    ]
    return ParasiticsDeck(
        diffusion=_layer_rc("diffusion", document["diffusion"]),
        poly=_layer_rc("poly", document["poly"]),
        metals=metals,
        metal_overlaps=tuple(
            _numbers("metal_overlaps", document["metal_overlaps"], pairs)
        ),
        metal_sidewalls=tuple(sidewalls),
        metal_sidewall_lookback_um=tuple(lookbacks),
        cross_layer_sidewalls=_cross_layer_sidewalls(
            document.get("cross_layer_sidewalls"), n_metals
        ),
        cuts=tuple(cut for cut in cuts if cut is not None),
        poly_contact=_cut("poly_contact", document["poly_contact"], index=None),
        diffusion_contacts=_diffusion_contacts(document["diffusion_contacts"]),
    )


# --------------------------------------------------------------------------- #
# The ``layers`` block
# --------------------------------------------------------------------------- #


def _device_layers(block: Mapping[str, Any]) -> tuple[tuple[int, int], tuple[int, int]]:
    """``(active, nwell)``, each :data:`UNBOUND_LAYER` when neither is bound."""
    if ("active" in block) != ("nwell" in block):
        missing = "nwell" if "active" in block else "active"
        raise ParasiticsFileError(
            f"layers.active and layers.nwell must be given together "
            f"(layers.{missing} is missing) -- devices are recognised only "
            "when both are bound"
        )
    if "active" not in block:
        return (UNBOUND_LAYER, UNBOUND_LAYER)
    return (
        _layer("layers.active", block["active"]),
        _layer("layers.nwell", block["nwell"]),
    )


def _label_layers(block: Mapping[str, Any]) -> ExtractionDeck:
    """The deck ``block``'s conductor and label layers describe, every device
    layer still unbound."""
    metals = tuple(
        _layer(f"layers.metals[{index}]", entry)
        for index, entry in enumerate(_nonempty_array("layers.metals", block["metals"]))
    )
    # No ``null`` here: ``vias`` is positional (``vias[i]`` joins ``metals[i]``
    # to ``metals[i + 1]``), so dropping an entry would renumber those above.
    vias = tuple(
        _layer(f"layers.cuts[{index}]", entry)
        for index, entry in enumerate(
            _array("layers.cuts", block["cuts"], len(metals) - 1)
        )
    )
    return ExtractionDeck(
        active=UNBOUND_LAYER,
        poly=_layer("layers.poly", block["poly"]),
        nwell=UNBOUND_LAYER,
        contact=_layer("layers.contact", block["contact"]),
        metals=metals,
        vias=vias,
        poly_label=(
            _layer("layers.poly_label", block["poly_label"])
            if block.get("poly_label") is not None
            else None
        ),
        metal_labels=tuple(
            None if entry is None else _layer(f"layers.metal_labels[{index}]", entry)
            for index, entry in enumerate(
                _array(
                    "layers.metal_labels",
                    block.get("metal_labels", [None] * len(metals)),
                    len(metals),
                )
            )
        ),
        substrate_net=_node_name(
            "layers.substrate_net", block.get("substrate_net", "vsubs")
        ),
    )


def _reject_duplicate_layers(deck: ExtractionDeck) -> None:
    """Two conductor roles on one layer/datatype would silently merge nets."""
    entries = [("poly", deck.poly), ("contact", deck.contact)]
    entries += [(f"metals[{i}]", layer) for i, layer in enumerate(deck.metals)]
    entries += [(f"cuts[{i}]", layer) for i, layer in enumerate(deck.vias)]
    if deck.active != UNBOUND_LAYER:
        entries += [("active", deck.active), ("nwell", deck.nwell)]
    seen: dict[tuple[int, int], str] = {}
    for role, layer in entries:
        first = seen.setdefault(layer, role)
        if first != role:
            raise ParasiticsFileError(
                f"layers.{role} duplicates layers.{first} on {layer[0]}/{layer[1]} "
                "-- each role needs its own layer/datatype"
            )


def layer_deck(block: Mapping[str, Any]) -> ExtractionDeck:
    """The :class:`~klayout_tools.decks.ExtractionDeck` a validated
    ``layers`` block describes."""
    deck = _label_layers(block)
    active, nwell = _device_layers(block)
    deck = replace(deck, active=active, nwell=nwell)
    _reject_duplicate_layers(deck)
    return deck


def require_devices(parasitics: ParasiticsDeck, deck: ExtractionDeck) -> None:
    """``diffusion``/``diffusion_contacts`` measure MOS source/drain
    geometry, which only exists once ``active``/``nwell`` are bound."""
    if deck.active != UNBOUND_LAYER:
        return
    bound = [
        key
        for key, modelled in (
            ("diffusion", parasitics.diffusion is not None),
            ("diffusion_contacts", bool(parasitics.diffusion_contacts)),
        )
        if modelled
    ]
    if bound:
        raise ParasiticsFileError(
            f"{', '.join(map(repr, bound))} need(s) MOS source/drain geometry: "
            "bind layers.active and layers.nwell, or write null"
        )


# --------------------------------------------------------------------------- #
# Which use of the file this is
# --------------------------------------------------------------------------- #


def resolve_layers(
    document: Mapping[str, Any], deck: ExtractionDeck | None
) -> tuple[int, Mapping[str, Any] | None]:
    """``(n_metals, layers)``: how many metal levels the file's lists describe
    and the validated ``layers`` block of a deck-less file. With ``deck`` the
    count is the curated stack's and the block is ``None`` (and refused if
    present, since the curated deck already binds every role).
    """
    if deck is not None:
        if "layers" in document:
            raise ParasiticsFileError(
                "'layers' is not allowed with --deck: the curated deck already "
                "binds every role to a layer/datatype"
            )
        return len(deck.metals), None
    if "layers" not in document:
        raise ParasiticsFileError(
            "without --deck the file needs a 'layers' block binding each "
            "role to a layer/datatype"
        )
    block = _object("layers", document["layers"])
    _reject_unknown("layers", block, _LAYER_KEYS)
    _require_keys("layers", block, _REQUIRED_LAYER_KEYS)
    return len(_nonempty_array("layers.metals", block["metals"])), block
