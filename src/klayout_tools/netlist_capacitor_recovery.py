"""Recover device classes a SPICE round trip loses, so ``klt lvs`` can still
compare them by name.

* **Bare ``C`` cards (issue #1876).** ``klt extract`` writes an unbound
  capacitor's card value-only (issue #1558), so the card itself carries no
  class. :func:`parse_capacitor_class_comments` finds the ``* device instance
  <name> ... <class>`` comment KLayout's own writer emits ahead of every
  device card, and :func:`make_capacitor_class_recovery_reader` reattaches
  that class on read-back. Without a well-formed comment (a hand-edited file)
  the device falls back to KLayout's generic ``CAP`` class, as before.
* **Deck-backed ``X`` cards.** A class with no SPICE element letter is
  written as a subcircuit call, which a plain reader compares as an abstract
  circuit by name rather than as a device. Given a resolved deck, the same
  reader recognises three families -- a MoM capacitor (issue #1942,
  :func:`custom_device_classes_for_deck`), a drawn resistor (issue #1157,
  :func:`~klayout_tools.netlist_resistor_recovery.resistor_classes_for_deck`)
  and a spiral inductor (issue #6726,
  :func:`~klayout_tools.netlist_inductor_recovery.inductor_classes_for_deck`)
  -- and builds a real device that joins the ordinary device-level compare. A
  ``.subckt`` the netlist itself defines takes precedence (issue #5665): a
  defined name is a real circuit, never a device model.

Nothing here changes what is written, only how ``klt lvs`` re-reads a
netlist. Card examples and history live in ``docs/cli/lvs.md``: "Custom
device classes round-tripped through an ``X`` card" and the ``layout``
shapes' "Capacitor device-class recovery" note.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .extract_base import MOM_FEED_TOKENS
from .extract_passive_regions import mom_capacitor_device_class
from .lvs_resistor_bends import attach_reference_bend_parameters
from .netlist_class_registry import shared_device_class as _shared_device_class
from .netlist_inductor_recovery import recover_inductor_x_card
from .netlist_plain_r_cards import bare_um_r_cards, r_card_model
from .netlist_resistor_recovery import (
    bulk_resistor_device_class as bulk_resistor_device_class,
)
from .netlist_resistor_recovery import recover_resistor_x_card
from .netlist_resistor_recovery import (
    resistor_classes_for_deck as resistor_classes_for_deck,
)

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, InductorDevice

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


def _attach_bend_parameters(
    circuit: kdb.Circuit, name: str, params: Mapping[str, Any]
) -> None:
    """Issue #9428: carry a resistor card's ``b=``/``ps=`` onto the device
    the reader just created for it (see :mod:`klayout_tools.lvs_resistor_bends`).
    The name lookup is a linear scan, so it runs only for a card that states
    one of the two."""
    if "B" not in params and "PS" not in params:
        return
    device = circuit.device_by_name(name)
    if device is not None:
        attach_reference_bend_parameters(circuit.netlist(), device, params)


def _recover_x_card(
    circuit: kdb.Circuit,
    name: str,
    model: str,
    nets: Sequence[kdb.Net],
    params: dict[str, Any],
    lookups: tuple[Mapping[str, Any], ...],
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


def x_card_recovery_raises(
    model: str,
    net_count: int,
    params: Mapping[str, Any],
    *,
    custom_device_classes: Mapping[str, str] | None = None,
    resistor_classes: Mapping[str, str] | None = None,
    inductor_classes: Mapping[str, InductorDevice] | None = None,
) -> bool:
    """Whether the delegate :func:`make_capacitor_class_recovery_reader`
    builds raises on this ``X`` card (issue #9923): a stated parameter reaches
    it as written, so an expression or ``.param`` reference (``r={value}``)
    arrives as a name or ``None``, and the first one it must turn into a
    number fails. Which ones those are differs per class, so run its recovery
    on a scratch circuit rather than restate the rules. The lookups are the
    factory's keywords; a card none claims is declined (``False``)."""
    import klayout.db as kdb

    netlist = kdb.Netlist()  # owns the circuit: keep it alive until done
    circuit = kdb.Circuit()
    circuit.name = "SCRATCH"
    netlist.add(circuit)
    nets = [circuit.create_net() for _ in range(net_count)]
    lookups = (
        dict(custom_device_classes or {}),
        dict(resistor_classes or {}),
        dict(inductor_classes or {}),
    )
    try:
        if _recover_x_card(circuit, "X", model, nets, dict(params), lookups, {}):
            _attach_bend_parameters(circuit, "X", params)
    except (TypeError, ValueError, RuntimeError):
        return True
    return False


def make_capacitor_class_recovery_reader(
    recovered: Mapping[tuple[str, str], str],
    *,
    custom_device_classes: Mapping[str, str] | None = None,
    resistor_classes: Mapping[str, str] | None = None,
    resistor_model_classes: Mapping[str, str] | None = None,
    inductor_classes: Mapping[str, InductorDevice] | None = None,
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
    every such card to the default handling, unchanged. A *valued* ``R`` card
    naming a key of ``resistor_model_classes`` is read under that key's class
    (issues #10380, #10429; :mod:`~klayout_tools.netlist_plain_r_cards`).

    ``inductor_classes`` (issue #6726, see
    :func:`~klayout_tools.netlist_inductor_recovery.inductor_classes_for_deck`)
    recognises an ``X`` card naming a deck spiral-inductor class as a real
    device of that class -- ``A``/``B``/``SUB``, plus ``C`` (the centre tap)
    for a centre-tapped class such as ``inductor3`` -- with as many nets as
    the class has terminals; ``None``/``{}`` leaves it to the default
    handling, unchanged.

    ``defined_subckt_names`` (issue #5665) is the set of (upper-cased)
    ``.subckt`` names the text itself defines -- a defined name is a real
    circuit, never a device model, so neither lookup may claim it (see the
    module docstring); ``None``/empty claims every name as before, unchanged.
    """
    import klayout.db as kdb

    custom_lookup: dict[str, str] = dict(custom_device_classes or {})
    resistor_lookup: dict[str, str] = dict(resistor_classes or {})
    inductor_lookup: dict[str, InductorDevice] = dict(inductor_classes or {})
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
            model = r_card_model(element_type, model, resistor_model_classes)
            if element_type == "C" and not model:
                if _recover_bare_capacitor_c_card(
                    self, recovered, class_registry, circuit, name, value, nets
                ):
                    return True
            elif element_type == "X":
                if _recover_x_card(
                    circuit, name, model, nets, params, lookups, class_registry
                ):
                    _attach_bend_parameters(circuit, name, params)
                    return True
            handled = super().element(
                circuit, element_type, name, model, value, nets, params
            )
            if element_type == "R":
                _attach_bend_parameters(circuit, name, params)
            return handled

    cls = bare_um_r_cards(_CapacitorClassRecoveringDelegate, resistor_model_classes)
    return kdb.NetlistSpiceReader(cls())
