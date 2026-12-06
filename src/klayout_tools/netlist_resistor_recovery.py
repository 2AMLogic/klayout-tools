"""Reference-side recovery of a deck's bulk-bearing drawn-resistor classes
(issue #1157).

A *three-terminal* (bulk-bearing) drawn-resistor class -- sky130's
``res_high_po``/``res_xhigh_po``, gf180mcu's ``ppolyf_u`` family, sg13g2's
``rsil``/``rppd``/``rhigh`` -- is written by ``klt extract`` as an ``X``
subcircuit call (``X$1 A B W <class> r=<ohms> L=<um>U W=<um>U``, see
:func:`klayout_tools.pdk_models.create_model_binding_delegate`'s docstring),
because ngspice's native ``R`` element accepts exactly two nodes. Read back
through a plain ``kdb.NetlistSpiceReader()`` that card degrades to the #1942
mangled abstract-circuit fallback -- compared by name, never as a device, and
invisible to the census. :func:`resistor_classes_for_deck` reads the owning
deck's ``resistors`` table and :func:`recover_resistor_x_card` turns a card
naming one of those classes, with the class's three nets and a declared
``r=`` parameter, back into a real device of
:func:`bulk_resistor_device_class` -- the class type KLayout's own reader
synthesises for the pre-#1157 3-net ``R`` card -- so both sides of a compare
agree on the shape and the device participates in ``klt lvs``'s ordinary
device-level compare like an ``R`` card already did.

Split out of ``netlist_capacitor_recovery.py`` (file-size ratchet, issue
#8504) beside :mod:`.netlist_inductor_recovery`; that module re-exports
:func:`resistor_classes_for_deck` and :func:`bulk_resistor_device_class`
under their original names, so no caller changes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .netlist_class_registry import shared_device_class

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


def resistor_classes_for_deck(deck: ExtractionDeck | None) -> dict[str, str]:
    """``{<UPPER-CASED class name>: <canonical class name>}`` for every drawn
    resistor class ``deck`` declares -- the table
    :func:`~klayout_tools.netlist_capacitor_recovery
    .make_capacitor_class_recovery_reader`'s ``resistor_classes`` parameter
    wants (issue #1157), built exactly like
    :func:`~klayout_tools.netlist_capacitor_recovery
    .custom_device_classes_for_deck` builds the MoM-capacitor table (issue
    #1942), from ``ExtractionDeck.resistors`` instead.

    Only the *bulk-bearing* (3-terminal) classes ever receive an ``X`` card
    from ``klt extract`` -- a 2-terminal class keeps its native ``R`` card,
    which ``kdb.NetlistSpiceReader`` reads without any help -- but every
    declared class is listed anyway: recognition is keyed on the card's own
    subcircuit-name token *plus* its 3-net shape (a name match alone never
    hijacks a card), so an unused 2-terminal entry is unreachable dead-table
    at worst. Every declared flavour name (``ResistorDevice.flavours``, e.g.
    gf180mcu's ``ppolyf_u_1k``/``_2k``/``_3k`` sheet-rho variants) is listed
    alongside its base entry's name, so the table is **independent of
    ``deck_options``**: a netlist extracted with ``--deck-option
    poly_res=2k`` round-trips through a ``klt lvs`` request that names no
    ``deck_options`` of its own -- exactly as it did before #1157, when the
    pre-extracted card was a plain ``R`` card needing no deck table at all.
    ``None`` (no deck resolved for this side of the compare) returns ``{}``:
    recognition cannot run, and the ``X`` card degrades to the
    abstract-circuit fallback, the same graceful degradation every other
    unrecognised card takes.
    """
    if deck is None:
        return {}
    table: dict[str, str] = {}
    for resistor in deck.resistors:
        table[resistor.name.upper()] = resistor.name
        for flavour in resistor.flavours:
            table.setdefault(flavour.name.upper(), flavour.name)
    return table


def bulk_resistor_device_class(name: str) -> kdb.DeviceClass:
    """Build the ``kdb.DeviceClass`` one bulk-bearing drawn-resistor class
    named ``name`` round-trips through (issue #1157): KLayout's native
    ``DeviceClassResistorWithBulk`` -- terminals ``A``/``B``/``W``,
    parameters ``R``/``L``/``W``/``A``/``P`` -- the exact class type
    ``kdb.NetlistSpiceReader`` itself synthesises when it reads the
    pre-#1157 3-net ``R`` card (verified against the installed
    ``klayout.db`` module), so a recovered device is parameter-for-
    parameter and terminal-for-terminal what ``klt lvs``'s compare saw
    before the card shape changed -- including ``Netlist.combine_devices``'s
    series-fold behaviour, which a plain ``DeviceClassResistor`` with a
    hand-added third terminal does *not* support (the ``WithBulk`` class is
    what teaches the fold to leave the shared bulk connection alone).
    Shared by every recovery of the same class name in one netlist via
    :func:`shared_device_class`, the same one-class-object-per-name
    discipline KLayout's own default reading follows.
    """
    import klayout.db as kdb

    device_class = kdb.DeviceClassResistorWithBulk()
    device_class.name = name
    return device_class


def _recover_bulk_resistor_x_card(
    circuit: kdb.Circuit,
    name: str,
    nets: Sequence[kdb.Net],
    params: Mapping[str, Any],
    resistor_name: str,
    registry: dict[str, kdb.DeviceClass],
) -> bool:
    """Recover one ``X`` card naming a deck drawn-resistor class as a real
    3-terminal resistor device (issue #1157) -- see this module's docstring
    and :func:`~klayout_tools.netlist_capacitor_recovery
    .make_capacitor_class_recovery_reader`'s ``resistor_classes`` parameter.
    Reports whether the card was handled.

    The writer's own card contract is ``X$name a b w <class> r=<ohms>
    L=<um>U W=<um>U``. The reader's parameter parsing delivers ``L``/``W``
    SI-scaled (``10U`` -> ``1e-5``), so they are converted to the
    micrometre domain ``DeviceClassResistor`` reports. ``L``/``W`` are
    optional on the card (a hand-written call may carry ``r=`` alone);
    ``r=`` itself is required, and a card without it -- or without the
    writer's 3-net shape -- reports ``False`` and falls through to the
    default handler rather than being silently recovered as a zero-ohm
    device or one with a misconnected terminal. All cards naming the same
    class share one ``DeviceClass`` object (:func:`shared_device_class`)
    -- the one-class-object-per-name discipline the class-identity grouping
    inside ``Netlist.combine_devices()`` requires.
    """
    if len(nets) != 3 or "R" not in params:
        return False
    netlist = circuit.netlist()
    device_class = shared_device_class(
        netlist,
        resistor_name,
        lambda: bulk_resistor_device_class(resistor_name),
        registry,
    )
    terminals = device_class.terminal_definitions()
    if len(nets) != len(terminals):
        return False
    device = circuit.create_device(device_class, name)
    for net, terminal in zip(nets, terminals, strict=True):
        device.connect_terminal(terminal.name, net)
    # Ids are read back off `parameter_definitions()` because the Python
    # `DeviceClass` binding has no by-name lookup -- the same guarded
    # pattern `extract_device_corrections._parameter_id` performs.
    for param_def in device_class.parameter_definitions():
        if param_def.name == "R":
            device.set_parameter(param_def.id(), params["R"])
        elif param_def.name == "L" and "L" in params:
            device.set_parameter(param_def.id(), params["L"] * 1e6)
        elif param_def.name == "W" and "W" in params:
            device.set_parameter(param_def.id(), params["W"] * 1e6)
    return True


def recover_resistor_x_card(
    circuit: kdb.Circuit,
    name: str,
    model: str,
    nets: Sequence[kdb.Net],
    params: Mapping[str, Any],
    resistor_lookup: Mapping[str, str],
    registry: dict[str, kdb.DeviceClass],
) -> bool:
    """Recover one ``X`` card naming a deck drawn-resistor class as a real
    3-terminal resistor device (issue #1157). Reports whether the card was
    handled: ``False`` when the card's subcircuit-name token is not in
    ``resistor_lookup``, and for a matching name without the writer's
    3-net shape or declared ``r=`` parameter (the caller falls through to
    the default handler rather than recovering a zero-ohm or misconnected
    device). ``registry`` is threaded straight through to
    :func:`_recover_bulk_resistor_x_card` -- see its docstring for why a
    per-read cache (rather than ``Netlist.device_class_by_name`` alone) is
    required for every recovered device of one class to share the same
    object."""
    resistor_name = resistor_lookup.get(model.upper())
    if resistor_name is None:
        return False
    return _recover_bulk_resistor_x_card(
        circuit, name, nets, params, resistor_name, registry
    )
