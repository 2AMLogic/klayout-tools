"""``options.device_class_pairs`` for ``klt lvs`` (issue #9361): declare that
a layout device class and a reference device class are the same device.

``kdb.NetlistComparer`` pairs device classes by name and nothing else, so an
ideal schematic passive -- a plain ``R1 a b 300k`` or ``C1 a vss 100f`` card,
which KLayout's reader files under its generic ``RES``/``CAP`` class -- can
never reach ``match`` against a deck-typed layout passive whose extracted
class is the PDK's own name. This option lets the caller assert the
equivalence: ``{"<layout class>": "<reference class>"}``, applied through
``NetlistComparer.same_device_classes(layout, reference)`` before every
``compare()`` pass.

The assertion is a caller's, not something the compare verifies, so every
pair is disclosed as a ``severity: "warning"`` ``device.class_paired`` entry
and the resolved mapping is echoed and replayed like ``options.
compare_parameters``. Parameter comparison across the pair is unchanged: the
two classes' primary parameters are still compared, so a genuine value
difference is still reported -- scope it with ``options.compare_parameters``
when the schematic's ideal value should not be compared at all. The
report-side recovery of a device pair the comparer never made (a minimal
cell) honours the declared pair too (:func:`equivalent_class_names`), so that
comparison and ``options.parameter_tolerance`` reach it as they do for
same-named classes.

``reference.device_bulk`` honours the declared pair too (issue #12622): the
bulk terminal it adds to a reference class is the one the class's *paired*
layout class declares (:func:`bulk_layout_class`), so an unedited
two-terminal ``R1 a b 800k`` card can match a three-terminal deck resistor.

Split out of :mod:`klayout_tools.lvs`, which is size-ratcheted. Every
dependency is a sibling ``lvs_*.py`` leaf module, so this module imports
nothing from ``lvs.py`` at load time. ``"engine": "klayout"`` only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .lvs_base import CATEGORY_DEVICE_CLASS_PAIRED, LvsError, find_device_class
from .lvs_mismatch import _mismatch, _terminal_names


def parse_device_class_pairs(
    options: Mapping[str, Any], engine: str
) -> dict[str, str] | None:
    """Resolve ``options.device_class_pairs`` into a
    ``{<layout device class>: <reference device class>}`` mapping, or
    ``None`` when the key is absent (issue #9361).

    A wrong-shaped value is a clean request error, matching
    :func:`~klayout_tools.lvs_compare_parameters.parse_compare_parameters`'s
    convention: the value must be a non-empty JSON object whose keys and
    values are non-empty device-class name strings. Naming a class that does
    not actually exist is *not* validated here -- that requires the two
    netlists' own device classes, which are not available at request-parse
    time; see :func:`resolve_device_class_pairs` for that check.

    ``"engine": "klayout"`` only: netgen reads SPICE through its own device
    model and has no class-pairing hook, so the option is refused there
    rather than silently ignored. The ``klayout-runset`` engine never
    reaches this parser and refuses every option it does not understand.
    """
    if "device_class_pairs" not in options:
        return None
    value = options["device_class_pairs"]
    if not isinstance(value, dict) or not value:
        raise LvsError(
            "options.device_class_pairs must be a non-empty JSON object "
            "mapping a layout device-class name to the reference "
            "device-class name it is the same device as, "
            'e.g. {"cap_mim_m3_1": "CAP"}'
        )
    for layout_name, reference_name in value.items():
        if not isinstance(layout_name, str) or not layout_name.strip():
            raise LvsError(
                "options.device_class_pairs keys must be non-empty layout "
                "device-class name strings"
            )
        if not isinstance(reference_name, str) or not reference_name.strip():
            raise LvsError(
                f"options.device_class_pairs['{layout_name}'] must be a "
                "non-empty reference device-class name string"
            )
    if engine != "klayout":
        raise LvsError(
            "options.device_class_pairs is only supported for engine "
            "'klayout' -- the netgen engine compares SPICE files through its "
            "own device model and has no equivalent class-pairing hook (see "
            'docs/cli/lvs.md, "Engine")'
        )
    return {key.strip(): item.strip() for key, item in value.items()}


def resolve_device_class_pairs(
    spec: Mapping[str, str] | None, layout_netlist: Any, reference_netlist: Any
) -> list[tuple[Any, Any]]:
    """``[(<layout DeviceClass>, <reference DeviceClass>), ...]`` for every
    ``spec`` entry, in request order, or ``[]`` when the option was omitted.

    **Validation, never a silent no-op.** The key must resolve on the layout
    netlist and the value on the reference netlist (both case-insensitively
    via :func:`find_device_class`, the convention every class-naming option
    already follows). A name that resolves on its own side is a clean
    :class:`LvsError` naming every missing class with the classes each side
    actually registers -- the same "typo must be visible" discipline
    ``options.compare_parameters`` applies, and for the same reason: a
    silently-ignored typo would leave the compare pairing by name and
    report a class mismatch that reads like a design defect.
    """
    if not spec:
        return []
    resolved: list[tuple[Any, Any]] = []
    missing: list[str] = []
    for layout_name, reference_name in spec.items():
        layout_class = find_device_class(layout_netlist, layout_name)
        reference_class = find_device_class(reference_netlist, reference_name)
        if layout_class is None:
            missing.append(f"layout '{layout_name}'")
        if reference_class is None:
            missing.append(f"reference '{reference_name}'")
        if layout_class is not None and reference_class is not None:
            resolved.append((layout_class, reference_class))
    if missing:
        raise LvsError(
            "options.device_class_pairs names device class(es) not "
            f"registered on their own side: {', '.join(missing)} -- "
            f"layout device classes available: {_class_names(layout_netlist)}; "
            "reference device classes available: "
            f"{_class_names(reference_netlist)}"
        )
    return resolved


def equivalent_class_names(
    pairs: Sequence[tuple[Any, Any]],
) -> frozenset[tuple[str, str]]:
    """``{(layout class name, reference class name)}``, both lower-cased, of
    every resolved ``pairs`` -- the name-only form
    :func:`~klayout_tools.lvs_mismatch._degraded_param_pair` matches a
    device pair's two classes on.

    ``NetlistComparer`` pairs classes by name and by these declarations and
    nothing else, so the report-side recovery of a pair the comparer never
    made (a minimal cell whose only difference is a value) has to honour
    both to agree with it -- otherwise the cascade it is meant to explain
    stands exactly where the pairing was asked for, and the value difference
    is out of reach of ``options.parameter_tolerance``.
    """
    return frozenset(
        (layout_class.name.lower(), reference_class.name.lower())
        for layout_class, reference_class in pairs or ()
    )


def bulk_layout_class(
    pairs: Sequence[tuple[Any, Any]],
    reference_class: Any,
    layout_netlist: Any,
    model: str,
) -> Any | None:
    """The layout device class ``reference.device_bulk`` takes
    ``reference_class``'s terminal list from (issue #12622): the class a
    resolved ``pairs`` entry pairs it with, else the layout class named
    ``model`` -- the request's own spelling of the reference class, resolved
    as before this issue -- else ``None``.

    A declared pair wins over a same-named layout class because that is the
    class ``NetlistComparer`` will compare the reference class's devices
    with: ``same_device_classes`` takes the reference class out of pairing
    by name.

    Several layout classes may be paired with one reference class
    (``{"ppolyf_u": "RES", "npolyf_u": "RES"}``). ``device_bulk`` adds one
    terminal to the reference class, so that is only reconcilable when they
    all declare the same terminal list; otherwise no single reference class
    can match them all and the request is an :class:`LvsError` naming each
    class -- decided on the whole set, so the order the pairs are written in
    cannot change the outcome.
    """
    paired = {
        layout_class.name: layout_class
        for layout_class, paired_reference in pairs or ()
        if paired_reference is reference_class
    }
    if not paired:
        return find_device_class(layout_netlist, model)
    terminals = {name: _terminal_names(paired[name]) for name in sorted(paired)}
    first, *others = terminals.values()
    if any(other != first for other in others):
        listed = "; ".join(f"'{name}': {names}" for name, names in terminals.items())
        raise LvsError(
            "request.reference.device_bulk: options.device_class_pairs pairs "
            f"reference device class '{reference_class.name}' with layout "
            f"device classes that declare different terminal lists ({listed}) "
            "-- the one terminal this hook adds to the reference class cannot "
            "reconcile it with all of them. Give layout classes of different "
            "terminal counts their own reference class, or drop a pair"
        )
    return next(iter(paired.values()))


def apply_device_class_pairs(comparer: Any, pairs: Sequence[tuple[Any, Any]]) -> None:
    """Declare every pair on ``comparer`` with
    ``NetlistComparer.same_device_classes(layout, reference)``. Comparer
    state, not netlist state -- so every pass that builds a fresh
    ``NetlistComparer`` calls this (see ``lvs_comparer_setup._setup_comparer``),
    the same reason hints and anchors are re-applied per pass."""
    for layout_class, reference_class in pairs or ():
        comparer.same_device_classes(layout_class, reference_class)


def device_class_pair_disclosures(
    pairs: Sequence[tuple[Any, Any]], layout_netlist: Any, reference_netlist: Any
) -> list[dict[str, Any]]:
    """One ``severity: "warning"`` :data:`CATEGORY_DEVICE_CLASS_PAIRED` entry
    per resolved ``pairs`` (``[(<layout class>, <reference class>), ...]``,
    which ``run_lvs`` appends to ``mismatches[]``. Each class's instance
    count is read off its own netlist.

    The disclosure is the point, exactly as for ``reference.device_bulk``:
    the pairing rests on a caller assertion, not on anything the compare
    read from the two netlists, so a ``"match"`` reached through it must
    never be indistinguishable from one where both sides named the device
    alike. ``[]`` when no pair was declared, leaving every other report
    byte-identical."""
    entries: list[dict[str, Any]] = []
    for layout_class, reference_class in pairs or ():
        layout_devices = _instance_count(layout_netlist, layout_class)
        reference_devices = _instance_count(reference_netlist, reference_class)
        entries.append(
            _mismatch(
                CATEGORY_DEVICE_CLASS_PAIRED,
                "warning",
                f"options.device_class_pairs declared layout device class "
                f"'{layout_class.name}' and reference device class "
                f"'{reference_class.name}' to be the same device "
                f"(layout: {layout_devices} instance(s), reference: "
                f"{reference_devices} instance(s)) -- NetlistComparer paired "
                f"them on that assertion rather than on a shared class name, "
                f"so a 'match' does not confirm the two netlists name the "
                f"device alike. The pair's parameters are still compared; "
                f"scope them with options.compare_parameters to leave any "
                f"of them out (see docs/cli/lvs.md, 'device.class_paired')",
                "both",
                device={
                    "layout": None,
                    "reference": None,
                    "class": layout_class.name,
                },
                details={
                    "layout_class": layout_class.name,
                    "reference_class": reference_class.name,
                    "layout_devices": layout_devices,
                    "reference_devices": reference_devices,
                },
            )
        )
    return entries


def device_class_pairs_option(value: Any) -> dict[str, Any]:
    """``{"device_class_pairs": <mapping>}`` when ``value`` is a non-empty
    mapping, else ``{}``: used both to echo the option and to replay it, so
    a request without it produces a report byte-identical to before and a
    committed report without the key replays without it."""
    return (
        {"device_class_pairs": dict(value)} if isinstance(value, dict) and value else {}
    )


def _class_names(netlist: Any) -> str:
    names = sorted(device_class.name for device_class in netlist.each_device_class())
    return ", ".join(names) or "(none)"


def _instance_count(netlist: Any, device_class: Any) -> int:
    """How many devices ``netlist`` instantiates on ``device_class``, matched
    by the class's own name spelling."""
    return sum(
        1
        for circuit in netlist.each_circuit()
        for device in circuit.each_device()
        if device.device_class().name == device_class.name
    )
