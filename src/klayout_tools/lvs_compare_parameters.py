"""``options.compare_parameters`` for ``klt lvs`` (issue #1928): scope which
device-class parameters take part in the compare.

Split out of :mod:`klayout_tools.lvs`, which is size-ratcheted. The option
was already self-contained -- every dependency it has lives in a sibling
``lvs_*.py`` leaf module (:mod:`~klayout_tools.lvs_base` for the error and
the disclosure category, :mod:`~klayout_tools.lvs_mismatch` for the entry
builder, :mod:`~klayout_tools.lvs_coverage` for which side a class name is
read from), so this module imports nothing from ``lvs.py``. A behaviour-
preserving move: option validation, ``DeviceClass.enable_parameter``
scoping, error text and the ``device.parameter_excluded`` disclosures are
unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, NamedTuple

from .lvs_base import CATEGORY_DEVICE_PARAMETER_EXCLUDED, LvsError, find_device_class
from .lvs_coverage import _layout_read_names
from .lvs_mismatch import _mismatch


class _ClassScope(NamedTuple):
    """One applied ``spec`` entry: the classes it reached (layout first), the
    parameter names they declare, those it took out of the compare, and the
    classes among ``classes`` that reports read by name."""

    classes: list[Any]
    known_params: dict[str, str]
    narrowed: set[str]
    reported: list[Any]


def parse_compare_parameters(options: Mapping[str, Any]) -> dict[str, list[str]] | None:
    """Resolve ``options.compare_parameters`` into an ordered
    ``{<device-class name>: [<parameter name>, ...]}`` mapping, or ``None``
    when the key is absent (issue #1928).

    Every numeric parameter a device class declares is always compared by
    KLayout's own ``NetlistComparer`` unless ``DeviceClass.enable_parameter``
    is used to turn it off -- nothing in the request document reached that
    hook before this option existed, so a single always-compared parameter
    neither side can state identically (a geometry-derived layout-side value
    a reference netlist's own device cards never carry, for instance) made
    ``status: "match"`` unreachable, with no escape hatch narrower than
    teaching one side to state the missing parameter (explicitly out of
    scope for this option -- see :func:`apply_compare_parameters`).

    ``compare_parameters`` names, per device class, the parameters to
    compare; every other parameter that class declares is disabled via
    ``enable_parameter(name, False)`` before the comparer runs (see
    :func:`apply_compare_parameters`) and disclosed as a
    ``severity: "warning"`` :data:`CATEGORY_DEVICE_PARAMETER_EXCLUDED` entry
    per suppressed parameter, so a ``"match"`` reached this way is never
    silently indistinguishable from a full parameter compare.

    An empty list (issue #9361) scopes its class to **no parameters at
    all** -- topology only. That is the route to ``status: "match"`` for a
    deck-typed layout passive against a schematic's ideal card, whose
    geometry-derived parameters (``l_um``/``w_um`` against the ideal card's
    ``0``) no named subset can state identically; every parameter the class
    declares is then disabled and each one that was primary is disclosed
    like any other the option narrowed away. A ``C``/``R`` value compare
    stays available to a caller whose reference carries a real value: name
    it instead.

    A wrong-shaped value is a clean request error, matching this module's
    other option-parsing convention (see
    :func:`~klayout_tools.lvs_combine._parse_combine_devices`): the value
    must be a non-empty JSON object whose keys are non-empty device-class
    name strings and whose values are lists of non-empty parameter-name
    strings (empty meaning topology only, as above). Naming a device class
    or parameter that does
    not actually exist is *not* validated here -- that requires resolving
    against the two netlists' own device classes, which is not yet
    available at request-parse time; see :func:`apply_compare_parameters`
    for that check (the same two-stage split ``options.combine_devices``'s
    list shape uses between
    :func:`~klayout_tools.lvs_combine._parse_combine_devices` and
    :func:`~klayout_tools.lvs_combine._validate_combine_device_classes`).
    """
    if "compare_parameters" not in options:
        return None
    value = options["compare_parameters"]
    if not isinstance(value, dict) or not value:
        raise LvsError(
            "options.compare_parameters must be a non-empty JSON object "
            "mapping a device-class name to a list of parameter-name "
            "strings to compare (empty: topology only), "
            'e.g. {"NFET_01V8": ["W", "L"]}'
        )
    result: dict[str, list[str]] = {}
    for class_name, params in value.items():
        if not isinstance(class_name, str) or not class_name.strip():
            raise LvsError(
                "options.compare_parameters keys must be non-empty "
                "device-class name strings"
            )
        if not isinstance(params, list) or not all(
            isinstance(name, str) and name.strip() for name in params
        ):
            raise LvsError(
                f"options.compare_parameters['{class_name}'] must be a "
                "list of non-empty parameter-name strings (empty: no "
                "parameters, topology only)"
            )
        result[class_name.strip()] = [name.strip() for name in params]
    return result


def _record_excluded_parameters(
    device_class: Any,
    wanted_lower: set[str],
    excluded_parameters: set[tuple[str, str]] | None,
    narrowed_parameters: set[tuple[str, str]] | None = None,
    primary_before: AbstractSet[str] = frozenset(),
) -> None:
    """Note every parameter ``apply_compare_parameters`` just disabled on
    ``device_class``, keyed by that side's own class spelling -- the two
    sides' spellings can differ, see
    :func:`~klayout_tools.lvs._apply_reference_placeholder_values`.

    **Two sets, because they answer two different questions** (issue #2654):

    * ``excluded_parameters`` (issue #2461) -- *every* parameter this option
      just disabled, whatever its state beforehand. This is the set the
      classification pass downstream reads to keep itself from reporting a
      ``device.property`` error on, or vetoing an
      ``options.parameter_tolerance`` snap over, a parameter this run does
      not compare. It has to stay complete: that pass deliberately walks
      *secondary* parameters too (see
      :func:`~klayout_tools.lvs_mismatch._param_pair_is_comparable`), so
      dropping one from this set would put a difference the engine never
      looked at back into ``mismatches[]``.
    * ``narrowed_parameters`` (issue #2654) -- only the parameters this
      option genuinely *took out of* the compare: the ones whose
      ``is_primary`` was ``True`` before ``enable_parameter`` ran
      (``primary_before``, lower-cased). A parameter the device class itself
      already declared secondary was never going to be compared, so naming a
      sibling parameter did not exclude it and the report must not say it
      did -- it is disclosed as ``reason: "secondary"`` instead (see
      :data:`~klayout_tools.lvs.PARAMETER_NOT_COMPARED_SECONDARY`).

    A no-op for whichever set the caller did not ask for.
    """
    excluded = {
        (device_class.name.lower(), param.name.lower())
        for param in device_class.parameter_definitions()
        if param.name.lower() not in wanted_lower
    }
    if excluded_parameters is not None:
        excluded_parameters.update(excluded)
    if narrowed_parameters is not None:
        narrowed_parameters.update(
            pair for pair in excluded if pair[1] in primary_before
        )


def apply_compare_parameters(
    spec: dict[str, list[str]] | None,
    layout_netlist: Any,
    reference_netlist: Any,
    excluded_parameters: set[tuple[str, str]] | None = None,
    narrowed_parameters: set[tuple[str, str]] | None = None,
    class_pairs: Sequence[tuple[Any, Any]] = (),
) -> list[dict[str, Any]]:
    """Enable exactly the requested parameters on each named device class,
    disabling every other declared parameter on **both** sides via
    ``DeviceClass.enable_parameter`` before the comparer is constructed
    (issue #1928). An empty list (issue #9361) disables all of them.

    ``spec`` is :func:`parse_compare_parameters`'s resolved
    ``{<device-class name>: [<parameter name>, ...]}`` mapping. Applied to
    both sides' own ``DeviceClass`` instance for the named class (matched
    case-insensitively via :func:`find_device_class`, the same convention
    ``reference.device_bulk``/``combine_devices``'s list shape already use,
    since ``NetlistSpiceReader`` upper-cases class names read back from
    SPICE while a deck-declared class keeps its own casing) -- symmetrically,
    the same way
    :func:`~klayout_tools.lvs._apply_reference_placeholder_values` excludes a
    parameter on both sides, because ``NetlistComparer`` consults each
    device's own class object, not a single shared one.

    ``class_pairs`` (issue #9361) is ``options.device_class_pairs``'
    resolved ``[(<layout class>, <reference class>), ...]``: a name that
    resolves on one side only is also scoped on the *other* side of a
    declared pair it belongs to. A pair the caller declared to be one device
    is one device here too, so ``{"<deck cap class>": []}`` scopes the
    schematic's generic ``CAP`` as well, and the two sides' primary
    parameter sets cannot disagree the way ``NetlistComparer`` would
    otherwise read them (it seeds the compare from the layout class's).
    A name that resolves on both sides by its own name is never redirected
    to a pair partner.

    **Validation, never a silent no-op.** A device-class name that resolves
    on *neither* side, or a parameter name not declared by the class on
    either side it does resolve on, is a clean :class:`LvsError` naming the
    typo and what is actually available -- the same "typo must be visible"
    discipline ``hints.same_nets`` and ``options.combine_devices``'s array
    form already apply (a silently-ignored typo here would look exactly like
    a device class whose every parameter happens to agree, which is far more
    dangerous than a typo that simply does nothing). A class named in
    ``spec`` but present on only one side is legitimate (mirrors
    ``options.combine_devices``'s own "present on just one side is not an
    error" rule) and is scoped on that side alone.

    **Narrower than teaching a side to state the missing parameter.** This
    option does not compute or synthesize a value for the disabled
    parameter on either side -- it removes that parameter from the compare
    entirely, on both sides, for the named class. Reconciling *what* a
    missing parameter should read (the way ``reference.device_bulk``
    reconciles a missing bulk terminal) is a narrower, per-case fix this
    issue deliberately leaves out of scope; this is the generic escape
    hatch for when that narrower fix is not (yet) available.

    Returns one ``severity: "warning"`` :data:`CATEGORY_DEVICE_PARAMETER_EXCLUDED`
    entry per parameter this option **narrowed away** from a named class (one
    entry regardless of how many sides that class resolves on, ``side:
    "both"``), which ``run_lvs`` appends to ``mismatches[]``. The disclosure
    is the point -- same discipline as ``device.bulk_reconciled``/
    ``device.placeholder_value``: a ``"match"`` reached with a parameter
    scoped out is never silently indistinguishable from one where every
    parameter actually agreed.

    **"Narrowed away", not "unnamed"** (issue #2654). Because the option can
    only narrow, enabling one secondary parameter of a class necessarily
    disables every other parameter that class declares -- so naming
    ``["R", "L", "W"]`` on a resistor also disables its ``A``/``P``. Those
    two were ``is_primary == False`` by ``DeviceClassResistor``'s own
    definition and therefore never took part in any default compare either:
    the caller's option changed nothing about them, and crediting it with
    excluding them attributed to the caller an exclusion that is KLayout's
    own class default (the caller asked for *more* coverage and the report
    answered with two warnings saying it dropped two axes). Only a parameter
    that was primary -- actually being compared -- immediately before this
    function ran yields an entry; the rest are disclosed, accurately, as
    ``reason: "secondary"`` by
    :func:`~klayout_tools.lvs._device_parameter_coverage` and by the
    ``device.geometry_not_compared`` warning beside it.

    ``excluded_parameters`` (issue #2461) and ``narrowed_parameters``
    (issue #2654), when given, collect ``(class name, parameter name)`` pairs
    disabled here, lower-cased -- the first every one of them, the second only
    the ones that were primary beforehand. A name stands for one class object,
    the reference's only where :func:`_layout_read_names` lacks it: the two
    netlists can spell unrelated classes alike. See
    :func:`_record_excluded_parameters` for why the two sets differ, and
    :data:`~klayout_tools.lvs_mismatch.ExcludedParameters`. Before the first
    set existed, the classification pass downstream still walked *every* declared
    parameter and reported a ``device.property`` **error** for each one that
    differed, including the very parameters disclosed as excluded right here
    (issue #2462's measurement: a class scoped to ``["L", "W"]`` against a
    placeholder-excluded reference reported error findings on ``R``/``A``/
    ``P`` in the same report that said all three were excluded).
    """
    if not spec:
        return []

    _reject_unknown_classes(spec, layout_netlist, reference_netlist)

    layout_read = _layout_read_names(layout_netlist, class_pairs)
    excluded: set[tuple[str, str]] = set()
    narrowed: set[tuple[str, str]] = set()
    scoped = [
        _apply_class_scope(
            class_name,
            wanted_params,
            layout_netlist,
            reference_netlist,
            excluded,
            narrowed,
            layout_read,
            class_pairs,
        )
        for class_name, wanted_params in spec.items()
    ]

    # Two keys can reach one class (case variants, or both names of a declared
    # pair), and a later one can re-enable what an earlier one disabled.
    # Everything reported below therefore describes the final flags.
    enabled = {
        (device_class.name.lower(), param.name.lower())
        for scope in scoped
        for device_class in scope.reported
        for param in device_class.parameter_definitions()
        if param.is_primary
    }
    if excluded_parameters is not None:
        excluded_parameters.update(excluded - enabled)
    if narrowed_parameters is not None:
        narrowed_parameters.update(narrowed - enabled)

    return [entry for scope in scoped for entry in _excluded_parameter_entries(scope)]


def _reject_unknown_classes(
    spec: Mapping[str, list[str]],
    layout_netlist: Any,
    reference_netlist: Any,
) -> None:
    """Raise :class:`LvsError` naming every ``spec`` class that is present
    in neither netlist, with the classes available across both sides. Runs
    netlist-wide before any class is scoped."""
    known_classes: dict[str, str] = {}
    for netlist in (layout_netlist, reference_netlist):
        for device_class in netlist.each_device_class():
            known_classes.setdefault(device_class.name.lower(), device_class.name)
    unknown_classes = sorted(
        {name for name in spec if name.lower() not in known_classes}
    )
    if unknown_classes:
        available = ", ".join(sorted(known_classes.values())) or "(none)"
        raise LvsError(
            "options.compare_parameters names device class(es) present in "
            f"neither the layout nor the reference netlist: "
            f"{', '.join(unknown_classes)} -- device classes available "
            f"across both sides: {available}"
        )


def _apply_class_scope(
    class_name: str,
    wanted_params: list[str],
    layout_netlist: Any,
    reference_netlist: Any,
    excluded_parameters: set[tuple[str, str]] | None,
    narrowed_parameters: set[tuple[str, str]] | None,
    layout_read: AbstractSet[str],
    class_pairs: Sequence[tuple[Any, Any]] = (),
) -> _ClassScope:
    """Scope one ``spec`` entry's device class on each side it resolves on:
    the named parameters are validated first (a typo aborts the run), then
    the class is scoped. Returns what the caller needs to disclose the
    narrowed-away parameters once every entry has been applied."""
    layout_class = find_device_class(layout_netlist, class_name)
    reference_class = find_device_class(reference_netlist, class_name)
    # Issue #9361: a side the name does not reach is filled in from a
    # declared pair the *other* side belongs to (see `apply_compare_parameters`).
    for pair_layout, pair_reference in class_pairs:
        if reference_class is pair_reference and layout_class is None:
            layout_class = pair_layout
        if layout_class is pair_layout and reference_class is None:
            reference_class = pair_reference
    resolved_classes = [
        device_class
        for device_class in (layout_class, reference_class)
        if device_class is not None
    ]

    known_params: dict[str, str] = {}
    for device_class in resolved_classes:
        for param in device_class.parameter_definitions():
            known_params.setdefault(param.name.lower(), param.name)
    _reject_unknown_parameters(class_name, wanted_params, known_params)

    reported = [
        device_class
        for device_class, is_layout in (
            (layout_class, True),
            (reference_class, False),
        )
        if device_class is not None
        and (device_class.name.lower() in layout_read) == is_layout
    ]
    narrowed_lower = _enable_wanted_parameters(
        resolved_classes,
        {name.lower() for name in wanted_params},
        reported,
        excluded_parameters,
        narrowed_parameters,
    )
    return _ClassScope(resolved_classes, known_params, narrowed_lower, reported)


def _reject_unknown_parameters(
    class_name: str,
    wanted_params: list[str],
    known_params: Mapping[str, str],
) -> None:
    """Raise :class:`LvsError` naming every requested parameter the class
    declares on neither side it resolves on, with what it does declare."""
    unknown_params = sorted(
        {name for name in wanted_params if name.lower() not in known_params}
    )
    if unknown_params:
        available = ", ".join(sorted(known_params.values())) or "(none)"
        raise LvsError(
            f"options.compare_parameters['{class_name}'] names "
            f"parameter(s) not declared by that device class: "
            f"{', '.join(unknown_params)} -- parameters available on "
            f"'{class_name}': {available}"
        )


def _enable_wanted_parameters(
    resolved_classes: list[Any],
    wanted_lower: set[str],
    reported: Sequence[Any],
    excluded_parameters: set[tuple[str, str]] | None,
    narrowed_parameters: set[tuple[str, str]] | None,
) -> set[str]:
    """Enable exactly ``wanted_lower`` on every resolved class (disabling
    all its other declared parameters) and record what was disabled on the
    ``reported`` ones; returns the parameters this took out of the compare -- primary on
    *either* side beforehand, lower-cased."""
    # Issue #2654: which parameters were *actually taking part* in the
    # compare before this option ran, per resolved side.
    # `enable_parameter` flips `is_primary` in place, so the snapshot has
    # to be taken before the loop below -- and only a parameter that was
    # primary here is one this option genuinely narrowed away (see
    # `apply_compare_parameters`' "Narrowed away, not unnamed").
    primary_before: list[tuple[Any, frozenset[str]]] = [
        (
            device_class,
            frozenset(
                param.name.lower()
                for param in device_class.parameter_definitions()
                if param.is_primary
            ),
        )
        for device_class in resolved_classes
    ]

    for device_class, was_primary in primary_before:
        for param in device_class.parameter_definitions():
            device_class.enable_parameter(
                param.name, param.name.lower() in wanted_lower
            )
        if device_class in reported:
            _record_excluded_parameters(
                device_class,
                wanted_lower,
                excluded_parameters,
                narrowed_parameters,
                was_primary,
            )

    # Primary on *either* resolved side is enough to disclose: the two
    # sides' class objects are distinct (and a class resolving on one side
    # only is legitimate), while the entry built from it is a single
    # `side: "both"` disclosure per parameter.
    return {
        name
        for _, was_primary in primary_before
        for name in was_primary
        if name not in wanted_lower
    }


def _excluded_parameter_entries(scope: _ClassScope) -> list[dict[str, Any]]:
    """One ``severity: "warning"`` :data:`CATEGORY_DEVICE_PARAMETER_EXCLUDED`
    entry per parameter the scope narrowed away from the class, in name
    order. An empty scope (issue #9361) says so: the class was scoped to
    topology only. Read after every ``spec`` entry has been applied, from the
    flags of the first resolved class (the layout's, when it has one)."""
    resolved_classes, known_params, narrowed_lower, _ = scope
    resolved_name = resolved_classes[0].name
    wanted_lower = {
        param.name.lower()
        for param in resolved_classes[0].parameter_definitions()
        if param.is_primary
    }
    compared_names = sorted(
        known_params[name] for name in wanted_lower if name in known_params
    )
    entries: list[dict[str, Any]] = []
    for param_lower, param_name in sorted(known_params.items()):
        if param_lower in wanted_lower or param_lower not in narrowed_lower:
            continue
        entries.append(
            _mismatch(
                CATEGORY_DEVICE_PARAMETER_EXCLUDED,
                "warning",
                f"options.compare_parameters scoped device class "
                f"'{resolved_name}' to compare "
                + (f"only {compared_names}" if compared_names else "no parameters")
                + f" -- '{param_name}' was excluded from "
                "this compare and is NOT verified; a 'match' does not "
                "confirm the two sides agree on it (see "
                "docs/cli/lvs.md, 'device.parameter_excluded')",
                "both",
                device={
                    "layout": None,
                    "reference": None,
                    "class": resolved_name,
                },
                details={
                    "parameter": param_name,
                    "compared_parameters": compared_names,
                },
            )
        )
    return entries
