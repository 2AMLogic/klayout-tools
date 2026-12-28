"""Device-class identity for the ``options.combine_devices`` wrapper (issues
#3019, #9451).

KLayout's ``Circuit::combine_devices()`` runs one combination pass per device
class of the netlist and selects each pass's candidates by the class's
``tl::id_of`` -- Python's ``DeviceClass.id()`` -- never by the device's own
class object. A *copied* class (the device extractors' classes, and every
``Netlist.dup()`` clone) carries that id uninitialised, because
``tl::UniqueId``'s copy constructor never sets it, so two copied classes can
share one id and one class's pass then folds the other's devices with its own
combiner. Whether they do depends on the heap, which is why a given layout
and reference can compare clean on one ``klt lvs`` run and mismatch on the
next.

:func:`_disarm_device_class_id_collisions` makes each pass act on its own
class's devices only, whatever ids the copies carry; the name a rebuilt
class's emptied original gets is recognised here so the report never shows
it. Split out of ``lvs_combine.py`` (the same decomposition as
``lvs_combine_attempts.py``/``lvs_combine_cross_class.py``).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .lvs_combine_origin import carry_origin

if TYPE_CHECKING:
    import klayout.db as kdb

#: Suffix :func:`_renew_conflicting_device_classes` gives the emptied
#: original of a device class it rebuilt on a freshly constructed one (issue
#: #3019): ``<class>__renewed``, plus further ``_`` while that name is taken.
RENEWED_DEVICE_CLASS_SUFFIX = "__renewed"


def is_renewed_device_class_name(name: str) -> bool:
    """Whether ``name`` is the retired name of a rebuilt device class
    (:data:`RENEWED_DEVICE_CLASS_SUFFIX`)."""
    _, marker, tail = name.partition(RENEWED_DEVICE_CLASS_SUFFIX)
    return bool(marker) and not tail.strip("_")


def _device_bearing_class_names(netlist: kdb.Netlist) -> set[str]:
    """The names of the device classes of ``netlist`` that have at least one
    device in at least one circuit."""
    return {
        device.device_class().name
        for circuit in netlist.each_circuit()
        for device in circuit.each_device()
    }


def _device_class_id(device_class: Any) -> int:
    """``DeviceClass.id()``: the value KLayout's combination passes select a
    device's class by."""
    return device_class.id()


def _disable_combination_on_deviceless_classes(netlist: kdb.Netlist) -> int:
    """Clear both combination predicates on every device class of ``netlist``
    that has no device, and return how many were cleared.

    A class without devices has nothing to combine itself, so its pass can
    only ever act on another class's devices -- which is what it does when the
    two share an id. Issue #9451 measured this on the gf180mcu Schottky
    layout, whose extraction registers the empty ``nfet``/``pfet``/``bjt``
    classes beside ``sc_diode``: in 23 of 200 fresh extractions one of them
    carried the same id as ``sc_diode``, and in 20 of those the empty
    ``nfet`` class's MOS combiner folded the four parallel diodes to
    ``A=12.4, P=164.96`` -- ``A`` read as a gate length and kept, ``P`` as a
    gate width and summed -- where the diode combiner gives ``A=49.6``. No
    extraction whose ids were distinct came out wrong, and with this applied
    none of 200 did, 22 of them colliding.

    The predicates are write-only in KLayout's Python bindings and are read by
    nothing but ``Circuit::combine_devices()`` -- the same trade
    ``lvs_combine._restrict_device_combination`` documents. Applied per
    attempt, so a retry's ``Netlist.dup()`` copy gets it too."""
    bearing = _device_bearing_class_names(netlist)
    disabled = 0
    for device_class in netlist.each_device_class():
        if device_class.name in bearing:
            continue
        device_class.supports_parallel_combination = False  # type: ignore[assignment, misc]
        device_class.supports_serial_combination = False  # type: ignore[assignment, misc]
        disabled += 1
    return disabled


def _move_devices_to_class(
    netlist: kdb.Netlist, from_class_name: str, to_class: Any
) -> None:
    """Re-create every device of the class named ``from_class_name`` on
    ``to_class`` -- same circuit, name, parameters and terminal nets -- and
    drop the original (see :func:`_renew_conflicting_device_classes`)."""
    from .lvs_combine import _net_for_terminal_or_none

    for circuit in netlist.each_circuit():
        for device in list(circuit.each_device()):
            old_class = device.device_class()
            if old_class.name != from_class_name:
                continue
            replacement = circuit.create_device(to_class, device.name)
            carry_origin(device, replacement)
            for terminal in old_class.terminal_definitions():
                net = _net_for_terminal_or_none(device, terminal.name)
                if net is not None:
                    replacement.connect_terminal(terminal.name, net)
            for parameter in old_class.parameter_definitions():
                replacement.set_parameter(
                    parameter.name, device.parameter(parameter.name)
                )
            circuit.remove_device(device)


def _renew_conflicting_device_classes(netlist: kdb.Netlist) -> int:
    """Rebuild, in place, every device class of ``netlist`` that has devices
    and whose :func:`_device_class_id` another device-carrying class also
    carries, all but the first of each such group, on freshly constructed
    classes. Returns how many were rebuilt.

    A class built by its Python constructor gets a properly initialised,
    unique id that no copied class can equal (the id counter only increases),
    so two device-carrying classes that share an id cannot act on each
    other's devices once all but one of them are rebuilt. They are each
    other's capture candidates wherever their devices sit, so the ids
    themselves are the condition; issue #9451 replaced an earlier
    approximation of it that keyed on the classes having devices on the same
    nets (issue #3019), which missed every pairing whose terminal lists
    differ.

    The replacement is the original's own state, taken with
    ``DeviceClass.assign()`` onto the fresh instance: the terminals and
    parameters klt declared on the class afterwards (``BENDS`` on a folded
    resistor, ``NFIN``/``FINGERS`` on a finfet, a bulk terminal on a reference
    class), a custom combiner, the two ``supports_*_combination`` predicates
    (write-only in KLayout's bindings, so no copy by hand could carry them)
    and ``strict`` -- all of which a bare built-in instance lacks, and the lack
    of which makes the devices refuse to move (a ``RuntimeError`` out of
    ``klt lvs``) or fold with the wrong combiner. ``assign()`` leaves the fresh
    instance's own id alone, which is the point of rebuilding.

    A class without devices is left alone -- its pass is switched off by
    :func:`_disable_combination_on_deviceless_classes` instead, which needs no
    rebuild. That includes the emptied originals this function leaves behind,
    which :func:`_disarm_device_class_id_collisions` switches off in a second
    call once they are deviceless. Only KLayout's built-in class types can be
    rebuilt; any other class is left alone and
    ``lvs_combine_cross_class._cross_class_folds`` still guards the result.
    Each rebuilt class takes over its devices under the original name; the
    emptied original is renamed out of the way rather than removed
    (``Netlist.remove`` refuses classes of a copied netlist).
    """
    import klayout.db as kdb_module

    renewable = (
        kdb_module.DeviceClassBJT3Transistor,
        kdb_module.DeviceClassBJT4Transistor,
        kdb_module.DeviceClassCapacitor,
        kdb_module.DeviceClassCapacitorWithBulk,
        kdb_module.DeviceClassDiode,
        kdb_module.DeviceClassInductor,
        kdb_module.DeviceClassMOS3Transistor,
        kdb_module.DeviceClassMOS4Transistor,
        kdb_module.DeviceClassResistor,
        kdb_module.DeviceClassResistorWithBulk,
    )
    bearing = _device_bearing_class_names(netlist)
    by_id: dict[int, list[Any]] = {}
    for device_class in netlist.each_device_class():
        if device_class.name in bearing:
            by_id.setdefault(_device_class_id(device_class), []).append(device_class)
    conflicting = [
        device_class
        for group in by_id.values()
        if len(group) > 1
        for device_class in group[1:]
    ]
    taken = {device_class.name for device_class in netlist.each_device_class()}
    renewed = 0
    for old_class in conflicting:
        if type(old_class) not in renewable:
            continue
        name = old_class.name
        retired_name = f"{name}{RENEWED_DEVICE_CLASS_SUFFIX}"
        while retired_name in taken:
            retired_name += "_"
        taken.add(retired_name)
        old_class.name = retired_name
        new_class = type(old_class)()
        new_class.assign(old_class)
        new_class.name = name
        netlist.add(new_class)
        _move_devices_to_class(netlist, retired_name, new_class)
        renewed += 1
    return renewed


def _disarm_device_class_id_collisions(netlist: kdb.Netlist) -> None:
    """Make KLayout's combination passes act on each class's own devices only,
    whatever ids the netlist's copied classes happen to carry: switch off the
    passes of the classes without devices
    (:func:`_disable_combination_on_deviceless_classes`) and rebuild the
    device-carrying classes that share an id
    (:func:`_renew_conflicting_device_classes`). Called before every
    ``combine_devices()`` call ``klt lvs`` makes, on the netlist that call runs
    against, so a retry's ``Netlist.dup()`` copy is covered too.

    The switch-off runs a second time after the rebuild: a rebuilt class's
    emptied original stays in the netlist, still carrying the colliding id, and
    had devices when the first switch-off looked, so only the second one sees
    that its passes can now act on nothing but another class's devices."""
    _disable_combination_on_deviceless_classes(netlist)
    _renew_conflicting_device_classes(netlist)
    _disable_combination_on_deviceless_classes(netlist)


def drop_renewed_device_class_mismatches(logger: Any) -> None:
    """Remove, in place, every entry of ``logger.device_class_mismatches``
    that names the retired original of a rebuilt device class.

    Such a class has no devices and exists only because KLayout refuses to
    remove a class from a copied netlist, so it is a rebuilt class's
    implementation detail rather than a device class the layout extracted.
    Whether a run needed a rebuild depends on the heap (see this module's
    docstring), and ``lvs_mismatch._build_mismatches`` would otherwise turn
    each one into a ``topology`` warning -- a report that changed from run to
    run on identical inputs (issue #9451)."""
    logger.device_class_mismatches[:] = [
        entry
        for entry in logger.device_class_mismatches
        if not _names_a_renewed_device_class(entry)
    ]


def _names_a_renewed_device_class(entry: Sequence[Any]) -> bool:
    """Whether a ``device_class_mismatches`` entry's one-sided class is the
    retired original of a rebuilt device class."""
    present = entry[0] if entry[0] is not None else entry[1]
    return is_renewed_device_class_name(getattr(present, "name", None) or "")
