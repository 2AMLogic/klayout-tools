"""NLDM data model, table validation and numeric formatting for Liberty output."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

#: Significant digits every rendered number carries. Matches the precision
#: IHP's own ``sg13g2_stdcell`` ``.lib`` views use for table values, and is
#: well inside double precision for the picosecond-scale delays this writer
#: emits.
DEFAULT_PRECISION = 6

#: Recognised ``timing_sense`` values -- the three
#: ``native/statime/src/liberty.rs``'s ``parse_timing_sense`` distinguishes.
TIMING_SENSES = ("positive_unate", "negative_unate", "non_unate")

#: Recognised ``direction`` values for a :class:`Pin`. ``inout`` is accepted
#: for completeness (the reader models it) but ``klt characterize`` never
#: emits one in this increment.
DIRECTIONS = ("input", "output", "inout")

#: Recognised ``kind`` values of a :class:`StateGroup` -- Liberty's two
#: sequential ``cell()`` groups. An ``ff`` names its clock ``clocked_on`` and
#: its next state ``next_state``; a ``latch`` names them ``enable`` and
#: ``data_in``.
STATE_KINDS = ("ff", "latch")


class LibertyWriteError(Exception):
    """Raised when the data cannot be rendered as a well-formed Liberty file.
    Examples include a non-finite table value, a table whose ``values`` shape
    disagrees with its indices, an unknown ``timing_sense`` or ``direction``,
    and an empty index axis.

    This is deliberately a hard error rather than a best-effort render: a
    ``.lib`` with a ragged ``values`` block parses structurally (the reader
    is a generic group/attribute parser) and then silently interpolates
    against the wrong grid, which is far worse than refusing to write it.
    """


def format_number(value: float, *, precision: int = DEFAULT_PRECISION) -> str:
    """Render ``value`` as a Liberty numeric literal.

    Uses ``%.<precision>g``, which is deterministic for a given double on
    every conforming host (no ``pow``/``exp`` in the conversion path), and
    normalises the two textual forms that are legal C but awkward in
    Liberty: a bare ``-0`` becomes ``0``, and an exponent keeps its ``e``
    lowercase. Raises :class:`LibertyWriteError` for a non-finite value --
    ``nan``/``inf`` would render as an identifier the reader's number parser
    silently drops, turning a failed measurement into a *missing* table
    entry rather than a visible error.
    """
    if not math.isfinite(value):
        raise LibertyWriteError(
            f"cannot render non-finite Liberty value {value!r} -- a failed or "
            "unextractable measurement must be reported as an error, never "
            "written into a lookup table"
        )
    text = f"{float(value):.{precision}g}"
    if text in ("-0", "-0.0"):
        return "0"
    return text


@dataclass(frozen=True)
class Table2D:
    """One NLDM 2D lookup table.

    ``index_1`` is the input net transition axis in the library's time unit,
    ``index_2`` the total output net capacitance axis in its capacitance
    unit, and ``values`` is row-major over ``index_1`` (one row per
    ``index_1`` entry, one column per ``index_2`` entry) -- the same
    orientation ``native/statime/src/liberty.rs``'s ``Table2D`` reads and
    ``nldm.rs`` interpolates over.
    """

    index_1: tuple[float, ...]
    index_2: tuple[float, ...]
    values: tuple[tuple[float, ...], ...]

    def validate(self, where: str) -> None:
        """Raise :class:`LibertyWriteError` unless this table's ``values``
        block is a full ``len(index_1) x len(index_2)`` rectangle."""
        if not self.index_1 or not self.index_2:
            raise LibertyWriteError(
                f"{where}: an NLDM table needs a non-empty index_1 and index_2 axis"
            )
        if len(self.values) != len(self.index_1):
            raise LibertyWriteError(
                f"{where}: table has {len(self.values)} value rows but "
                f"{len(self.index_1)} index_1 entries"
            )
        for row_index, row in enumerate(self.values):
            if len(row) != len(self.index_2):
                raise LibertyWriteError(
                    f"{where}: value row {row_index} has {len(row)} entries "
                    f"but index_2 declares {len(self.index_2)}"
                )


@dataclass(frozen=True)
class TimingArc:
    """One ``timing()`` group on an output pin.

    A combinational or clock-to-output arc carries all four tables. A
    **forced** arc -- an async ``preset``/``clear`` pin driving the output to
    a level and holding it there (issue #5520) -- has only one direction to
    measure, so the opposite pair is ``None``: absent because it was not
    measured, never fabricated. At least one table must be present.
    """

    related_pin: str
    timing_sense: str
    cell_rise: Table2D | None
    cell_fall: Table2D | None
    rise_transition: Table2D | None
    fall_transition: Table2D | None
    timing_type: str = "combinational"


@dataclass(frozen=True)
class ConstraintArc:
    """One setup/hold or recovery/removal ``timing()`` constraint group.

    The ``timing_type`` suffix names the related clock edge. The axes are the
    constrained pin transition (``index_1``) and related clock pin transition
    (``index_2``), both in the library's time unit. At least one table must be
    present. An uncharacterized edge has value ``None``.
    """

    related_pin: str
    timing_type: str
    rise_constraint: Table2D | None = None
    fall_constraint: Table2D | None = None


@dataclass(frozen=True)
class InternalPower:
    """One ``internal_power()`` group on an output pin: the internal
    (non-load) switching energy per output edge, in the library's energy
    unit (``voltage_unit**2 * capacitive_load_unit`` -- pJ for 1 V / 1 pF),
    over the same ``input_net_transition`` x ``total_output_net_capacitance``
    axes as the timing tables."""

    related_pin: str
    rise_power: Table2D
    fall_power: Table2D


@dataclass(frozen=True)
class LeakagePower:
    """One ``leakage_power()`` group: the static power of one input state,
    in the library's ``leakage_power_unit``."""

    when: str
    value: float


@dataclass(frozen=True)
class Pin:
    """One ``pin()`` group.

    ``capacitance_pf`` renders the bare ``capacitance`` attribute;
    ``rise_capacitance_pf``/``fall_capacitance_pf`` render the per-edge
    split beside it (issue #2512), which is the shape IHP's own
    ``sg13g2_stdcell`` uses and whose mean is exactly its ``capacitance``.

    **The split wins where both are present**:
    ``native/statime/src/liberty.rs``'s ``parse_pin`` resolves
    ``(Some(rise), Some(fall), _) => (rise + fall) / 2`` *before* it looks at
    the bare attribute. So a caller-supplied scalar override must be emitted
    on its own -- pairing it with a measured split would silently discard the
    override. :mod:`klayout_tools.characterize` enforces exactly that.
    """

    name: str
    direction: str
    capacitance_pf: float | None = None
    function: str | None = None
    max_capacitance_pf: float | None = None
    rise_capacitance_pf: float | None = None
    fall_capacitance_pf: float | None = None
    arcs: tuple[TimingArc, ...] = ()
    internal_power: tuple[InternalPower, ...] = ()
    constraints: tuple[ConstraintArc, ...] = ()


@dataclass(frozen=True)
class StateGroup:
    """One ``ff (IQ, IQN)`` or ``latch (IQ, IQN)`` group: how a sequential
    cell's stored state is written, read and forced (issue #11269).

    ``IQ`` is the state and ``IQN`` its complement; an output pin whose
    :attr:`Pin.function` names one of them is that state (or its complement).
    An ``ff`` requires the ``clocked_on``/``next_state`` pair and a ``latch``
    the ``enable``/``data_in`` pair; the rest are optional. Every value is a
    Liberty boolean expression over the cell's input pins, in the strict
    sense: a condition holds while the expression is true, so an active-low
    pin appears negated (``"!CLK"``, ``"!R"``).
    """

    kind: str
    clocked_on: str | None = None
    next_state: str | None = None
    enable: str | None = None
    data_in: str | None = None
    clear: str | None = None
    preset: str | None = None


@dataclass(frozen=True)
class Cell:
    """One ``cell()`` group."""

    name: str
    pins: tuple[Pin, ...]
    #: The cell's ``area``, a plain number in square micrometres -- the unit
    #: ``klt liberty check --check-area`` compares a LEF ``MACRO``'s ``SIZE``
    #: (width x height) against. ``None`` omits the attribute.
    area: float | None = None
    #: ``cell_footprint``: a string identifying the cell's physical layout
    #: (its source layout cell or generator). ``None`` omits the attribute.
    footprint: str | None = None
    #: ``cell_leakage_power`` in the library's ``leakage_power_unit``;
    #: omitted from the file when ``None`` (never fabricated as ``0``).
    cell_leakage_power: float | None = None
    leakage_power: tuple[LeakagePower, ...] = ()
    #: The ``ff``/``latch`` state group of a sequential cell; ``None`` for a
    #: combinational cell (and for one whose state cannot be described).
    state: StateGroup | None = None


@dataclass(frozen=True)
class Thresholds:
    """The library-level measurement thresholds every table in the file was
    characterised against.

    Defaults are IHP ``sg13g2_stdcell``'s own (50% delay thresholds, 20/80%
    slew thresholds, no slew derate) -- which are also the most common
    open-PDK convention -- so a caller that does not care gets a file whose
    numbers mean what a reader assumes they mean.
    """

    input_threshold_pct_rise: float = 50.0
    input_threshold_pct_fall: float = 50.0
    output_threshold_pct_rise: float = 50.0
    output_threshold_pct_fall: float = 50.0
    slew_lower_threshold_pct_rise: float = 20.0
    slew_lower_threshold_pct_fall: float = 20.0
    slew_upper_threshold_pct_rise: float = 80.0
    slew_upper_threshold_pct_fall: float = 80.0
    slew_derate_from_library: float = 1.0


@dataclass(frozen=True)
class OperatingConditions:
    """The single PVT point the file's tables describe."""

    name: str
    process: float
    temperature_c: float
    voltage_v: float


@dataclass(frozen=True)
class Library:
    """A whole ``.lib`` file's worth of data.

    ``time_unit``/``capacitive_load_unit`` are rendered verbatim into the
    library header, so every :class:`Table2D` in ``cells`` must already be
    expressed in those units -- this module converts nothing.
    """

    name: str
    operating_conditions: OperatingConditions
    cells: tuple[Cell, ...]
    thresholds: Thresholds = field(default_factory=Thresholds)
    time_unit: str = "1ns"
    capacitive_load_unit: tuple[float, str] = (1.0, "pf")
    voltage_unit: str = "1V"
    current_unit: str = "1uA"
    leakage_power_unit: str = "1pW"
    pulling_resistance_unit: str = "1kohm"
    comment: str | None = None
    #: Name of the single ``lu_table_template`` every table references. The
    #: template is emitted from the first table's own axes; Liberty requires
    #: a table group to name *a* template even when it restates its own
    #: ``index_1``/``index_2`` (which this writer always does, so a reader
    #: that ignores templates -- ``statime``'s does -- is unaffected).
    template_name: str = "klt_char_template"
    #: Name of the ``power_lut_template`` every ``rise_power``/``fall_power``
    #: table references. Emitted only when some pin carries an
    #: ``internal_power`` group.
    power_template_name: str = "klt_char_power_template"
    #: Name of the shared lookup template for sequential constraint tables.
    constraint_template_name: str = "klt_char_constraint_template"
