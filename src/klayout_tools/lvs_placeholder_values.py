"""The ``subckt-call`` placeholder-value exclusion for ``klt lvs`` (issue
#1907), on either converted side.

Split out of :mod:`klayout_tools.lvs`, which is size-ratcheted, when issue
#9361 added the layout-side twin of the reference-side exclusion: a
``request.layout.form: "subckt-call"`` conversion writes the same literal ``0``
placeholder into a resistor/capacitor card's positional value slot, and that
``0`` was being compared as a real value against a plain-element reference that
carries the schematic's real one. Both sides now share one eligibility proof
and one disclosure (:func:`_apply_placeholder_values`); ``lvs.py`` re-imports
the entry points so ``lvs._apply_reference_placeholder_values`` and
``lvs._resistor_value_classes`` keep resolving for their existing callers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .lvs_base import CATEGORY_DEVICE_PLACEHOLDER_VALUE, find_device_class
from .lvs_mismatch import _mismatch

#: Issue #1907: the *primary* (compared) parameter of each device family whose
#: `form: "subckt-call"` conversion writes a literal `0` placeholder into the
#: plain-element card's positional value slot -- `DeviceClassResistor`'s `R`
#: and `DeviceClassCapacitor`'s `C` (each class's only primary parameter;
#: `L`/`W`/`A`/`P` are secondary and are not compared by default either way).
#: Keyed by the family name `netlist_normalize.ReferenceConversion`
#: reports.
_PLACEHOLDER_VALUE_PARAMETER = {"resistor": "R", "capacitor": "C"}


def _resistor_value_classes(
    compare_parameters: Mapping[str, Sequence[str]] | None,
) -> list[str]:
    """Device-class names ``options.compare_parameters`` asks to compare ``R``
    on (issue #2905) -- the opt-in for a ``form: "subckt-call"`` reference to
    carry a deck-derived ``R`` instead of the ``0`` placeholder.

    Opt-in on purpose: filling ``R`` for every deck-modelled resistor would
    silently turn existing ``match`` results into value comparisons against
    the deck's sheet resistance. Naming ``R`` is the caller asking for it.
    """
    if not compare_parameters:
        return []
    return [
        name
        for name, params in compare_parameters.items()
        if any(param.lower() == "r" for param in params)
    ]


def _apply_reference_placeholder_values(
    spec: Mapping[str, str] | None,
    layout_netlist: Any,
    reference_netlist: Any,
    excluded_parameters: set[tuple[str, str]] | None = None,
    *,
    mutate_classes: bool = True,
    netgen_exclusions: list[tuple[str, str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Exclude a converted reference class's placeholder ``0`` value from the
    compare, so the class can still pair on topology (issue #1907).

    ``spec`` is the ``form: "subckt-call"`` conversion's own
    :attr:`~klayout_tools.netlist_normalize.ReferenceConversion.placeholder_value_classes`
    -- ``{"<device class>": "resistor"|"capacitor"}``, one entry per
    resistor/capacitor class the conversion emitted. Those cards carry the
    literal ``0`` placeholder in their positional value slot because
    :mod:`klayout_tools.netlist_normalize` has no PDK sheet-resistance /
    capacitance-per-area table to compute a real value from (deliberately --
    see that module's docstring).

    **Why this is not merely a cosmetic parameter difference.** ``R``
    (resp. ``C``) is the *primary*, compared parameter of KLayout's
    ``DeviceClassResistor``/``DeviceClassCapacitor``. ``NetlistComparer``
    uses primary-parameter equality to seed device correspondence, so a
    reference class whose every instance reads ``0`` against a layout side
    carrying real, geometry-computed values does not report a per-device
    parameter finding -- it fails to pair the class *at all*, collapsing into
    a wholesale ``device.unmatched``/``topology`` cascade over every instance
    and every net that touches one, even when each instance sits on its own
    distinct, unambiguous net pair. Excluding that one parameter (KLayout's
    own ``EqualDeviceParameters.ignore``, applied to **both** sides' class --
    the comparer consults each side's own class, so ignoring it on the
    reference alone changes nothing) lets topology do the pairing it always
    could have, exactly as an equivalent hand-written ``form:
    "plain-element"`` reference carrying the real values already does.

    **Scoped to the provable placeholder, never to a coincidental zero.**
    Only classes this conversion actually emitted are considered (a
    ``form: "plain-element"`` reference carries real values and never reaches
    here at all), and only when *every* reference-side instance of the class
    reads exactly ``0`` -- the invariant the conversion guarantees by
    construction. A class whose reference-side instances carry any nonzero
    value is left completely alone, so a genuine value defect on a mixed
    reference is still compared and still reported.

    Returns one ``severity: "warning"``
    :data:`CATEGORY_DEVICE_PLACEHOLDER_VALUE` entry per excluded class, which
    ``run_lvs`` appends to ``mismatches[]``. The disclosure is the point,
    exactly as for ``reference.device_bulk``: the resistance /
    capacitance dimension of that class was *not* verified by this compare,
    so a ``"match"`` reached this way is never silently indistinguishable
    from one where the two sides' values actually agreed.

    Never raises: unlike ``reference.device_bulk`` (a caller assertion, where
    an inapplicable entry is a request error), ``spec`` is derived
    internally, so a class that does not resolve on both sides -- or whose
    reference instances are not all placeholders -- is simply left alone and
    diagnosed by the ordinary compare.

    ``excluded_parameters`` (issue #2461), when given, collects every
    ``(class name, parameter name)`` pair this function took out of the
    compare, lower-cased, for both sides' class spellings -- see
    :data:`~klayout_tools.lvs_mismatch.ExcludedParameters`. Nothing
    downstream may then report that parameter as a ``device.property`` error
    in the same run that discloses it as excluded here.

    ``mutate_classes=False`` (issue #2673) runs the identical eligibility
    proof and disclosure but leaves the ``klayout.db`` device classes
    untouched -- the ``engine: "netgen"`` branch, which has no
    ``equal_parameters`` hook and instead carries the proven exclusions into
    its generated setup file. ``netgen_exclusions``, when given, collects one
    ``(layout class name, reference class name, parameter)`` triple per
    excluded class for that purpose; nothing is ever inferred from netgen's
    reported ``value ... 0`` text.
    """
    return _apply_placeholder_values(
        spec,
        layout_netlist,
        reference_netlist,
        excluded_parameters,
        placeholder_side="reference",
        mutate_classes=mutate_classes,
        netgen_exclusions=netgen_exclusions,
    )


def _apply_layout_placeholder_values(
    spec: Mapping[str, str] | None,
    layout_netlist: Any,
    reference_netlist: Any,
    excluded_parameters: set[tuple[str, str]] | None = None,
    *,
    mutate_classes: bool = True,
    netgen_exclusions: list[tuple[str, str, str]] | None = None,
) -> list[dict[str, Any]]:
    """The layout-side twin of :func:`_apply_reference_placeholder_values`
    (issue #9361): exclude a placeholder ``0`` that a ``request.layout.form:
    "subckt-call"`` conversion wrote.

    ``spec`` is that conversion's own
    :attr:`~klayout_tools.netlist_normalize.ReferenceConversion.placeholder_value_classes`
    (``lvs_layout_form._convert_layout_netlist`` returns it), shaped exactly
    like the reference side's. Here the layout carries the ``0`` and the
    reference -- a schematic's ideal ``R1 a b 300k`` card -- carries the real
    value, so the eligibility proof runs over the *layout* instances: the
    parameter leaves the compare only when every layout-side instance of the
    class reads exactly ``0``. Left in, that ``0`` reported ``device.property``
    errors on ``r`` for every paired instance, which no
    ``options.parameter_tolerance`` can absorb (a *relative* tolerance never
    calls a zero-vs-nonzero difference equal).

    Same arguments, returns and ``mutate_classes``/``netgen_exclusions``
    contract as the reference-side function; the disclosure carries
    ``side: "layout"``.
    """
    return _apply_placeholder_values(
        spec,
        layout_netlist,
        reference_netlist,
        excluded_parameters,
        placeholder_side="layout",
        mutate_classes=mutate_classes,
        netgen_exclusions=netgen_exclusions,
    )


def _apply_placeholder_values(
    spec: Mapping[str, str] | None,
    layout_netlist: Any,
    reference_netlist: Any,
    excluded_parameters: set[tuple[str, str]] | None,
    *,
    placeholder_side: str,
    mutate_classes: bool,
    netgen_exclusions: list[tuple[str, str, str]] | None,
) -> list[dict[str, Any]]:
    """The one eligibility proof and exclusion both sides share (issues
    #1907, #9361); the contract is
    :func:`_apply_reference_placeholder_values`'s. ``placeholder_side`` names
    the netlist whose converted instances must *all* read ``0`` before the
    parameter is excluded."""
    entries: list[dict[str, Any]] = []
    if not spec:
        return entries

    import klayout.db as kdb

    for model, kind in sorted(spec.items()):
        parameter = _PLACEHOLDER_VALUE_PARAMETER.get(kind)
        if parameter is None:
            continue
        layout_class = find_device_class(layout_netlist, model)
        reference_class = find_device_class(reference_netlist, model)
        if reference_class is None or layout_class is None:
            # The class is not instantiated on one of the two sides; there is
            # nothing to pair and the ordinary compare already says so.
            continue
        if not reference_class.has_parameter(
            parameter
        ) or not layout_class.has_parameter(parameter):
            continue

        layout_parameter_id = layout_class.parameter_id(parameter)
        reference_parameter_id = reference_class.parameter_id(parameter)
        layout_values = _class_values(layout_netlist, layout_class, layout_parameter_id)
        reference_values = _class_values(
            reference_netlist, reference_class, reference_parameter_id
        )
        placeholder_values = (
            reference_values if placeholder_side == "reference" else layout_values
        )
        if not placeholder_values or any(value != 0.0 for value in placeholder_values):
            # Not (or not only) the conversion's placeholder -- leave the
            # class's value comparison exactly as it was.
            continue

        if mutate_classes:
            reference_class.equal_parameters = kdb.EqualDeviceParameters.ignore(
                reference_parameter_id
            )
            layout_class.equal_parameters = kdb.EqualDeviceParameters.ignore(
                layout_parameter_id
            )
        if netgen_exclusions is not None:
            netgen_exclusions.append(
                (layout_class.name, reference_class.name, parameter)
            )

        if excluded_parameters is not None:
            # Issue #2461: record it under *both* sides' own class spelling
            # (`NetlistSpiceReader` upper-cases a SPICE-read class name while
            # a deck-declared one keeps its own casing, and the lookups
            # downstream key off whichever object the comparer handed them).
            excluded_parameters.add((reference_class.name.lower(), parameter.lower()))
            excluded_parameters.add((layout_class.name.lower(), parameter.lower()))

        entries.append(
            _placeholder_disclosure(
                placeholder_side,
                reference_class if placeholder_side == "reference" else layout_class,
                parameter,
                kind,
                placeholder_values,
                layout_values,
                reference_values,
            )
        )

    return entries


def _class_values(netlist: Any, device_class: Any, parameter_id: int) -> list[float]:
    """Every instance's ``parameter_id`` on ``device_class`` across
    ``netlist``, matched by the class's own name spelling (the conversion's
    spec may be cased differently from what the SPICE reader registered)."""
    return [
        device.parameter(parameter_id)
        for circuit in netlist.each_circuit()
        for device in circuit.each_device()
        if device.device_class().name == device_class.name
    ]


def _placeholder_disclosure(
    placeholder_side: str,
    placeholder_class: Any,
    parameter: str,
    kind: str,
    placeholder_values: list[float],
    layout_values: list[float],
    reference_values: list[float],
) -> dict[str, Any]:
    """One ``severity: "warning"`` :data:`CATEGORY_DEVICE_PLACEHOLDER_VALUE`
    entry for an excluded class, worded for the side that carries the
    placeholder. The reference-side entry (issue #1907) is byte-identical to
    what it always was; the layout-side one (issue #9361) adds
    ``placeholder_side`` and the reference's own uncompared values as
    ``reference_values``, since its ``layout_values`` are the placeholders."""
    reference_side = placeholder_side == "reference"
    details: dict[str, Any] = {
        "parameter": parameter,
        "device_kind": kind,
        "reference_devices": len(reference_values),
        "layout_devices": len(layout_values),
        "layout_values": sorted(set(layout_values)),
    }
    if not reference_side:
        details["placeholder_side"] = placeholder_side
        details["reference_values"] = sorted(set(reference_values))
    return _mismatch(
        CATEGORY_DEVICE_PLACEHOLDER_VALUE,
        "warning",
        f"{placeholder_side} device class '{placeholder_class.name}' was "
        f"converted from a subcircuit call (request.{placeholder_side}.form: "
        f'"subckt-call"), so its {parameter!r} value is the literal '
        f"0 placeholder on all {len(placeholder_values)} {placeholder_side} "
        f"instance(s) -- klt lvs has no PDK sheet-resistance/"
        f"capacitance-per-area data to compute a real one. "
        f"{parameter!r} was therefore excluded from this compare on "
        f"both sides (layout: {len(layout_values)} instance(s)"
        + _layout_values_clause(parameter, layout_values)
        + ") and the two sides were paired on topology alone -- that "
        f"dimension of the compare is not independently verified. "
        f"Supply a {placeholder_side} in the plain-element form carrying real "
        f"{parameter!r} values to compare it (see docs/cli/lvs.md, "
        "'device.placeholder_value')",
        placeholder_side,
        device={
            "layout": None,
            "reference": None,
            "class": placeholder_class.name,
        },
        details=details,
    )


def _layout_values_clause(parameter: str, values: list[float]) -> str:
    """``", <parameter> <value-or-range>"`` for a non-empty layout-side value
    set, else the empty string -- the parenthetical a
    :data:`CATEGORY_DEVICE_PLACEHOLDER_VALUE` description carries."""
    if not values:
        return ""
    if len(set(values)) == 1:
        return f", {parameter} {_format_placeholder_value(values[0])}"
    return (
        f", {parameter} {_format_placeholder_value(min(values))}"
        f"..{_format_placeholder_value(max(values))}"
    )


def _format_placeholder_value(value: float) -> str:
    """A compact, round-trippable rendering of one layout-side device value
    for a :data:`CATEGORY_DEVICE_PLACEHOLDER_VALUE` description -- an integral
    value without its trailing ``.0`` (``120000`` rather than ``120000.0``),
    everything else via ``repr``."""
    if value == int(value):
        return str(int(value))
    return repr(value)
