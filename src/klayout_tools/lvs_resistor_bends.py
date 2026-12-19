"""Folded-resistor bend parameters on the ``klt lvs`` reference side (issue #9428).

``klt extract`` attaches a folded resistor body's vendor-runset measurements
to the device as secondary ``kdb.Device`` parameters (``BENDS``, ``BEND_SPACE``,
``RUN_L``; see :mod:`klayout_tools.extract_resistor_bends`). Secondary means
``NetlistComparer`` ignores them, so a schematic card that states nothing
about bends is compared on ``R``/``L``/``W`` alone -- no new error.

A reference card that *does* state them, in the vendor runset's own spelling
(``R1 A B SUB <r> rhigh L=.. W=.. b=31 ps=0.54U``, or the ``X`` form
``X$1 a b w rhigh r=.. L=.. W=.. b=31 ps=0.54U``), is read by
:func:`attach_reference_bend_parameters` -- the reference reader calls it for
every card it just turned into a resistor device -- which declares the two
parameters on the reference device's class and sets the stated ones (``ps``
is SI-scaled by the reader like ``L``/``W`` and converted to micrometres).
:func:`enable_bend_parameter_comparison` then makes ``BENDS``/``BEND_SPACE``
primary on both sides of every class whose layout twin carries them, which
is what puts them in the compare. An ``options.compare_parameters`` scope
naming the class still wins: it is applied afterwards and narrows the class
to exactly the parameters it lists.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .extract_resistor_bends import (
    BEND_SPACE_PARAM,
    BENDS_PARAM,
    RUN_LENGTH_PARAM,
)
from .lvs_base import find_device_class

_BEND_PARAMS = frozenset({BENDS_PARAM, BEND_SPACE_PARAM, RUN_LENGTH_PARAM})

#: Card parameter (upper-cased by ``NetlistSpiceReader``) -> device parameter.
_REFERENCE_BEND_PARAMS = {"B": BENDS_PARAM, "PS": BEND_SPACE_PARAM}


def _stated_bend_values(params: Mapping[str, Any]) -> dict[str, float]:
    """``{device parameter: value}`` for the bend parameters a card states.

    A value the card does not state as a number is ignored exactly as the
    plain reader ignored the whole parameter before this module existed.
    ``ps`` arrives SI-scaled (metres), like ``L``/``W``, and is converted to
    the micrometre domain the extractor reports; ``b`` is a count.
    """
    values: dict[str, float] = {}
    for card_name, parameter in _REFERENCE_BEND_PARAMS.items():
        if card_name not in params:
            continue
        try:
            value = float(params[card_name])
        except (TypeError, ValueError):
            continue
        values[parameter] = value * 1e6 if parameter == BEND_SPACE_PARAM else value
    return values


def attach_reference_bend_parameters(
    netlist: Any, device: Any, params: Mapping[str, Any]
) -> bool:
    """Carry a reference resistor card's ``b=``/``ps=`` onto ``device``.

    Called by the reference reader right after it created ``device`` for the
    card. A card stating neither parameter, or one whose device is not a
    resistor, is left untouched (returns ``False``); ``Device.device_class()``
    is a const reference, so the two parameters are declared through the
    netlist's own mutable class object, shared by every device of the class.
    """
    import klayout.db as kdb

    values = _stated_bend_values(params)
    if not values or not isinstance(device.device_class(), kdb.DeviceClassResistor):
        return False
    device_class = _registered_class(netlist, device.device_class().name)
    if device_class is None:
        return False
    for parameter in values:
        if not device_class.has_parameter(parameter):
            device_class.add_parameter(
                kdb.DeviceParameterDefinition(parameter, parameter, 0.0, False)
            )
    for parameter, value in values.items():
        device.set_parameter(parameter, value)
    return True


def enable_bend_parameter_comparison(
    layout_netlist: Any, reference_netlist: Any
) -> list[str]:
    """Make ``BENDS``/``BEND_SPACE`` primary on both sides of every reference
    resistor class that states them and whose layout twin carries them.

    Returns the promoted reference class names. Only a parameter *both*
    classes declare is enabled -- a primary parameter on one side alone
    would fail every device of the pair. A layout class without the
    parameters (no folded body of that class in this extraction, or a
    pre-extracted ``layout.netlist`` -- ``NetlistSpiceWriter`` does not write
    secondary parameters) is skipped, so its cards stay compared on
    ``R``/``L``/``W`` alone rather than failing every device of the class on
    a measurement the layout side never stated.
    """
    promoted: list[str] = []
    for name in reference_bend_classes(reference_netlist):
        # Case-insensitive: the reader upper-cases a card's model name.
        layout_class = find_device_class(layout_netlist, name)
        reference_class = find_device_class(reference_netlist, name)
        if layout_class is None or not layout_class.has_parameter(BENDS_PARAM):
            continue
        stated = [
            parameter
            for parameter in (BENDS_PARAM, BEND_SPACE_PARAM)
            if reference_class.has_parameter(parameter)
            and layout_class.has_parameter(parameter)
        ]
        for device_class in (reference_class, layout_class):
            for parameter in stated:
                device_class.enable_parameter(parameter, True)
        promoted.append(name)
    return sorted(promoted)


def reference_bend_classes(netlist: Any) -> list[str]:
    """Names of ``netlist``'s resistor classes that carry ``BENDS``."""
    import klayout.db as kdb

    return [
        device_class.name
        for device_class in netlist.each_device_class()
        if isinstance(device_class, kdb.DeviceClassResistor)
        and device_class.has_parameter(BENDS_PARAM)
    ]


def shared_parameter_definitions(class_a: Any, class_b: Any) -> list[Any] | None:
    """``class_a``'s parameter definitions that ``class_b`` declares too, or
    ``None`` when the two classes' definitions differ beyond the bend
    parameters.

    The extractor declares the bend parameters only on a class that has a
    folded body, and the reference reader only on a class whose card states
    them, so the two sides of a compare can legitimately differ by exactly
    those (issue #9428). Every other difference in definition ids or names
    means the devices are not the same kind. A caller walking one side's
    parameters against the other device indexes them by id, which is only
    valid for the definitions both classes declare.
    """

    def shape(device_class: Any) -> list[tuple[int, str]]:
        return [
            (param.id(), param.name.lower())
            for param in device_class.parameter_definitions()
            if param.name not in _BEND_PARAMS
        ]

    if shape(class_a) != shape(class_b):
        return None
    if not hasattr(class_b, "has_parameter"):
        # A stand-in class (the classification unit tests' fakes).
        return list(class_a.parameter_definitions())
    return [
        param
        for param in class_a.parameter_definitions()
        if class_b.has_parameter(param.name)
    ]


def _registered_class(netlist: Any, name: str) -> Any:
    """``netlist``'s mutable class object called ``name``, or ``None``.

    Found by scanning ``each_device_class()``: inside a reader callback
    ``Netlist.device_class_by_name`` does not see a class registered earlier
    in the same read, and it upper-cases its argument (see
    :func:`~klayout_tools.netlist_class_registry.shared_device_class`).
    """
    for device_class in netlist.each_device_class():
        if device_class.name == name:
            return device_class
    return None
