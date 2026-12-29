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

from collections.abc import Iterable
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


def _geometry_warning_scope(
    compared: list[str], secondary: list[str], not_compared: list[dict[str, str]]
) -> str:
    """The sentence in the ``device.geometry_not_compared`` warning that says
    what *this run* compared (issue #12000).

    ``compared`` non-empty names it, so a class narrowed by
    ``options.compare_parameters`` is described as it was compared. An empty
    ``compared`` has two causes and the sentence must name the true one. A
    resistor under ``reference.form: "subckt-call"`` compares nothing because
    its one *primary* parameter was excluded from this run, and that
    exclusion has its own ``mismatches[]`` entry to point at. A diode
    compares nothing because *every* parameter ``kdb.DeviceClassDiode``
    declares is secondary (``secondary`` then covers ``not_compared``
    entirely): no other entry names them, so the warning is their only
    disclosure and must not send the reader looking for one.
    """
    if compared:
        return f"The compared parameter(s) were {compared}. "
    if len(secondary) == len(not_compared):
        return (
            "No parameter of this class was compared at all: every "
            "parameter this class declares is secondary, so the two sides "
            "were paired on topology alone. "
        )
    return (
        "No parameter of this class was compared at all: the remaining "
        "parameter(s) were separately excluded from this run (see the "
        "device.placeholder_value/device.parameter_excluded entries), so the "
        "two sides were paired on topology alone. "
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
