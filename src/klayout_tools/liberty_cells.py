"""Unit-normalised cell model for Liberty (``.lib``) files: the ``Table`` /
``CellData`` records ``klt characterize --compare-to`` compares (issue
#2503), split out of :mod:`klayout_tools.liberty_compare` by #8444.

:func:`load_cells` parses a library with the shared reader
(:mod:`klayout_tools.liberty_parse`) and converts every table and leakage
value to ns / pF / pJ / pW from the library's declared units
(:mod:`klayout_tools.liberty_units`), so two files that declare different
units compare alike. ``liberty_compare`` re-exports the public names here
and remains the import path the comparison's callers use.
"""

from __future__ import annotations

from dataclasses import dataclass

from .liberty_parse import Group, LibertyParseError, parse_liberty
from .liberty_units import Units, library_units

#: Every table field compared per timing arc, in report order.
TIMING_FIELDS = ("cell_rise", "cell_fall", "rise_transition", "fall_transition")
POWER_FIELDS = ("rise_power", "fall_power")


@dataclass
class Table:
    index_1: tuple[float, ...]
    index_2: tuple[float, ...]
    values: tuple[tuple[float, ...], ...]


@dataclass
class CellData:
    name: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    functions: dict[str, str]
    timing: dict[tuple[str, str], dict[str, Table]]
    power: dict[tuple[str, str], dict[str, Table]]
    leakage: list[tuple[str, float]]
    cell_leakage_power: float | None
    notes: list[str]


def load_cells(
    path: str, names: list[str] | tuple[str, ...] | None = None
) -> dict[str, CellData]:
    """Parse ``path`` and return comparable data for each cell in ``names``
    (every cell when ``None``) that the file defines, by name, with every
    table and leakage value converted to ns / pF / pJ / pW from the
    library's declared units. Cells not
    asked for are never interpreted, so a vendor file's sequential cells
    (scalar/1D power tables, ``ff`` groups) cannot fail a combinational
    comparison."""
    return _load(path, names)[0]


def _load(
    path: str, names: list[str] | tuple[str, ...] | None = None
) -> tuple[dict[str, CellData], Units]:
    library = parse_liberty(path)
    try:
        units = library_units(library)
    except ValueError as exc:
        raise LibertyParseError(
            f"'{path}': {exc} -- cannot normalise table units"
        ) from exc
    wanted = set(names) if names is not None else None
    cells = {
        cell.args[0]: _cell_data(cell, path, units)
        for cell in library.children("cell")
        if cell.args and (wanted is None or cell.args[0] in wanted)
    }
    return cells, units


def _cell_data(cell: Group, path: str, units: Units) -> CellData:
    name = cell.args[0]
    inputs: list[str] = []
    outputs: list[str] = []
    functions: dict[str, str] = {}
    timing: dict[tuple[str, str], dict[str, Table]] = {}
    power: dict[tuple[str, str], dict[str, Table]] = {}
    notes: list[str] = []
    for pin in cell.children("pin"):
        if not pin.args:
            continue
        pin_name = pin.args[0]
        direction = pin.attributes.get("direction", "")
        if direction == "input":
            inputs.append(pin_name)
        elif direction == "output":
            outputs.append(pin_name)
        if "function" in pin.attributes:
            functions[pin_name] = pin.attributes["function"]
        _collect_pin_groups(pin, pin_name, timing, power, path, name, units, notes)
    leakage = []
    for group in cell.children("leakage_power"):
        value = group.attributes.get("value")
        if value is None:
            continue
        leakage.append((group.attributes.get("when", ""), float(value) * units.leakage))
    cell_leakage = cell.attributes.get("cell_leakage_power")
    return CellData(
        name=name,
        inputs=tuple(inputs),
        outputs=tuple(outputs),
        functions=functions,
        timing=timing,
        power=power,
        leakage=leakage,
        cell_leakage_power=(
            float(cell_leakage) * units.leakage if cell_leakage is not None else None
        ),
        notes=notes,
    )


def _collect_pin_groups(
    pin: Group,
    pin_name: str,
    timing: dict[tuple[str, str], dict[str, Table]],
    power: dict[tuple[str, str], dict[str, Table]],
    path: str,
    cell: str,
    units: Units,
    notes: list[str],
) -> None:
    """Add every ``timing`` / ``internal_power`` group under ``pin`` to
    ``timing`` / ``power``, keyed by ``(pin_name, related_pin)``, with each
    table read by :func:`_table`. A second group for the same pin pair is
    skipped and recorded in ``notes`` rather than silently chosen."""
    for kind, target, fields in (
        ("timing", timing, TIMING_FIELDS),
        ("internal_power", power, POWER_FIELDS),
    ):
        for group in pin.children(kind):
            related = group.attributes.get("related_pin")
            if related is None:
                continue
            key = (pin_name, related)
            if key in target:
                # A second (typically `when`-qualified) group for the
                # same pin pair: keep the first, and say so rather than
                # silently choosing.
                notes.append(
                    f"{kind} {related}->{pin_name}: more than one group; "
                    "compared the first"
                )
                continue
            tables: dict[str, Table] = {}
            for table_group in group.groups:
                if table_group.kind in fields:
                    tables[table_group.kind] = _table(table_group, path, cell, units)
            target[key] = tables


def _numbers(text: str) -> tuple[float, ...]:
    return tuple(float(item) for item in text.replace(",", " ").split())


def _table(group: Group, path: str, cell: str, units: Units) -> Table:
    try:
        index_1 = _numbers(" ".join(group.complex_attributes.get("index_1", [])))
        index_2 = _numbers(" ".join(group.complex_attributes.get("index_2", [])))
        rows = tuple(
            _numbers(row) for row in group.complex_attributes.get("values", [])
        )
    except ValueError as exc:
        raise LibertyParseError(
            f"'{path}' cell '{cell}' {group.kind}: non-numeric table entry ({exc})"
        ) from exc
    if not index_1 or not index_2 or len(rows) != len(index_1):
        raise LibertyParseError(
            f"'{path}' cell '{cell}' {group.kind}: expected a 2D table with "
            f"index_1/index_2 and one values row per index_1 entry (got "
            f"{len(index_1)} x {len(index_2)} axes, {len(rows)} rows) -- "
            "scalar and 1D tables are not compared"
        )
    for row in rows:
        if len(row) != len(index_2):
            raise LibertyParseError(
                f"'{path}' cell '{cell}' {group.kind}: ragged values row"
            )
    # index_1 is the input slew (time), index_2 the output load
    # (capacitance); values are time for timing tables, energy for power.
    scale = units.energy if group.kind in POWER_FIELDS else units.time
    return Table(
        index_1=tuple(v * units.time for v in index_1),
        index_2=tuple(v * units.capacitance for v in index_2),
        values=tuple(tuple(v * scale for v in row) for row in rows),
    )
