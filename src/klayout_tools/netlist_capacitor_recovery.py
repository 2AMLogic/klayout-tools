"""Recover a capacitor device's real device-class name across a
``klt extract``-written, bare-``C``-card SPICE round trip (issue #1876).

**Background.** Issue #1558 stopped ``klt extract -o netlist.spice`` from
writing an unbound capacitor's device-class name as a trailing (4th) token
on its ``C`` card (``C$1 a b 1.19e-13 <class>``), because ngspice's native
``C``-element parser reads that token as a required capacitor ``.model``
reference -- and no deck's internal capacitor-class label is a real
``.model``/``.subckt`` name. The card is now bare and value-only
(``C$1 a b 1.19e-13``), simulatable, but with nothing in the card's text
for ``kdb.NetlistSpiceReader`` to recover the class from on read-back --
it registers the device under KLayout's generic/anonymous capacitor class
(name ``"CAP"``) instead, breaking ``klt lvs``'s name-based device-class
correspondence whenever the *other* side of the compare (a hand-authored/
schematic-derived reference, or a pre-#1558 ``klt``-extracted layout
netlist) names the class explicitly.

**The fix.** ``kdb.NetlistSpiceWriter`` itself (not ``klt`` code) already
emits one ``* device instance <name> <transform...> <x,y> [<class>]``
comment line immediately before *every* device card it writes, trailing
class name included -- see
:func:`klayout_tools.pdk_models.create_model_binding_delegate`'s own
docstring; ``tests/test_extract.py`` locks the exact comment text. This
module scans a SPICE netlist's own
text for that comment (:func:`parse_capacitor_class_comments`) and builds a
``kdb.NetlistSpiceReaderDelegate``-backed reader
(:func:`make_capacitor_class_recovery_reader`) that reattaches the recovered
class to an otherwise-bare ``C`` card's device -- instead of falling back to
KLayout's generic ``CAP`` class -- while deferring every other device/card to
KLayout's own default reading behaviour, byte-for-byte unchanged.

A missing or malformed comment (a hand-edited file, or a bare ``C`` card
KLayout's own writer -- not ``klt`` -- produced with no preceding
device-instance comment) degrades gracefully: the device reads as the
generic ``CAP`` class, as it did before this module existed. This never
changes what is written to disk -- only how ``klt`` re-reads a netlist for
``klt lvs``'s pre-extracted ``layout.netlist`` and reference reads; the
#1558 card format is unaffected.

**Custom device classes round-tripped as ``X`` subcircuit calls (issue
#1942).** A device class ``klt extract`` recognises through a custom
``kdb.GenericDeviceExtractor`` -- today, exactly
:class:`~klayout_tools.decks.MomCapacitorDevice` (IHP's ``cap_cmomi``/
``cap_cmomf`` MoM capacitors, issue #1466) -- has no native SPICE element
letter (it is not MOS/resistor/capacitor/bipolar/diode-shaped), so
``kdb.NetlistSpiceWriter`` writes it as an ``X`` subcircuit-call card (e.g.
``XD_$1 A B cap_cmomi W=1U L=2U`` -- unit-suffixed and ``PARAMS:``-free as
of issue #2355; the ``PARAMS:`` separator is still accepted on read, since
KLayout's own reader treats it as an optional no-op token). Read back
through a plain ``kdb.NetlistSpiceReader()``, an ``X`` card naming an
undefined subcircuit synthesises an *abstract circuit* whose parameters
are baked into its mangled name (``CAP_CMOMI(L=2U,W=1U)``) -- compared by
that name string, never as a device: invisible to the census and
``options.parameter_tolerance``, and any mismatch degrades to a generic
``circuit could not be matched`` triple.

:func:`custom_device_classes_for_deck` reads the same
``ExtractionDeck.mom_capacitors`` table :func:`klayout_tools.extract
._build_mom_capacitor_extractor` (the layout-extraction side) registers its
device classes from, and :func:`make_capacitor_class_recovery_reader`'s
``custom_device_classes`` parameter wires a ``wants_subcircuit``/``element``
override that recognises an ``X`` card naming one of those classes and
creates a real :class:`~klayout.db.Device` of a
:func:`klayout_tools.extract.mom_capacitor_device_class`-shaped
``DeviceClass`` instead -- so both sides of a compare (a pre-extracted
``layout.netlist`` with ``layout.deck`` given, and a ``reference.netlist``
with ``reference.deck`` given) recognise the identical device class for the
identical name, and the device participates in ``klt lvs``'s ordinary
device-level compare (census, ``parameter_tolerance``, named
``device.unmatched``/``device.property`` mismatches) like an M/R/C/D card
already does. Without a resolved deck on that side, this recognition cannot
run -- the ``X`` card still degrades to the pre-#1942 abstract-circuit
fallback described above; see ``docs/cli/lvs.md``'s "Custom device
classes" section.

**Drawn-resistor classes round-tripped as ``X`` subcircuit calls (issue
#1157).** A 3-terminal (bulk-bearing) drawn-resistor class is likewise an
``X`` call; :func:`~klayout_tools.netlist_resistor_recovery
.resistor_classes_for_deck` and :func:`make_capacitor_class_recovery_reader`'s
``resistor_classes`` parameter recover it the same way, and it yields to a
``.subckt`` name the text itself defines (issue #5665) like the MoM claim does
-- see :mod:`klayout_tools.netlist_resistor_recovery`.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .extract_base import MOM_FEED_TOKENS
from .extract_passive_regions import mom_capacitor_device_class
from .netlist_class_registry import shared_device_class as _shared_device_class
from .netlist_inductor_recovery import recover_inductor_x_card
from .netlist_resistor_recovery import (
    bulk_resistor_device_class as bulk_resistor_device_class,
)
from .netlist_resistor_recovery import recover_resistor_x_card
from .netlist_resistor_recovery import (
    resistor_classes_for_deck as resistor_classes_for_deck,
)

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck

#: KLayout's own reader assigns this name to the implicit top-level circuit
#: when a SPICE file has device cards outside any ``.subckt`` block (verified
#: empirically against ``kdb.NetlistSpiceReader``) -- the scanner below starts
#: in this same scope so a (rare) top-level bare capacitor card still
#: recovers correctly, rather than silently never matching because of a
#: circuit-name mismatch between the text scan and the real reader.
_TOP_LEVEL_CIRCUIT_NAME = ".TOP"

_SUBCKT_RE = re.compile(r"^\.subckt\s+(\S+)", re.IGNORECASE)
_ENDS_RE = re.compile(r"^\.ends\b", re.IGNORECASE)
_DEVICE_INSTANCE_COMMENT_RE = re.compile(
    r"^\*\s*device\s+instance\s+(\S+)\s+(.*)$", re.IGNORECASE
)


def _class_name_from_comment_rest(rest: str) -> str | None:
    """The trailing device-class-name token from a `` * device instance
    <name> <rest>`` comment's own ``<rest>`` text, or ``None`` when the
    comment carries no class name at all (an anonymous device class, e.g.
    every ``--parasitics`` ground/coupling capacitor).

    Found by locating the *last* whitespace-separated token containing a
    ``,`` -- KLayout's own ``x,y`` location marker, always comma-joined with
    no internal space, always present -- rather than assuming a fixed token
    count before it. The transform/array-index token(s) between the device
    name and the location are KLayout's own internal writer detail, not part
    of any contract ``klt`` relies on; anchoring on the location token's own
    distinguishing feature (a literal comma no other token in the comment
    carries) keeps this resilient to that detail changing.
    """
    tokens = rest.split()
    location_index = None
    for index, token in enumerate(tokens):
        if "," in token:
            location_index = index
    if location_index is None or location_index == len(tokens) - 1:
        return None
    class_name = " ".join(tokens[location_index + 1 :])
    return class_name or None


def parse_capacitor_class_comments(text: str) -> dict[tuple[str, str], str]:
    """Scan ``text`` (a ``klt extract``-written SPICE netlist, or any SPICE
    text following the same ``kdb.NetlistSpiceWriter`` convention) for
    `` * device instance <name> ... <class>`` comment lines immediately
    followed by that same device's own bare ``C`` card, and return a
    ``{(circuit_name, device_name): class_name}`` map recovering the class
    name for each one found.

    Association is by strict physical adjacency (the comment line
    immediately precedes the device card it describes, exactly as
    ``kdb.NetlistSpiceWriter`` emits it) plus a same-name, same-type sanity
    check against the following card's own leading letter and name --
    deliberately conservative: a mismatch, or no comment at all, simply
    leaves that device out of the returned map (callers degrade gracefully
    to the generic capacitor class for anything not found here, see
    :func:`make_capacitor_class_recovery_reader`).

    The returned map's circuit-name key is upper-cased (issue #2397):
    ``kdb.NetlistSpiceReader`` case-folds every circuit name it reads to
    upper case (verified against ``klayout==0.30.10``) before
    :func:`make_capacitor_class_recovery_reader`'s delegate ever reads
    ``circuit.name`` back to look this map up -- a lower- or mixed-case
    ``.SUBCKT`` name (exactly what ``klt extract --top <lowercase-cell>``
    writes) would otherwise never match its own recovered entry, silently
    falling back to KLayout's generic ``CAP`` class. Upper-casing here, to
    mirror the reader's own fold, keeps both sides of the lookup in the
    same case regardless of which case the source text spells the name in.
    """
    recovered: dict[tuple[str, str], str] = {}
    current_circuit = _TOP_LEVEL_CIRCUIT_NAME
    pending: tuple[str, str] | None = None  # (device_name, class_name)

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("*"):
            match = _DEVICE_INSTANCE_COMMENT_RE.match(line)
            if match:
                device_name = match.group(1)
                class_name = _class_name_from_comment_rest(match.group(2))
                pending = (device_name, class_name) if class_name else None
            else:
                pending = None
            continue

        subckt_match = _SUBCKT_RE.match(line)
        if subckt_match:
            current_circuit = subckt_match.group(1).upper()
            pending = None
            continue
        if _ENDS_RE.match(line):
            current_circuit = _TOP_LEVEL_CIRCUIT_NAME
            pending = None
            continue

        if pending is not None:
            device_name, class_name = pending
            first_token = line.split(None, 1)[0]
            if first_token[:1].upper() == "C" and first_token[1:] == device_name:
                # Device names are upper-cased by `kdb.NetlistSpiceReader`
                # exactly like circuit names are (verified against
                # `klayout==0.30.10`), so the stored key is upper-cased here
                # too -- see this function's own docstring. `element()`'s
                # own `name` argument arrives already upper-cased by the
                # reader, so this keeps both sides of that lookup matching
                # regardless of the source text's own device-name case.
                recovered[(current_circuit, device_name.upper())] = class_name
        pending = None

    return recovered


def custom_device_classes_for_deck(
    deck: ExtractionDeck | None,
) -> dict[str, str]:
    """``{<UPPER-CASED class name>: <canonical class name>}`` for every
    custom (``kdb.GenericDeviceExtractor``-recognised) device class
    ``deck`` declares -- today, exactly its ``mom_capacitors`` entries
    (issue #1466) -- the table :func:`make_capacitor_class_recovery_reader`'s
    ``custom_device_classes`` parameter wants (issue #1942).

    Keyed off the *same* deck object the layout-extraction side resolves
    (``klayout_tools.extract._build_mom_capacitor_extractor``, driven by
    ``ExtractionDeck.mom_capacitors``), so a round-tripped ``X`` card names
    exactly the class this table recognises -- upper-cased because a SPICE
    ``X`` card's own subcircuit-name token case is not guaranteed to survive
    a hand-edit/tool round trip, matched case-insensitively the same way
    ``kdb.NetlistSpiceReader`` case-folds everything else it reads. ``None``
    (no deck resolved for this side of the compare -- ``layout.deck``/
    ``reference.deck`` omitted) returns ``{}``: the pre-#1942 default,
    unchanged (the ``X`` card degrades to KLayout's own abstract-circuit
    fallback, see this module's own docstring).
    """
    if deck is None:
        return {}
    return {
        mom_capacitor.name.upper(): mom_capacitor.name
        for mom_capacitor in deck.mom_capacitors
    }


def _recover_mom_x_card(
    circuit: kdb.Circuit,
    name: str,
    model: str,
    nets: Sequence[kdb.Net],
    params: dict[str, Any],
    custom_lookup: Mapping[str, str],
    registry: dict[str, kdb.DeviceClass],
) -> bool:
    """Recover one ``X`` card naming a deck custom (MoM-capacitor) device
    class as a real device of that class (issue #1942) -- see this module's
    docstring. Reports whether the card was handled; a name match whose
    net count does not fit the class's own terminal shape reports ``False``
    (defensive only, never seen in practice) and the caller falls through
    to the default handler rather than silently misconnecting a terminal.
    All cards naming the same class share one ``DeviceClass`` object
    (:func:`_shared_device_class`, the same #1157 discipline the resistor
    path follows).

    The writer's own card contract is ``X<name> a b cap_cmomi W=<um>U
    L=<um>U MMIN=<n> MMAX=<n>`` (issue #2355 -- unit-suffixed, no
    ``PARAMS:`` keyword -- extended by issue #2435 with the measured
    finger-stack metal range). The reader's parameter parsing delivers
    ``W``/``L`` SI-scaled (``10U`` -> ``1e-5``), so -- exactly like the
    resistor path's own ``L``/``W`` handling
    (:func:`~klayout_tools.netlist_resistor_recovery._recover_bulk_resistor_x_card`)
    -- they are converted to the micrometre domain ``devices[].params``'s
    ``w_um``/``l_um`` and this ``mom_capacitor_device_class`` both use. Any
    other declared parameter rides through unconverted -- which is exactly
    right for ``MMIN``/``MMAX``: they are dimensionless 1-based metal indices
    carrying no unit suffix, so the reader hands them over as the plain
    integers the card spelled. A pre-#2435 card that carries neither simply
    leaves both at the class's own ``0.0`` default; they are declared
    non-primary (see :func:`klayout_tools.extract.mom_capacitor_device_class`),
    so that absence can never turn into an ``klt lvs`` device-parameter
    mismatch against a freshly extracted side that measured them.
    """

    class_name = custom_lookup.get(model.upper())
    if class_name is None:
        return False
    netlist = circuit.netlist()
    device_class = _shared_device_class(
        netlist,
        class_name,
        lambda: mom_capacitor_device_class(class_name),
        registry,
    )
    terminals = device_class.terminal_definitions()
    if len(nets) != len(terminals):
        return False
    device = circuit.create_device(device_class, name)
    for net, terminal in zip(nets, terminals, strict=True):
        device.connect_terminal(terminal.name, net)
    for param_def in device_class.parameter_definitions():
        if param_def.name in ("W", "L") and param_def.name in params:
            device.set_parameter(param_def.id(), params[param_def.name] * 1e6)
        elif param_def.name == "FEED":
            # Issue #2445: the card spells `FEED=<none|same|double>`, a string
            # token; the class carries the integer enum (`MOM_FEED_*`). An
            # absent or unrecognised value leaves the class default `0`
            # ("unstated") -- never a guessed variant.
            device.set_parameter(
                param_def.id(), float(_mom_feed_code(params.get("FEED")))
            )
        elif param_def.name in params:
            device.set_parameter(param_def.id(), params[param_def.name])
    return True


def _mom_feed_code(value: object) -> int:
    """The ``MOM_FEED_*`` code for a card's ``FEED=`` value (issue #2445), or
    ``0`` ("unstated") for an absent/unrecognised one."""

    token = str(value).strip().lower() if value is not None else ""
    for code, name in MOM_FEED_TOKENS.items():
        if name == token:
            return code
    return 0


def _recover_bare_capacitor_c_card(
    delegate: kdb.NetlistSpiceReaderDelegate,
    recovered: Mapping[tuple[str, str], str],
    registry: dict[str, kdb.DeviceClass],
    circuit: kdb.Circuit,
    name: str,
    value: float,
    nets: Sequence[kdb.Net],
) -> bool:
    """Reattach ``recovered``'s class name for ``(circuit.name, name)`` to an
    otherwise-bare ``C`` card's device, scaled through ``delegate`` as the
    default handler's own devices are. Reports whether the card was handled:
    ``False`` with no recovered entry or (defensive only) a terminal count
    that does not fit the card's nets, so the caller falls through.
    """
    import klayout.db as kdb

    class_name = recovered.get((circuit.name, name))
    if not class_name:
        return False

    def _make_capacitor_class() -> kdb.DeviceClass:
        device_class = kdb.DeviceClassCapacitor()
        device_class.name = class_name
        return device_class

    netlist = circuit.netlist()
    device_class = _shared_device_class(
        netlist, class_name, _make_capacitor_class, registry
    )
    if not isinstance(device_class, kdb.DeviceClassCapacitor):
        # A same-named but different-typed class is already registered in
        # this read (never seen in practice: recovered names come from the
        # extract-written comments). Keep the historical behaviour -- a fresh
        # capacitor class -- not a capacitor on a foreign class's terminals.
        device_class = _make_capacitor_class()
        netlist.add(device_class)
    terminals = device_class.terminal_definitions()
    if len(nets) != len(terminals):
        return False
    device = circuit.create_device(device_class, name)
    for net, terminal in zip(nets, terminals, strict=True):
        device.connect_terminal(terminal.name, net)
    device.set_parameter("C", value)
    delegate.apply_parameter_scaling(device)
    return True


def _recover_x_card(
    circuit: kdb.Circuit,
    name: str,
    model: str,
    nets: Sequence[kdb.Net],
    params: dict[str, Any],
    lookups: tuple[Mapping[str, str], ...],
    registry: dict[str, kdb.DeviceClass],
) -> bool:
    """Offer one ``X`` card to the per-family recovery helpers -- MoM
    capacitor, drawn resistor, spiral inductor, each with its lookup from
    ``lookups`` -- and report whether one claimed it."""
    custom_lookup, resistor_lookup, inductor_lookup = lookups
    return (
        _recover_mom_x_card(circuit, name, model, nets, params, custom_lookup, registry)
        or recover_resistor_x_card(
            circuit, name, model, nets, params, resistor_lookup, registry
        )
        or recover_inductor_x_card(
            circuit, name, model, nets, inductor_lookup, registry
        )
    )


def make_capacitor_class_recovery_reader(
    recovered: Mapping[tuple[str, str], str],
    *,
    custom_device_classes: Mapping[str, str] | None = None,
    resistor_classes: Mapping[str, str] | None = None,
    inductor_classes: Mapping[str, str] | None = None,
    defined_subckt_names: Collection[str] | None = None,
) -> kdb.NetlistSpiceReader:
    """Build a ``kdb.NetlistSpiceReader`` whose delegate reattaches a
    recovered capacitor device-class name (see
    :func:`parse_capacitor_class_comments`) to a bare ``C`` card's device
    instead of KLayout's own generic/anonymous ``CAP`` class -- for exactly
    the ``(circuit_name, device_name)`` pairs ``recovered`` names. Every
    other device/card (including one with no ``recovered`` entry -- a
    missing or malformed comment) defers to KLayout's default, unchanged.

    The recovered device class is looked up in the reader's own
    one-class-object-per-name registry (:func:`_shared_device_class`), so
    every device sharing a recovered class name shares one class object --
    load-bearing for ``Netlist.combine_devices``, which groups devices by
    class *object identity* (PR #2336; see :func:`_shared_device_class`).

    ``custom_device_classes`` (issue #1942, see
    :func:`custom_device_classes_for_deck` and the module docstring)
    additionally recognises an ``X`` card naming one of its values as a
    *device* of that class instead of the default handling's mangled-name
    abstract circuit; ``None``/``{}`` leaves every ``X`` card to that default.

    ``resistor_classes`` (issue #1157, see
    :func:`~klayout_tools.netlist_resistor_recovery.resistor_classes_for_deck`)
    recognises the same way an ``X`` card naming a *drawn-resistor* class as
    a real 3-terminal ``DeviceClassResistor`` device; ``None``/``{}`` leaves
    every such card to the default handling, unchanged.

    ``inductor_classes`` (issue #6726, see
    :func:`~klayout_tools.netlist_inductor_recovery.inductor_classes_for_deck`)
    recognises an ``X`` card naming a deck spiral-inductor class as a real
    3-terminal device (``A``/``B``/``SUB``); ``None``/``{}`` leaves it to the
    default handling, unchanged.

    ``defined_subckt_names`` (issue #5665) is the set of (upper-cased)
    ``.subckt`` names the text itself defines -- a defined name is a real
    circuit, never a device model, so neither lookup may claim it (see the
    module docstring); ``None``/empty claims every name as before, unchanged.
    """
    import klayout.db as kdb

    custom_lookup: dict[str, str] = dict(custom_device_classes or {})
    resistor_lookup: dict[str, str] = dict(resistor_classes or {})
    inductor_lookup: dict[str, str] = dict(inductor_classes or {})
    defined_subckts = {name.upper() for name in defined_subckt_names or ()}
    # Per-family lookups in X-card dispatch order: `wants_subcircuit` claims
    # a card any of them names; `_recover_x_card` offers it to each in turn.
    lookups = (custom_lookup, resistor_lookup, inductor_lookup)
    # The per-reader registry `_shared_device_class` documents (PR #2336).
    class_registry: dict[str, kdb.DeviceClass] = {}

    class _CapacitorClassRecoveringDelegate(kdb.NetlistSpiceReaderDelegate):
        def wants_subcircuit(self, name: str) -> bool:
            if defined_subckts and name.upper() in defined_subckts:
                return super().wants_subcircuit(name)
            if any(name.upper() in table for table in lookups):
                return True
            return super().wants_subcircuit(name)

        def element(
            self,
            circuit: kdb.Circuit,
            element_type: str,
            name: str,
            model: str,
            value: float,
            nets: Sequence[kdb.Net],
            params: dict[str, Any],
        ) -> bool:
            if element_type == "C" and not model:
                if _recover_bare_capacitor_c_card(
                    self, recovered, class_registry, circuit, name, value, nets
                ):
                    return True
            elif element_type == "X":
                if _recover_x_card(
                    circuit, name, model, nets, params, lookups, class_registry
                ):
                    return True
            return super().element(
                circuit, element_type, name, model, value, nets, params
            )

    return kdb.NetlistSpiceReader(_CapacitorClassRecoveringDelegate())
