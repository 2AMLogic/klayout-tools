"""Native IHP bipolar, MOS and passive reference cards for the
``klayout-runset`` engine (issues #7836, #7855, #9437).

IHP's ``sg13g2.lvs`` and ``sg13cmos5l.lvs`` readers share one delegate
(``CUSTOM_READER`` in ``rule_decks/globals.lvs``, ``rule_decks/
custom_reader.lvs``), which turns only ``M``/``C``/``R``/``Q``/``L``/``D``
cards into devices. An ``X`` call to ``npn13G2v`` is therefore read as a call
to an undefined subcircuit and the device is never compared, and the generic
``subckt-call`` conversion writes a MOS call as ``nfet``/``pfet``, which no
runset class matches. This module writes the plain-element card the reader
pairs with, in the form the pinned PDKs' own xschem symbols emit for LVS
(``ihp-sg13g2/libs.tech/xschem/sg13g2_pr/<model>.sym``, ``lvs_format``;
``sg13cmos5l_pr`` for the sibling runset), except the three NPNs (#11558):

* ``npn13G2v``: ``Q<n> C B E S npn13G2v le=<El>u we=120n nx=<Nx> m=<m>``
* ``npn13G2l``: ``Q<n> C B E S npn13G2l le=<El>u we=70n nx=<Nx> m=<m>``
* ``npn13G2``: ``Q<n> C B E S npn13G2 le=900n we=70n nx=<Nx> m=<m>``
* ``pnpMPA``: ``Q<n> C B E pnpMPA a=<m^2> p=<m> m=<m>``
* ``sg13_{lv,hv}_{n,p}mos``: ``M<n> D G S B <model> w= l= ng= m=``
* ``cap_cmim``: ``C<n> PLUS MINUS cap_cmim w= l= m=``
* ``rppd``/``rhigh``/``rsil``: ``R<n> A B SUB <model> w= l= m= [b=] [ps=]``

``El`` is in micrometres, so the symbol's ``El * 1e-6`` is the ``u`` suffix.
An NPN states ``nx`` and ``m`` as the runset compares them, not ``m=@Nx`` (#11558).

An ideal ``L`` bound through ``reference.ideal_passives`` (issue #11087) is
written by :func:`inductor_card`, the symbols' ``lvs_format`` for the two
inductor models (an ``X`` call to either is :func:`rf_card`'s):

* ``inductor``: ``L<n> A B SUB inductor w= s= d= nr_r= m=``; ``inductor3``:
  ``L<n> A TAP B SUB inductor3 w= s= d= nr_r= m=`` (the tap sits between the
  two signal terminals, as the symbol numbers its pins)

The lateral ``pnpMPA`` is a three-terminal device whose reader takes
``a``/``p``/``m`` in metres (``map_bjt_params``), not ``le``/``we``. Its
symbol emits ``a=[ev7 {@w * @l}] p=[ev7 {(@w + @l) * 2}]``, and an xschem
*simulation* export keeps those brace expressions unevaluated (Tcl cannot
read SPICE suffixes), so the call arrives as ``a={ 1u * 2u }``: the area and
perimeter are evaluated here, from the call's own ``a``/``p`` or from its
``w``/``l``, and written as ``ev7`` writes them (``%.7g``).

The passives are written with the generic conversion's ``A=``/``P=`` and
positional ``0`` value left out on purpose (issue #7855). ``CustomReader``
(``rule_decks/custom_reader.lvs``) maps a ``cap_cmim`` card's ``W``/``L`` onto
the device's first two parameters, and ``min_caps(1e-18)`` in ``sg13g2.lvs``
purges a capacitor whose first parameter is ``0``; a card without ``w``/``l``
reads as ``0`` and is purged before ``compare``. A resistor card with a
positional ``0`` after the model is read by ``rewrite_res_from_model_position``
with the model one field too far right, and the generic conversion also
dropped ``m``/``b``/``ps``, which the deck compares. The resistor form here is
the three-terminal ``R n1 n2 <sub> <model> <params>`` the deck documents and
the PDK's own ``res_devices`` CDL controls use; ``b`` and ``ps`` are carried
as written, never defaulted.

A call this module cannot convert faithfully is *not* guessed at: it returns
``None`` and the call stays an ``X`` card for the unresolved-call scan to
report. A card that is already native in the source never goes through the
pass: :func:`native_source_cards` names those lines, so the caller keeps them
from the generic conversion as well (issue #8983)."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from typing import Any

from .lvs_base import LvsError

#: Bipolar callee (upper-cased) -> ``(we, le)``; a ``None`` ``le`` is the
#: call's own ``El`` (micrometres), which the model has no safe default for.
_BIPOLAR: dict[str, tuple[str, str | None]] = {
    "NPN13G2V": ("120n", None),
    "NPN13G2L": ("70n", None),
    "NPN13G2": ("70n", "900n"),
}

#: The lateral PNP (upper-cased): a three-terminal ``C B E`` card whose
#: ``a``/``p``/``m`` the reader takes in metres (issue #9437).
_PNP = frozenset({"PNPMPA"})

#: The MOS classes ``rule_decks/mos_extraction.lvs`` extracts.
_MOS = frozenset({"SG13_LV_NMOS", "SG13_LV_PMOS", "SG13_HV_NMOS", "SG13_HV_PMOS"})

#: The old RF MOS model names: the keys of ``RF_TO_BASE_MOS_MODEL`` in both
#: pinned runsets' ``rule_decks/globals.lvs``.
_RF_MOS = frozenset({"RFNMOS", "RFNMOSHV", "RFPMOS", "RFPMOSHV"})

#: Passive callee (upper-cased) -> ``(card prefix, terminal count,
#: optional parameters carried when the call gives them)``. ``w``/``l`` are
#: required and ``m`` defaults to the symbol's ``1``; the optional names are
#: exactly the ones ``CustomReader#map_resistor_params`` reads and compares.
_PASSIVES: dict[str, tuple[str, int, tuple[str, ...]]] = {
    "CAP_CMIM": ("C", 2, ()),
    "RPPD": ("R", 3, ("b", "ps")),
    "RHIGH": ("R", 3, ("b", "ps")),
    "RSIL": ("R", 3, ("b", "ps")),
}

# Native model-last card shapes, including the RF devices.
PASSIVE_CARD_SHAPES = {
    **{name: (prefix, pins) for name, (prefix, pins, _) in _PASSIVES.items()},
    "INDUCTOR": ("L", 3),
    "INDUCTOR3": ("L", 4),
    "SG13_HV_SVARICAP": ("C", 4),
}

#: The native three-terminal ``D`` models (issues #9814, #9821):
#: ``D<n> vdd pad vss <model> [m=]``, the form the PDK's xschem symbols and the
#: foundry ``esd_ptap`` CDL use. KLayout's own ``D`` handler takes two nodes.
#: The set is the foundry's rule, not a list of names: IHP's reader
#: (``CustomReader#parse_element`` and ``#create_diode`` in
#: ``rule_decks/custom_reader.lvs``) takes a ``D`` card whose text names one of
#: these tokens as a three-node device, so the ``diodev*``/``idiodev*`` ESD
#: clamps, the ``schottky*`` diodes and ``isolbox`` are all read. Matching the
#: normalized model field, not the whole card as the foundry does, keeps a net
#: named like a token from widening what is recognised.
_THREE_TERMINAL_D_TOKENS = ("DIODEV", "SCHOTTKY", "ISOLBOX")
_ESD_CLAMP_TERMINALS = 3

#: The one token whose class turns parallel combination off. The pinned
#: ``Isolbox3Term`` (``rule_decks/custom_isolbox_extractor.lvs``) sets
#: ``supports_parallel_combination = false`` and no combiner, and
#: ``create_diode`` tests it first, so the other models, which read as the
#: default ``Esd3Term``, fold identical parallel cards and this one never does.
_UNFOLDED_D_TOKEN = "ISOLBOX"

#: IHP CDL permits a standalone slash between the pins and the model.
_CDL_SEPARATOR = re.compile(r"\s+/\s+")

#: A bare micrometre value: a unit suffix would scale it a second time.
_PLAIN_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")

_TERMINALS = 4
_CDL_MODEL = re.compile(r"\$\[(.+)\]")


def sg13g2_model_name(name: object, element: str | None = None) -> str:
    """The upper-cased model name as the IHP reader sees it in native CDL."""
    text = str(name or "").upper()
    wrapped = _CDL_MODEL.fullmatch(text)
    if wrapped:
        return wrapped.group(1)
    # IHP also accepts bare $rppd, $rhigh and $rsil on poly resistor cards.
    bare = text.removeprefix("$")
    if element == "R" and PASSIVE_CARD_SHAPES.get(bare) == ("R", 3):
        return bare
    return text


def stand_in_card(card: str, element: str) -> tuple[str, str]:
    """``(card, element)`` to re-parse a valueless ``R``/``C``/``L`` card the
    plain parse refused: the retries of IHP's ``CustomReader#parse_element``
    (``rule_decks/custom_reader.lvs``), in its order. A varactor is read as an
    ``M`` card, a four-net ``inductor3`` as an ``M`` card with a stand-in
    ``L=0``, anything else with a stand-in ``C=0``/``R=0``/``L=0``.

    Moved verbatim out of ``lvs_runset_reference`` (file-size ratchet, #9814)."""
    low = card.lower()
    if element == "C" and "varicap" in low:
        return card, "M"
    if element == "L" and "inductor3" in low:
        return f"{card} L=0", "M"
    return f"{card} {element}=0", element


def is_esd_clamp(element: str, model: str, terminals: Sequence[object]) -> bool:
    """Whether a card is a native three-terminal ``D`` device: a ``D`` card of
    exactly :data:`_ESD_CLAMP_TERMINALS` nets whose model name contains one of
    :data:`_THREE_TERMINAL_D_TOKENS` (case-insensitively), as IHP's reader
    decides it. Any other three-terminal ``D`` card, and a recognised model on
    another net count, is unsupported and stays refused.

    Recognition says nothing about counting: see :func:`folds_in_parallel`."""
    name = model.upper()
    return (
        element == "D"
        and len(terminals) == _ESD_CLAMP_TERMINALS
        and any(token in name for token in _THREE_TERMINAL_D_TOKENS)
    )


def folds_in_parallel(model: str) -> bool:
    """Whether the deck folds identical parallel cards of a recognised
    three-terminal ``D`` model into one multiplied device. Only ``isolbox``
    does not (:data:`_UNFOLDED_D_TOKEN`), so its cards each count."""
    return _UNFOLDED_D_TOKEN not in model.upper()


def _esd_clamp_card(reader: Any, s: str, element: str) -> Any | None:
    """The parsed card for a native ESD clamp ``D`` card ``s``, else ``None``
    (so the caller defers to KLayout's own parse).

    KLayout refuses a three-node ``D`` card inside ``parse_element``, before
    the delegate's ``element`` is reached, so the card is built here from the
    reader's own component split. Preserve the nets and parameters and
    normalize the CDL model wrapper and pin/model slash before recognition."""
    import klayout.db as kdb

    if element != "D":
        return None
    try:
        parts = reader.parse_element_components(
            _CDL_SEPARATOR.sub(" ", s), reader.variables()
        )
    except RuntimeError:
        return None
    *nets, model = parts.strings or [""]
    model = sg13g2_model_name(model, element)
    if not is_esd_clamp(element, model, nets):
        return None
    card = kdb.ParseElementData()
    card.net_names, card.model_name = nets, model
    card.parameters, card.value = parts.parameters, 0.0
    return card


def with_esd_clamps(
    delegate: Any,
    create_device: Callable[[Any, str, str, Sequence[Any], dict[str, Any]], None],
    registry: dict[str, Any],
) -> Any:
    """``delegate`` (a ``NetlistSpiceReaderDelegate`` class) extended to keep
    the native ESD clamp ``D`` cards (issue #9814); any other card is read as
    ``delegate`` reads it, so an unsupported three-terminal ``D`` card still
    raises.

    A clamp is added with ``create_device(circuit, name, model, nets,
    registry)``: a device of a generic class with one terminal per net. It
    never reaches KLayout's own ``D`` handler, which would first register a
    two-terminal class under the clamp's name and then refuse the third net.

    A wrapper rather than branches in the delegate it extends, which sits at
    the complexity ceiling (``check_complexity_baseline.py``)."""

    class _EsdClamps(delegate):
        def parse_element(self, s: str, element: str) -> Any:
            clamp = _esd_clamp_card(self, s, element)
            return super().parse_element(s, element) if clamp is None else clamp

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
            if not is_esd_clamp(element, model, nets):
                return super().element(
                    circuit, element, name, model, value, nets, params
                )
            create_device(circuit, name, model, nets, registry)
            return True

    return _EsdClamps


def _reader_rf_mode(model: str, params: dict[str, Any]) -> float | None:
    """The RF mode, off (``0.0``) or on (``1.0``), the pinned readers give an
    ``M`` card (``map_mos_model`` in ``rule_decks/custom_reader.lvs``): an
    evaluated ``rfmode`` is on from ``0.5`` up, and without one only an ``rf*``
    model name (:data:`_RF_MOS`) is on. ``None`` when the stated value is not a
    finite number."""
    if "RFMODE" not in params:
        return float(sg13g2_model_name(model) in _RF_MOS)
    mode = params["RFMODE"]
    if not isinstance(mode, (int, float)) or not math.isfinite(mode):
        return None
    return float(mode >= 0.5)


def with_card_names(
    delegate: Any, mos_modes: dict[tuple[str, str], float] | None = None
) -> Any:
    """``delegate`` (a ``NetlistSpiceReaderDelegate`` class) extended to name
    each device after its whole card, element letter included: KLayout drops
    the letter, so ``M1`` and ``C1`` would both be ``1`` to the source census's
    card lookup (issue #11168). Wrap it outermost, so it names every device
    the wrapped delegates create."""

    class _CardNames(delegate):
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
            card = element + name
            if mos_modes is not None and element == "M":
                mode = _reader_rf_mode(model, params)
                if mode is not None:
                    mos_modes[circuit.name, card.upper()] = mode
            return super().element(circuit, element, card, model, value, nets, params)

    return _CardNames


def native_primitive_names() -> frozenset[str]:
    """Upper-cased callee names this module writes native cards for."""
    return frozenset(_BIPOLAR) | _PNP | _MOS | frozenset(_PASSIVES)


def native_source_cards(lines: Sequence[str], explicit: frozenset[str]) -> set[int]:
    """Indices of the ``M``/``C``/``R`` lines already in the native model-last
    form (issue #8983), to keep as written like a card written from a call.

    With ``reference.deck`` set, the generic conversion otherwise rewrote such
    a card for KLayout's stock reader: the model to ``nfet``/``pfet``,
    ``w=``/``l=`` to ``A=``/``P=``, a resistor with a positional ``0`` and no
    ``m``/``b``/``ps``. A model an ``explicit`` ``device_map`` entry names is
    left to that conversion, as a call's is."""
    from .netlist_normalize import split_params, tokenize

    kept: set[int] = set()
    for i, line in enumerate(lines):
        head = line.split(None, 1)
        if not head or head[0][:1].lower() not in "mcr":
            continue
        positional, _ = split_params(tokenize(line)[1:])
        name = positional[-1] if positional else ""
        if name.upper() in native_primitive_names() and name not in explicit:
            kept.add(i)
    return kept


def passive_card(
    instance: str, nodes: list[str], callee: str, params: dict[str, str]
) -> str | None:
    """Write a supported native R/C card, preserving its instance name."""
    rule = _PASSIVES.get(callee.upper())
    if rule is None:
        return None
    prefix, terminals, optional = rule
    if instance[:1].upper() != prefix:
        return None
    if len(nodes) != terminals or not params.get("w") or not params.get("l"):
        return None
    written = {
        "w": params["w"],
        "l": params["l"],
        "m": params.get("m", "1"),
        **{key: params[key] for key in optional if key in params},
    }
    return " ".join(
        [
            instance,
            *nodes,
            callee,
            *(f"{key}={value}" for key, value in written.items()),
        ]
    )


#: The geometry ``CustomReader#map_inductor_params`` reads, in the pinned
#: symbols' ``lvs_format`` order (``rule_decks/custom_reader.lvs``). It takes
#: no ``l``: ``w``, ``s`` and ``d`` are the winding width, spacing and outer
#: diameter, ``nr_r`` the number of turns.
_INDUCTOR_GEOMETRY = ("w", "s", "d", "nr_r")


def inductor_card(
    instance: str, nodes: list[str], callee: str, params: dict[str, str]
) -> str | None:
    """Write a supported native ``inductor``/``inductor3`` card for a bound
    ideal ``L`` (issue #11087), or ``None`` when ``callee`` is not one of the
    two models, ``instance`` is not an ``L``, ``nodes`` is not the shape's
    terminal count or a geometry value is missing.

    The pinned symbols' ``lvs_format``: the ideal inductance is replaced, and
    the card's own ``m`` is carried as written (default ``1``), as the R/C
    cards do. The reader ignores ``m`` for an inductor."""
    shape = PASSIVE_CARD_SHAPES.get(callee.upper())
    if shape is None or shape[0] != "L" or instance[:1].upper() != "L":
        return None
    if len(nodes) != shape[1] or any(not params.get(key) for key in _INDUCTOR_GEOMETRY):
        return None
    written = {key: params[key] for key in _INDUCTOR_GEOMETRY}
    written["m"] = params.get("m", "1")
    return " ".join(
        [
            instance,
            *nodes,
            callee,
            *(f"{key}={value}" for key, value in written.items()),
        ]
    )


def _pnp_geometry(params: dict[str, str]) -> tuple[float, float] | None:
    """``(area m^2, perimeter m)`` a lateral-PNP call states: its own ``a``
    and ``p``, else ``w * l`` and ``2 * (w + l)`` as the reader derives them;
    ``None`` unless both evaluate to plain numbers.

    A value is a number, a brace expression of them (``{ 1u * 2u }``, also
    naming the call's other parameters) or a sibling parameter. A *bare*
    literal (no suffix, no exponent) is refused rather than assumed to be
    metres, as :func:`netlist_normalize._parse_um` refuses it: every literal
    the symbol emits is unambiguous, so a bare one is a unit mistake that
    would otherwise pair the device with a 1e12x-wrong area."""
    from .netlist_normalize import UnresolvedExpression, resolve_value

    given = ("a", "p") if "a" in params and "p" in params else ("w", "l")
    values = []
    for name in given:
        if name not in params:
            return None
        try:
            value, scaled = resolve_value(params[name], [params])
        except UnresolvedExpression:
            return None
        if not scaled:
            return None
        values.append(value)
    if given == ("w", "l"):
        return values[0] * values[1], 2 * (values[0] + values[1])
    return values[0], values[1]


def _pnp_card(
    tokens: list[str], nodes: list[str], callee: str, params: dict[str, str]
) -> str | None:
    """``Q<n> C B E pnpMPA a=<m^2> p=<m> m=<m>``, the symbol's ``lvs_format``
    with its expressions evaluated; ``None`` when the call is not three
    terminals or states no complete geometry."""
    geometry = _pnp_geometry(params) if len(nodes) == 3 else None
    if geometry is None:
        return None
    area, perimeter = geometry
    return " ".join(
        [
            f"Q{tokens[0]}",
            *nodes,
            callee,
            f"a={area:.7g}",
            f"p={perimeter:.7g}",
            f"m={params.get('m', '1')}",
        ]
    )


def native_card(
    tokens: list[str], positional: list[str], params: dict[str, str]
) -> str | None:
    """The native card for the ``X`` call ``tokens``, or ``None`` when it
    cannot be written faithfully.

    ``positional`` is the call's nodes plus the callee, and ``params`` its
    ``key=value`` map with lower-cased keys (``split_params``)."""
    nodes, callee = positional[:-1], positional[-1]
    key = callee.upper()
    if key in _PASSIVES:
        return passive_card(_PASSIVES[key][0] + tokens[0], nodes, callee, params)
    if key in _PNP:
        return _pnp_card(tokens, nodes, callee, params)
    if len(nodes) != _TERMINALS:
        return None
    if key in _BIPOLAR:
        we, le = _BIPOLAR[key]
        if le is None:
            micrometres = params.get("el", "")
            if not _PLAIN_NUMBER.fullmatch(micrometres):
                return None
            le = f"{micrometres}u"
        return " ".join(
            [
                f"Q{tokens[0]}",
                *nodes,
                callee,
                f"le={le}",
                f"we={we}",
                f"nx={params.get('nx', '1')}",
                f"m={params.get('m', '1')}",
            ]
        )
    if key in _MOS and "w" in params and "l" in params:
        rest = [t for t in tokens[1:] if t.lower() != "params:"]
        return " ".join([f"M{tokens[0]}", *rest])
    return None


def rf_card(tokens: list[str], positional: list[str]) -> str:
    """The native ``L``/``C`` card for an ``X`` call to an RF primitive
    (``inductor``, ``inductor3`` or ``sg13_hv_svaricap``): the shape's card
    letter ahead of the call's tokens, the ``PARAMS:`` separator left out.
    Raises ``LvsError`` when the call does not carry the shape's terminals."""
    name = positional[-1]
    prefix, count = PASSIVE_CARD_SHAPES[name.upper()]
    terminals = len(positional) - 1
    if terminals != count:
        raise LvsError(f"SG13G2 {name} requires {count} terminals, got {terminals}")
    return " ".join(
        [prefix + tokens[0][1:], *(t for t in tokens[1:] if t.lower() != "params:")]
    )
