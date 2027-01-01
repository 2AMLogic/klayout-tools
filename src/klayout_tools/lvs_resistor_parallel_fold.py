"""``device.parallel_fold_offset_absorbed``: what a parallel resistor fold
does to the layout deck's width offset (issue #12413).

``klt lvs`` applies a deck resistor row's correction once per surviving
device, after ``options.combine_devices`` folded the netlist
(:mod:`klayout_tools.lvs_resistor_offset`). KLayout folds N identical
parallel resistors of width ``w`` into one device of width ``N * w``, so the
row's ``width_offset_um`` is then applied once at the combined width::

    R_layout = (R_unit / N) * N*w / (N*w + width_offset_um) + head(N*w)

where each primitive modeled on its own carries that offset at its own
width::

    R_unit_model = [R_unit * w / (w + width_offset_um) + head(w)] / N

The two differ by about ``(N - 1) * width_offset_um / (N * w)`` of the body
term, and a reference that states either one compares clean against only
that one. The comparison is left as it is; this module adds the warning
that puts both numbers in the report.

Which primitives a survivor stands for comes from the fold lineage
(:mod:`klayout_tools.lvs_combine_lineage`), so only a fold whose membership
KLayout's own result confirmed is reported, and only when every member sat
on the survivor's nets (a pure parallel group) with the same ``R``, ``L``
and ``W``. Anything else -- a series leg in the group, unequal units, a
circuit whose replay was not verified -- gets no entry rather than a guess.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from .extract_device_corrections import corrected_resistor_r_ohm
from .lvs_combine_origin import reported_key
from .lvs_mismatch import _mismatch
from .lvs_net_identity import _name_or_none

if TYPE_CHECKING:
    from .lvs_combine_lineage import Lineage

#: Issue #12413: `options.combine_devices` folded N>1 identical parallel
#: resistors of a class whose deck row has a nonzero `width_offset_um`, and
#: the post-combine correction applied that offset once at the combined
#: width. Always `severity: "warning"`, `side: "layout"`. See
#: :func:`parallel_fold_offset_absorbed_warnings`.
CATEGORY_DEVICE_PARALLEL_FOLD_OFFSET_ABSORBED = "device.parallel_fold_offset_absorbed"

#: ``details.unit_model_assumption``: ``unit_model_r_ohm`` takes each
#: primitive's ``R`` as it entered the fold to be body-only.
UNIT_MODEL_ASSUMPTION = "unit_r_is_body_only"

#: Two primitives are the same unit when ``R``, ``L`` and ``W`` agree to this.
_IDENTICAL_REL_TOL = 1e-9

_UNIT_PARAMETERS = ("R", "L", "W")


def _connection(device: Any) -> tuple[frozenset[str | None], tuple[str | None, ...]]:
    """How `device` is connected: the unordered pair of nets on its two
    resistor terminals, then the net on every further terminal in order (the
    bulk of a with-bulk class)."""
    names = [
        None if net is None else net.expanded_name()
        for net in (
            device.net_for_terminal(terminal.id())
            for terminal in device.device_class().terminal_definitions()
        )
    ]
    return frozenset(names[:2]), tuple(names[2:])


def _parallel_unit(survivor: Any, members: list[Any]) -> dict[str, float] | None:
    """The ``R``/``L``/``W`` every primitive in `members` shares, or ``None``
    when `survivor` is not a pure parallel fold of identical primitives.

    Pure parallel: each primitive was connected, before the fold, exactly as
    `survivor` is after it -- a primitive that reached those nets through a
    series leg was not. Identical: the three parameters agree. A unit with
    no ``W`` or no ``R`` is left out too: the correction applies no width
    offset without a width, and a zero resistance has nothing to rescale.
    """
    connection = _connection(survivor)
    if None in connection[0] or len(connection[0]) != 2:
        return None
    if any(_connection(member) != connection for member in members):
        return None
    unit = {name: members[0].parameter(name) for name in _UNIT_PARAMETERS}
    for member in members[1:]:
        if not all(
            math.isclose(member.parameter(name), unit[name], rel_tol=_IDENTICAL_REL_TOL)
            for name in _UNIT_PARAMETERS
        ):
            return None
    return unit if unit["R"] > 0 and unit["W"] > 0 else None


def _warning(
    survivor: Any, resistor: Any, unit: dict[str, float], folded: int
) -> dict[str, Any]:
    """The entry for one fold; call after the correction ran, so the
    survivor's ``R`` is the value the compare uses."""
    circuit_name = survivor.circuit().name
    class_name = survivor.device_class().name
    name = _name_or_none(survivor)
    layout_r = survivor.parameter("R")
    combined_w = survivor.parameter("W")
    unit_model_r = corrected_resistor_r_ohm(resistor, unit["R"], unit["W"]) / folded
    percent = (layout_r - unit_model_r) / unit_model_r * 100.0
    return _mismatch(
        CATEGORY_DEVICE_PARALLEL_FOLD_OFFSET_ABSORBED,
        "warning",
        f"options.combine_devices folded {folded} identical parallel "
        f"{class_name} primitives (W = {unit['W']:g} µm each) in circuit "
        f"{circuit_name!r} into one device ({name}) of W = {combined_w:g} µm. "
        "The layout deck's resistor correction was applied once, at the "
        f"combined width (width_offset_um = {resistor.width_offset_um:g} µm), "
        f"giving the final layout R of {layout_r:.12g} ohm this run compared. "
        "The same correction applied to each primitive at its own width, "
        f"with the {folded} results combined in parallel, gives "
        f"{unit_model_r:.12g} ohm: the compared value is {percent:+.3g}% from "
        "that unit model. The unit model assumes each primitive's R entered "
        "the fold body-only (inline extraction, or klt extract "
        "--defer-resistor-fixed-offset). A default-extracted netlist already "
        "has the correction in each written r, so both values then carry it "
        "twice. The verdict is unchanged; a reference stating the resistance "
        "of separately modeled units differs from the compared value by this "
        "amount (see docs/cli/lvs.md, 'device.parallel_fold_offset_absorbed')",
        "layout",
        device={"layout": name, "reference": None, "class": class_name},
        details={
            "circuit": circuit_name,
            "device": name,
            "class": class_name,
            "folded_primitives": folded,
            "unit_w_um": unit["W"],
            "combined_w_um": combined_w,
            "width_offset_um": resistor.width_offset_um,
            "unit_r_ohm": unit["R"],
            "layout_r_ohm": layout_r,
            "unit_model_r_ohm": unit_model_r,
            "unit_model_assumption": UNIT_MODEL_ASSUMPTION,
        },
    )


def parallel_fold_offset_absorbed_warnings(
    pre_combine_netlist: Any, netlist: Any, deck: Any, folds: Lineage
) -> list[dict[str, Any]]:
    """One ``severity: "warning"``
    :data:`CATEGORY_DEVICE_PARALLEL_FOLD_OFFSET_ABSORBED` entry per
    post-combine resistor of `netlist` that `folds` (the layout side's fold
    lineage) records as a fold, that :func:`_parallel_unit` accepts against
    `pre_combine_netlist`, and whose class has a nonzero ``width_offset_um``
    in `deck`.

    Call after the post-combine correction ran. `folds` is empty after a
    symmetric rollback and holds nothing for a class the combine left out,
    so neither produces an entry.
    """
    resistors = {
        resistor.name.lower(): resistor
        for resistor in deck.resistors
        if resistor.width_offset_um
    }
    if not resistors or not folds:
        return []

    warnings: list[dict[str, Any]] = []
    for circuit in netlist.each_circuit():
        pre_circuit = pre_combine_netlist.circuit_by_name(circuit.name)
        primitives: dict[Any, Any] | None = None
        for survivor in circuit.each_device():
            resistor = resistors.get(survivor.device_class().name.lower())
            keys = folds.get(reported_key(survivor))
            if resistor is None or keys is None or pre_circuit is None:
                continue
            if primitives is None:
                primitives = {
                    reported_key(device): device for device in pre_circuit.each_device()
                }
            members = [primitives[key] for key in keys if key in primitives]
            if len(members) != len(keys):
                continue
            unit = _parallel_unit(survivor, members)
            if unit is not None:
                warnings.append(_warning(survivor, resistor, unit, len(members)))
    return warnings
