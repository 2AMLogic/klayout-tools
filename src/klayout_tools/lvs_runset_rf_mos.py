"""RF MOS model mapping for the ``sg13cmos5l.lvs`` reference reader."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

from .lvs_runset_sg13g2_cards import sg13g2_model_name

#: The class of each MOS model in RF mode: ``RF_TO_BASE_MOS_MODEL`` of
#: ``sg13cmos5l.lvs`` (``rule_decks/globals.lvs``), inverted and upper-cased.
_RF_MOS_CLASS = {
    "SG13_LV_NMOS": "RFNMOS",
    "SG13_HV_NMOS": "RFNMOSHV",
    "SG13_LV_PMOS": "RFPMOS",
    "SG13_HV_PMOS": "RFPMOSHV",
}
_BASE_OF_RF_MOS_CLASS = {rf: base for base, rf in _RF_MOS_CLASS.items()}


def names_rf_mos_by_class(deck_file: str | None) -> bool:
    """Whether the runset's reader turns a MOS card's ``rfmode`` into a device
    class of its own: ``sg13cmos5l.lvs`` does (``rfnmos``, ...), while
    ``sg13g2.lvs`` keeps one class per model plus an ``rfmode`` parameter."""
    return bool(deck_file) and os.path.basename(str(deck_file)) == "sg13cmos5l.lvs"


def rf_mos_class(model: str, params: Mapping[str, Any]) -> str:
    """The class ``sg13cmos5l.lvs`` gives an ``M`` card of ``model``
    (``CustomReader#map_mos_model``, issue #11169).

    ``params`` are the card's as KLayout parsed them. An ``rfmode`` of at least
    0.5 selects the RF class and a lower one the base class, whichever of the
    two names the card carries; the reader's ``to_f`` reads a word or a
    comparison's boolean as ``0``. Without ``rfmode``, or where its expression
    has no value (``None``), the name stands. Any model other than the four MOS
    and their ``rf*`` names is returned unchanged."""
    name = sg13g2_model_name(model, "M")
    base = _BASE_OF_RF_MOS_CLASS.get(name, name)
    if base not in _RF_MOS_CLASS:
        return model
    value = params.get("RFMODE")
    if value is None:
        is_rf = name in _BASE_OF_RF_MOS_CLASS
    else:
        # Not ``isinstance``: a ``bool`` is an ``int`` here, but ``0`` to ``to_f``.
        is_rf = type(value) in (int, float) and value >= 0.5
    return _RF_MOS_CLASS[base] if is_rf else base


def with_rf_mos_classes(delegate: Any, deck_file: str | None) -> Any:
    """``delegate`` (a ``NetlistSpiceReaderDelegate`` class) extended to name
    each ``M`` card by :func:`rf_mos_class`, where the deck's reader does
    (:func:`names_rf_mos_by_class`); for any other deck, ``delegate`` itself."""
    if not names_rf_mos_by_class(deck_file):
        return delegate

    class _RfMosClasses(delegate):
        def element(
            self,
            circuit: Any,
            element: str,
            name: str,
            model: str,
            value: float,
            nets: Sequence[Any],
            params: dict[str, Any],
        ) -> bool:
            if element == "M":
                model = rf_mos_class(model, params)
            return super().element(circuit, element, name, model, value, nets, params)

    return _RfMosClasses
