"""RF MOS model mapping and parsed card parameters for the CMOS5L reader."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping, Sequence
from typing import Any

from .lvs_runset_sg13g2_cards import sg13g2_model_name
from .netlist_reader_parameters import reader_parameters_complete

#: The class of each MOS model in RF mode: ``RF_TO_BASE_MOS_MODEL`` of
#: ``sg13cmos5l.lvs`` (``rule_decks/globals.lvs``), inverted and upper-cased.
_RF_MOS_CLASS = {
    "SG13_LV_NMOS": "RFNMOS",
    "SG13_HV_NMOS": "RFNMOSHV",
    "SG13_LV_PMOS": "RFPMOS",
    "SG13_HV_PMOS": "RFPMOSHV",
}
_BASE_OF_RF_MOS_CLASS = {rf: base for base, rf in _RF_MOS_CLASS.items()}

#: Complete evaluated MOS parameters for each (circuit, device name).
#: None means a duplicate name or parameters whose equality is unproven.
MosParameterKey = tuple[tuple[str, float], ...]
MosCardParameters = dict[tuple[str, str], MosParameterKey | None]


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


def _mos_parameter_key(params: Mapping[str, Any]) -> MosParameterKey | None:
    """Keep even parameters the stock MOS class drops, such as NG.

    The pinned reader removes RFMODE after choosing the model class.
    An unresolved expression or nonnumeric/nonfinite value cannot establish
    equality, so such cards are never folded.
    """
    values = {name: value for name, value in params.items() if name != "RFMODE"}
    if any(
        type(value) not in (int, float) or not math.isfinite(value)
        for value in values.values()
    ):
        return None
    return tuple(sorted(values.items()))


def with_rf_mos_classes(
    delegate: Any,
    deck_file: str | None,
    mos_parameters: MosCardParameters | None = None,
) -> Any:
    """``delegate`` (a ``NetlistSpiceReaderDelegate`` class) extended to name
    each ``M`` card by :func:`rf_mos_class`, where the deck's reader does
    (:func:`names_rf_mos_by_class`); for any other deck, ``delegate`` itself.
    When collecting census parameters, the outer card-name delegate has
    already supplied the full device name (e.g. M1).
    """
    if not names_rf_mos_by_class(deck_file):
        return delegate

    class _RfMosClasses(delegate):
        _complete_mos_card = False

        def parse_element(self, s: str, element: str) -> Any:
            card = super().parse_element(s, element)
            # The reader calls element after parsing this card. Even parsed
            # values are unsafe fold evidence if a suffix was discarded.
            self._complete_mos_card = (
                mos_parameters is not None
                and element == "M"
                and reader_parameters_complete(s)
            )
            return card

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
                if mos_parameters is not None:
                    key = (circuit.name, name.upper())
                    mos_parameters[key] = (
                        _mos_parameter_key(params)
                        if self._complete_mos_card and key not in mos_parameters
                        else None
                    )
                    self._complete_mos_card = False
            return super().element(circuit, element, name, model, value, nets, params)

    return _RfMosClasses
