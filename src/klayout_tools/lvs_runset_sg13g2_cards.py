"""Native IHP bipolar, MOS and passive reference cards for the
``klayout-runset`` engine (issues #7836, #7855, #9437).

IHP's ``sg13g2.lvs`` and ``sg13cmos5l.lvs`` readers share one delegate
(``CUSTOM_READER`` in ``rule_decks/globals.lvs``, ``rule_decks/
custom_reader.lvs``), which turns only ``M``/``C``/``R``/``Q``/``L``/``D``
cards into devices. An ``X`` call to ``npn13G2v`` is therefore read as a call
to an undefined subcircuit and the device is never compared, and the generic
``subckt-call`` conversion writes a MOS call as ``nfet``/``pfet``, which no
runset class matches. This module writes the plain-element card the reader
pairs with, in exactly the form the pinned PDKs' own xschem symbols emit for
LVS (``ihp-sg13g2/libs.tech/xschem/sg13g2_pr/<model>.sym``, ``lvs_format``;
``sg13cmos5l_pr`` for the sibling runset):

* ``npn13G2v``: ``Q<n> C B E S npn13G2v le=<El>u we=120n m=<Nx>``
* ``npn13G2l``: ``Q<n> C B E S npn13G2l le=<El>u we=70n m=<Nx>``
* ``npn13G2``: ``Q<n> C B E S npn13G2 le=900n we=70n m=<Nx>``
* ``pnpMPA``: ``Q<n> C B E pnpMPA a=<m^2> p=<m> m=<m>``
* ``sg13_{lv,hv}_{n,p}mos``: ``M<n> D G S B <model> w= l= ng= m=``
* ``cap_cmim``: ``C<n> PLUS MINUS cap_cmim w= l= m=``
* ``rppd``/``rhigh``/``rsil``: ``R<n> A B SUB <model> w= l= m= [b=] [ps=]``

``El`` is in micrometres, so the symbol's ``El * 1e-6`` is the ``u`` suffix.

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

import re
from collections.abc import Sequence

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
        multiplicity = params.get("nx", "1")
        return " ".join(
            [
                f"Q{tokens[0]}",
                *nodes,
                callee,
                f"le={le}",
                f"we={we}",
                f"m={multiplicity}",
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
