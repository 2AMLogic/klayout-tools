"""Device dimension diagnostics and coverage classification for ``klt lvs``
(issues #2461/#5653/#11267/#12000).

Which device-class families participate in the ``device_parameter_coverage``
block, which of those additionally raise the
``device.geometry_not_compared`` warning, the sentence in that warning which
says what this run compared (issue #12000), and -- issue #11267 -- the prose a
family that does *not* raise it carries on its entry in place of the
warning. Split out of ``lvs.py`` (the same decomposition as
``lvs_combine.py``); the names are re-imported there, so
``klayout_tools.lvs`` keeps exposing them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence, Set
from typing import TYPE_CHECKING, Any

from .lvs_base import CATEGORY_DEVICE_IMPLAUSIBLE_DIMENSIONS
from .lvs_mismatch import _mismatch

if TYPE_CHECKING:
    import klayout.db as kdb

#: A parsed W or L at or above this (10 cm, above any reticle or die) is
#: implausible and reported per device. The smallest sky130 and gf180mcu
#: dimension (about 0.13 um) mis-scaled by 1e6 -- a library's ``w=130000u``
#: read as absolute SI, issue #9069 -- lands at 1.3e5 um, under the former
#: one-metre threshold, and was silent.
_IMPLAUSIBLE_DIMENSION_UM = 100_000

#: Issue #2461: the device-class families whose *geometry* sits entirely
#: outside a default compare, keyed by the `klayout.db` class name (resolved
#: lazily, the way ``_COMBINE_PARAMETER_CONSERVATION_RULES`` is) to the
#: `device_kind` label reported for them. All are matched with `isinstance`,
#: so each one's `*WithBulk` flavour -- a subclass declaring the identical
#: parameter set -- is covered without being listed.
#:
#: Deliberately *only* these three. A MOS class's own geometry (`L`/`W`) is
#: primary and therefore compared; its secondary `AS`/`AD`/`PS`/`PD` diffusion
#: parameters are a genuinely narrower gap and reporting them here would add a
#: warning to essentially every `klt lvs` run for no new information about
#: whether the device was *sized* correctly. For a resistor/capacitor there is
#: no such consolation: `R`/`C` is the only primary parameter, so no dimension
#: of the drawn device is compared at all. Issue #12000 adds the diode, the
#: widest case of the three: ``kdb.DeviceClassDiode`` declares ``A``/``P`` and
#: marks *neither* primary, so a reference diode whose area is wrong reads
#: ``match`` by default -- and, until the class was listed here, nothing in
#: the report said the area had not been compared.
_GEOMETRY_DISCLOSURE_CLASS_KINDS: tuple[tuple[str, str], ...] = (
    ("DeviceClassResistor", "resistor"),
    ("DeviceClassCapacitor", "capacitor"),
    ("DeviceClassDiode", "diode"),
)

#: Issue #5653: the device-class families that appear in the
#: ``device_parameter_coverage`` block *without* ever raising a
#: ``CATEGORY_DEVICE_GEOMETRY_NOT_COMPARED`` warning. A MOS class's
#: ``L``/``W`` are primary and compared, so a warning would be per-run noise
#: (the #2461 decision stands); but the block must still say so positively,
#: or ``[]`` is ambiguous between "verified" and "nothing verified".
#: ``DeviceClassMOS4Transistor`` subclasses the 3-terminal class, so one
#: entry covers both.
_COVERAGE_ONLY_CLASS_KINDS: tuple[tuple[str, str], ...] = (
    ("DeviceClassMOS3Transistor", "mos"),
)


def _geometry_disclosure_kind(device_class: Any, kdb_module: Any) -> str | None:
    """The :data:`_GEOMETRY_DISCLOSURE_CLASS_KINDS` label for ``device_class``
    (``"resistor"``/``"capacitor"``/``"diode"``), or ``None`` for every other
    class."""
    for class_name, kind in _GEOMETRY_DISCLOSURE_CLASS_KINDS:
        klayout_class = getattr(kdb_module, class_name, None)
        if klayout_class is not None and isinstance(device_class, klayout_class):
            return kind
    return None


def _coverage_kind(device_class: Any, kdb_module: Any) -> str | None:
    """The ``device_kind`` for ``device_class``'s ``device_parameter_coverage``
    entry: a warning-bearing kind (:func:`_geometry_disclosure_kind`) or a
    coverage-only one (:data:`_COVERAGE_ONLY_CLASS_KINDS`, issue #5653), else
    ``None``."""
    kind = _geometry_disclosure_kind(device_class, kdb_module)
    if kind is not None:
        return kind
    for class_name, kind in _COVERAGE_ONLY_CLASS_KINDS:
        klayout_class = getattr(kdb_module, class_name, None)
        if klayout_class is not None and isinstance(device_class, klayout_class):
            return kind
    return None


#: Issue #11267: the ``device_parameter_coverage[]`` key carrying the prose a
#: coverage-only kind's ``"secondary"`` parameters get in place of the
#: ``device.geometry_not_compared`` warning. Added by :func:`_warning_absent`
#: only when there is something to explain, so the key's absence keeps
#: meaning "every exclusion of this class is disclosed by its own entry".
WARNING_ABSENT_REASON = "warning_absent_reason"


def _warning_absent(
    kind: str, compared: list[str], secondary: list[str], warns: bool
) -> dict[str, str]:
    """``{WARNING_ABSENT_REASON: <text>}`` to spread into one coverage entry
    (issue #11267), or ``{}`` when there is nothing to explain: the class
    raises the ``device.geometry_not_compared`` warning itself
    (``warns``, a resistor/capacitor/diode) or has no ``"secondary"``
    parameter.

    The text is what that warning says about *its* classes -- the
    ``secondary`` parameters took no part in the compare and each is NOT
    verified -- plus what the warning never needs to say, being itself the
    answer: why no ``mismatches[]`` entry is raised for them (the #2461/#5653
    decision, keyed on the class kind rather than on what this run compared).

    The sentence about this run's scope is built from ``compared``, so a
    class narrowed by ``options.compare_parameters`` is described as it was
    compared: with ``compared == ["W"]`` the text never claims ``L`` took
    part. It deliberately gives no "name them in ``compare_parameters``"
    advice (the warning does): under ``reference.form: "subckt-call"`` the
    conversion ignores a MOS card's ``ad``/``as``/``pd``/``ps``, so naming
    ``AS``/``AD``/``PS``/``PD`` cannot verify them against the schematic.
    """
    if warns or not secondary:
        return {}
    if compared:
        scope = f"The compared parameter(s) in this run were {compared}."
    else:
        scope = "No parameter of this class was compared in this run."
    text = (
        f"The {sorted(secondary)} parameter(s) of this {kind} class are *secondary* "
        "-- KLayout declares them non-primary and kdb.NetlistComparer compares "
        "primary parameters only -- so none of them took part in this compare "
        "and each is NOT verified: they could differ between the two sides by "
        "any amount and this run would still report 'match'. No "
        "device.geometry_not_compared entry is raised for them. That warning "
        "is reserved for resistor, capacitor and diode classes, whose whole "
        "geometry sits outside a default compare; a MOS class's L/W are "
        "primary and compared by default, so a warning here would land on "
        f"essentially every klt lvs run. {scope} Only this block names these "
        "secondary parameters: mismatches[] and category_counts carry nothing "
        "about them, so a gate that must reject an unverified parameter has to "
        "read not_compared (see docs/cli/lvs.md, "
        "'device.geometry_not_compared')."
    )
    return {WARNING_ABSENT_REASON: text}


#: Issue #2461: the stable ``device_parameter_coverage[].not_compared[].reason``
#: values -- why one declared parameter of a participating class took no part
#: in the compare.
#:
#: * ``"secondary"`` -- the class's own built-in definition marks it
#:   non-primary (``is_primary == False``) and nothing in the request changed
#:   that, so ``kdb.NetlistComparer`` never compares it. This is the case
#:   issue #2461 was filed about: it has no other disclosure anywhere in the
#:   report, which is why it also yields a
#:   :data:`CATEGORY_DEVICE_GEOMETRY_NOT_COMPARED` warning. Issue #2654: this
#:   covers a parameter ``options.compare_parameters`` *disabled* while
#:   scoping a class to a different subset, too -- the option can only
#:   narrow, so enabling one parameter necessarily disables the siblings the
#:   caller did not name, and a sibling that was already secondary was never
#:   in the compare for the option to remove it from.
#: * ``"placeholder_value"`` -- excluded by
#:   :func:`_apply_reference_placeholder_values` (issue #1907); already
#:   disclosed as :data:`CATEGORY_DEVICE_PLACEHOLDER_VALUE`.
#: * ``"deck"`` -- excluded by the layout deck's ignored parameters (#4312).
#: * ``"compare_parameters"`` -- *narrowed away* by
#:   :func:`apply_compare_parameters` (issue #1928): it was being compared
#:   (``is_primary == True``) until that option scoped the class to a subset
#:   that does not name it. Already disclosed as
#:   :data:`CATEGORY_DEVICE_PARAMETER_EXCLUDED`. Reserved for exactly that
#:   case since issue #2654 -- never a parameter the class itself declared
#:   secondary.
PARAMETER_NOT_COMPARED_SECONDARY = "secondary"
PARAMETER_NOT_COMPARED_PLACEHOLDER_VALUE = "placeholder_value"
PARAMETER_NOT_COMPARED_DECK = "deck"
PARAMETER_NOT_COMPARED_COMPARE_PARAMETERS = "compare_parameters"


def _paired_diode_layouts(
    class_pairs: Sequence[tuple[Any, Any]],
    layout_classes: Mapping[str, tuple[Any, int]],
    reference_classes: Mapping[str, tuple[Any, int]],
) -> dict[str, list[Any]]:
    """``{<row name>: [<layout diode class>, ...]}``: the classes whose
    parameter flags can govern a participating row touched by a declared pair.

    Layout classes declared against one reference class form a group. KLayout
    applies a single member's flags to the whole group and does not guarantee
    which -- a member outside the selected top included. A row name can reach
    two groups, one as a layout class and one as a reference class.
    """
    from klayout.db import DeviceClassDiode

    partners: dict[str, str] = {}
    groups: dict[str, dict[str, Any]] = {}
    for layout, reference in class_pairs:
        if not isinstance(layout, DeviceClassDiode) or not isinstance(
            reference, DeviceClassDiode
        ):
            continue
        partners[layout.name.lower()] = reference.name.lower()
        groups.setdefault(reference.name.lower(), {})[layout.name] = layout

    sources: dict[str, list[Any]] = {}
    for name in layout_classes.keys() | reference_classes.keys():
        members = dict(groups.get(name, {})) if name in reference_classes else {}
        own = layout_classes.get(name)
        if own:
            if not isinstance(own[0], DeviceClassDiode):
                continue
            if name in partners:
                members.update(groups[partners[name]])
            elif members:  # paired with the reference class by name
                members[own[0].name] = own[0]
        if members:
            sources[name] = list(members.values())
    return sources


def _layout_read_names(
    layout_netlist: Any, class_pairs: Sequence[tuple[Any, Any]]
) -> set[str]:
    """The lower-cased class names a report looks up on the layout side: those
    the layout netlist instantiates (the comparer and the classifier read the
    layout device's flags) and the diode layout classes of a declared pair,
    whose flags coverage reads even when no device uses them."""
    from klayout.db import DeviceClassDiode

    names = {
        device.device_class().name.lower()
        for circuit in layout_netlist.each_circuit()
        for device in circuit.each_device()
    }
    names.update(
        layout.name.lower()
        for layout, _ in class_pairs
        if isinstance(layout, DeviceClassDiode)
    )
    return names


def _parameter_scope(
    device_class: Any,
    placeholder_excluded: Set[tuple[str, str]],
    deck_narrowed: Set[tuple[str, str]],
    compare_scoped_narrowed: Set[tuple[str, str]],
) -> dict[str, str]:
    scope = {}
    for param in device_class.parameter_definitions():
        key = (device_class.name.lower(), param.name.lower())
        if key in placeholder_excluded:
            reason = PARAMETER_NOT_COMPARED_PLACEHOLDER_VALUE
        elif key in deck_narrowed:
            reason = PARAMETER_NOT_COMPARED_DECK
        elif key in compare_scoped_narrowed:
            reason = PARAMETER_NOT_COMPARED_COMPARE_PARAMETERS
        elif param.is_primary:
            reason = "compared"
        else:
            reason = PARAMETER_NOT_COMPARED_SECONDARY
        scope[param.name] = reason
    return scope


def _coverage_parameters(
    scope_classes: Sequence[Any],
    placeholder_excluded: Set[tuple[str, str]],
    deck_narrowed: Set[tuple[str, str]],
    compare_scoped_narrowed: Set[tuple[str, str]],
) -> tuple[list[str], list[dict[str, Any]]]:
    """What is guaranteed for every one of ``scope_classes``; where their
    configured scopes differ the parameter is not ``compared``, and each
    class's own scope is kept under ``by_layout_class``."""
    scopes = {
        dc.name: _parameter_scope(
            dc, placeholder_excluded, deck_narrowed, compare_scoped_narrowed
        )
        for dc in sorted(scope_classes, key=lambda cls: cls.name)
    }
    compared = []
    not_compared = []
    # Preserve declaration order within each class, independent of pair order.
    names = dict.fromkeys(name for scope in scopes.values() for name in scope)
    for name in names:
        by_layout_class = {
            dc: scope.get(name, "not_declared") for dc, scope in scopes.items()
        }
        reasons = set(by_layout_class.values())
        if len(reasons) > 1:
            not_compared.append(
                {
                    "parameter": name,
                    "reason": "varies_by_layout_class",
                    "by_layout_class": by_layout_class,
                }
            )
        elif "compared" in reasons:
            compared.append(name)
        else:
            not_compared.append({"parameter": name, "reason": reasons.pop()})
    return compared, not_compared


def _geometry_warning_description(
    class_name: str,
    kind: str,
    compared: list[str],
    not_compared: list[dict[str, Any]],
    undisclosed: list[str],
) -> str:
    if kind == "diode":
        varying = any("by_layout_class" in p for p in not_compared)
        if varying:
            scope = (
                "The configured scopes of this device_class_pairs group's layout "
                "classes differ, and KLayout does not guarantee which one applies "
                "(see device_parameter_coverage for the scope of each layout class)."
            )
        elif compared:
            scope = f"Parameters enabled for comparison: {compared}."
        elif len(undisclosed) == len(not_compared):
            scope = "Every parameter is secondary in this comparison scope."
        else:
            scope = "The remaining parameters were separately excluded from this run."
        remedy = (
            "For parameters declared by all members, set options.compare_parameters "
            "for every grouped layout class to compare them"
            if varying
            else "Name them in options.compare_parameters for the participating "
            "layout class to compare them"
        )
        return (
            f"The {undisclosed} parameter(s) of diode class '{class_name}' "
            f"are NOT verified. {scope} "
            f"{remedy} (see docs/cli/lvs.md, 'device.geometry_not_compared')"
        )

    scope = (
        f"The compared parameter(s) were {compared}. "
        if compared
        else "No parameter of this class was compared at all: the remaining "
        "parameter(s) were separately excluded from this run (see the "
        "device.placeholder_value/device.parameter_excluded entries), so the "
        "two sides were paired on topology alone. "
    )
    return (
        f"device class '{class_name}' is a {kind} class, whose "
        f"{undisclosed} parameter(s) KLayout declares *secondary*: kdb.NetlistComparer "
        f"compares primary parameters only, so none of them took part in this compare "
        f"and each is NOT verified -- this {kind}'s geometry could "
        "differ between the two sides by any amount and this run "
        "would still report 'match'. "
        f"{scope}Name them in options.compare_parameters to compare them "
        "(see docs/cli/lvs.md, 'device.geometry_not_compared')"
    )


def _implausible_dimensions(
    netlist: kdb.Netlist, circuits: Iterable[kdb.Circuit], side: str
) -> list[dict[str, Any]]:
    """Flag implausible-scale W/L on individual devices in the original
    hierarchy."""
    # KLayout and the custom MoM reader both expose W/L in micrometres.
    # Cache parameter IDs once per class for large transistor netlists,
    # keyed on the class name: a copied `DeviceClass` (a `Netlist.dup()`
    # clone, the extractor's) reports an indeterminate `id()`, so two
    # classes of one netlist can share one and the later would overwrite
    # the earlier's entry (issue #9470). Names are unique per netlist.
    parameters = {
        dc.name: [
            (p.name, p.id()) for p in dc.parameter_definitions() if p.name in ("W", "L")
        ]
        for dc in netlist.each_device_class()
    }
    if not any(parameters.values()):
        return []
    findings = []
    for circuit in circuits:
        for device in circuit.each_device():
            dc = device.device_class()
            dimensions = {
                name: value
                for name, index in parameters[dc.name]
                if (value := device.parameter(index)) >= _IMPLAUSIBLE_DIMENSION_UM
            }
            if dimensions:
                device_name = device.expanded_name()
                measured = ", ".join(
                    f"{name}={value:g} µm" for name, value in dimensions.items()
                )
                findings.append(
                    _mismatch(
                        CATEGORY_DEVICE_IMPLAUSIBLE_DIMENSIONS,
                        "warning",
                        f"{side} device {circuit.name}/{device_name} ({dc.name}) "
                        f"has {measured}. "
                        "Check SPICE length suffixes (for example, 40U for 40 µm)."
                        + (
                            " A suffixed literal is read as absolute SI (420000u "
                            "is 420000 µm, not 0.42 µm); under reference.form "
                            '"subckt-call" a library written for an ambient \'.option '
                            "scale=1.0u' needs that line in the reference netlist."
                            if side == "reference"
                            else ""
                        ),
                        side,
                        device={
                            "layout": None,
                            "reference": None,
                            side: device_name,
                            "class": dc.name,
                        },
                        details={"circuit": circuit.name, "dimensions_um": dimensions},
                    )
                )
    return findings
