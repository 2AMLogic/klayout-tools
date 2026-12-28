"""Liberty (``.lib``) **write** path: render an NLDM timing model as text
(issue #2502, the emission half of ``klt characterize``).

Nothing in this tree emitted Liberty before this module. ``klt sta``,
``klt synthesize``, and ``klt place-and-route`` all *resolve* a vendor
``.lib`` (``pdk_cells.resolve_liberty_for_cell_library``), and
``native/statime/src/liberty.rs`` *parses* one (its ``Table2D``/``Pin``/
``Cell`` model, consumed by ``nldm.rs``'s bilinear interpolation) -- both
read-only. This module is the counterpart: plain data in (the dataclasses
in :mod:`klayout_tools.liberty_writer_model`), Liberty text out.

**Why the writer is Python and not Rust.** The obvious alternative was to
extend ``native/statime/src/liberty.rs`` with a serialiser beside its
parser, keeping the format's two halves colocated. Three things decided
against it: (1) the data being written originates in Python -- it is
``klt sim``'s own per-corner measurement report, reshaped -- so a Rust
writer would need a new pyo3 entry point plus a full marshalling layer for
tables that exist only on the Python side, and would reuse nothing from the
Rust parser's model (``Table2D`` there is a *parse target*, with no
serialisation code to share); (2) the round-trip acceptance bar --
"the emitted ``.lib`` parses in ``statime``" -- is satisfied identically
either way, since it exercises the *reader*, wherever the writer lives
(see :func:`klayout_tools.characterize.roundtrip_check_cells`); (3) keeping it
here means the emission path has no Rust toolchain dependency at all, so
``klt characterize`` degrades to "emitted, round-trip not verified" rather
than "cannot emit" on a machine with no built extension.

Scope: exactly the NLDM subset ``klt characterize`` emits -- library-level
units, thresholds and operating conditions, lookup table templates, and
per-cell leakage power. Pins carry direction, capacitance (including the
rise/fall split), output function, and internal power. Timing groups cover
combinational and clock-to-output delays, forced async ``preset``/``clear``
arcs, and setup/hold and recovery/removal constraints. A sequential cell
carries one ``ff``/``latch`` state group (issue #11269). Bus and bundle
pins, ``when``-qualified timing arcs, and hidden input-pin power are outside
this subset.

Every number is rendered through :func:`format_number` (``%.<n>g``, default
6 significant digits) rather than ``repr``/``str``: a fixed-precision
``%g`` conversion is deterministic across hosts and libms, which
``docs/json-contract.md``'s "Pinned derived artifacts" rule cares about for
anything a caller may commit.
"""

from __future__ import annotations

from collections.abc import Callable

from .liberty_writer_model import (
    DEFAULT_PRECISION,
    DIRECTIONS,
    STATE_KINDS,
    TIMING_SENSES,
    Cell,
    ConstraintArc,
    InternalPower,
    LeakagePower,
    LibertyWriteError,
    Library,
    OperatingConditions,
    Pin,
    StateGroup,
    Table2D,
    Thresholds,
    TimingArc,
    format_number,
)

__all__ = [
    "Cell",
    "ConstraintArc",
    "DEFAULT_PRECISION",
    "DIRECTIONS",
    "InternalPower",
    "LeakagePower",
    "LibertyWriteError",
    "Library",
    "OperatingConditions",
    "Pin",
    "STATE_KINDS",
    "StateGroup",
    "TIMING_SENSES",
    "Table2D",
    "Thresholds",
    "TimingArc",
    "constraint_template_lines",
    "format_number",
    "render_arc",
    "render_constraint",
    "render_library",
    "render_pin_capacitance",
    "render_state_group",
]


def render_library(library: Library, *, precision: int = DEFAULT_PRECISION) -> str:
    """Render ``library`` as Liberty text (with a trailing newline).

    Validates first and raises :class:`LibertyWriteError` on any malformed
    input -- see that class for why this is not best-effort.
    """
    if not library.cells:
        raise LibertyWriteError("a Liberty library needs at least one cell")

    lines: list[str] = []
    if library.comment is not None:
        lines.append("/*")
        for comment_line in library.comment.splitlines():
            lines.append(f" * {comment_line}" if comment_line else " *")
        lines.append(" */")
    lines.append(f"library ({library.name}) {{")
    lines.extend(_render_header(library, precision))
    for cell in library.cells:
        lines.extend(_render_cell(cell, library, precision))
    lines.append("}")
    return "\n".join(lines) + "\n"


def _render_header(library: Library, precision: int) -> list[str]:
    conditions = library.operating_conditions
    cap_scale, cap_unit = library.capacitive_load_unit
    thresholds = library.thresholds
    number = _numberer(precision)

    lines = [
        "  delay_model : table_lookup;",
        f'  time_unit : "{library.time_unit}";',
        f'  voltage_unit : "{library.voltage_unit}";',
        f'  current_unit : "{library.current_unit}";',
        f'  leakage_power_unit : "{library.leakage_power_unit}";',
        f'  pulling_resistance_unit : "{library.pulling_resistance_unit}";',
        f"  capacitive_load_unit ({number(cap_scale)}, {cap_unit});",
        f"  nom_process : {number(conditions.process)};",
        f"  nom_temperature : {number(conditions.temperature_c)};",
        f"  nom_voltage : {number(conditions.voltage_v)};",
    ]
    if library.comment is not None:
        # Liberty's own `comment` attribute, in addition to the C-style
        # banner above: a reader that keeps attributes but drops comments
        # (the common case) still carries the provenance line.
        first_line = library.comment.splitlines()[0]
        lines.append(f'  comment : "{_escape(first_line)}";')
    for name, value in (
        ("input_threshold_pct_rise", thresholds.input_threshold_pct_rise),
        ("input_threshold_pct_fall", thresholds.input_threshold_pct_fall),
        ("output_threshold_pct_rise", thresholds.output_threshold_pct_rise),
        ("output_threshold_pct_fall", thresholds.output_threshold_pct_fall),
        ("slew_lower_threshold_pct_rise", thresholds.slew_lower_threshold_pct_rise),
        ("slew_lower_threshold_pct_fall", thresholds.slew_lower_threshold_pct_fall),
        ("slew_upper_threshold_pct_rise", thresholds.slew_upper_threshold_pct_rise),
        ("slew_upper_threshold_pct_fall", thresholds.slew_upper_threshold_pct_fall),
        ("slew_derate_from_library", thresholds.slew_derate_from_library),
    ):
        lines.append(f"  {name} : {number(value)};")

    lines.append(f"  operating_conditions ({conditions.name}) {{")
    lines.append(f"    process : {number(conditions.process)};")
    lines.append(f"    temperature : {number(conditions.temperature_c)};")
    lines.append(f"    voltage : {number(conditions.voltage_v)};")
    lines.append("  }")
    lines.append(f'  default_operating_conditions : "{conditions.name}";')

    template = _first_table(library)
    # The header's `lu_table_template` and `default_max_transition` are
    # derived from this table's axes, *before* `render_arc` gets to validate
    # anything -- so validate it here too. Without this an empty `index_1`
    # reaches `max()` as a bare `ValueError` instead of the named
    # `LibertyWriteError` every other malformed-table path raises.
    template.validate(f"library '{library.name}' lu_table_template source")
    lines.append(f"  lu_table_template ({library.template_name}) {{")
    lines.append("    variable_1 : input_net_transition;")
    lines.append("    variable_2 : total_output_net_capacitance;")
    lines.append(f'    index_1 ("{_index_text(template.index_1, number)}");')
    lines.append(f'    index_2 ("{_index_text(template.index_2, number)}");')
    lines.append("  }")
    lines.append(f"  default_max_transition : {number(max(template.index_1))};")
    power_template = _first_power_table(library)
    if power_template is not None:
        power_template.validate(f"library '{library.name}' power_lut_template source")
        lines.append(f"  power_lut_template ({library.power_template_name}) {{")
        lines.append("    variable_1 : input_transition_time;")
        lines.append("    variable_2 : total_output_net_capacitance;")
        lines.append(f'    index_1 ("{_index_text(power_template.index_1, number)}");')
        lines.append(f'    index_2 ("{_index_text(power_template.index_2, number)}");')
        lines.append("  }")
    lines.extend(constraint_template_lines(library, number))
    return lines


def constraint_template_lines(
    library: Library, number: Callable[[float], str]
) -> list[str]:
    """Derive the ``lu_table_template`` from the first constraint table.
    A library without constraint tables needs no constraint template."""
    template = None
    for cell in library.cells:
        for pin in cell.pins:
            for arc in pin.constraints:
                template = template or arc.rise_constraint or arc.fall_constraint
    if template is None:
        return []
    template.validate(f"library '{library.name}' constraint template source")
    return [
        f"  lu_table_template ({library.constraint_template_name}) {{",
        "    variable_1 : constrained_pin_transition;",
        "    variable_2 : related_pin_transition;",
        f'    index_1 ("{_index_text(template.index_1, number)}");',
        f'    index_2 ("{_index_text(template.index_2, number)}");',
        "  }",
    ]


def _render_cell(cell: Cell, library: Library, precision: int) -> list[str]:
    number = _numberer(precision)
    lines = [f"  cell ({cell.name}) {{"]
    if cell.area is not None:
        lines.append(f"    area : {number(cell.area)};")
    if cell.footprint is not None:
        lines.append(f'    cell_footprint : "{_escape(cell.footprint)}";')
    if cell.cell_leakage_power is not None:
        lines.append(f"    cell_leakage_power : {number(cell.cell_leakage_power)};")
    for leakage in cell.leakage_power:
        lines.append("    leakage_power () {")
        lines.append(f"      value : {number(leakage.value)};")
        lines.append(f'      when : "{_escape(leakage.when)}";')
        lines.append("    }")
    if cell.state is not None:
        lines.extend(render_state_group(cell.state, cell))
    for pin in cell.pins:
        lines.extend(_render_pin(pin, cell, library, number))
    lines.append("  }")
    return lines


#: Each state-group kind's attributes, the kind's own pair first -- it is
#: what makes the group a flop or a latch at all -- then the optional
#: conditions on the state.
_STATE_ATTRIBUTES = {
    "ff": ("clocked_on", "next_state", "clear", "preset"),
    "latch": ("enable", "data_in"),
}


def render_state_group(group: StateGroup, cell: Cell) -> list[str]:
    """One ``ff (IQ, IQN)`` or ``latch (IQ, IQN)`` group on a sequential cell.

    ``clear``/``preset`` are optional; the kind's own pair of attributes is
    not, and a group without it is an error rather than a syntactically valid
    group that describes nothing.
    """
    if group.kind not in STATE_KINDS:
        raise LibertyWriteError(
            f"cell '{cell.name}': unknown state group kind {group.kind!r} "
            f"(expected one of {', '.join(STATE_KINDS)})"
        )
    attributes = _STATE_ATTRIBUTES[group.kind]
    if any(getattr(group, name) is None for name in attributes[:2]):
        raise LibertyWriteError(
            f"cell '{cell.name}': a {group.kind} group needs both "
            f"{' and '.join(attributes[:2])}"
        )
    lines = [f"    {group.kind} (IQ, IQN) {{"]
    for name in attributes:
        value = getattr(group, name)
        if value is not None:
            lines.append(f'      {name} : "{_escape(value)}";')
    lines.append("    }")
    return lines


def _render_pin(
    pin: Pin, cell: Cell, library: Library, number: Callable[[float], str]
) -> list[str]:
    if pin.direction not in DIRECTIONS:
        raise LibertyWriteError(
            f"cell '{cell.name}' pin '{pin.name}': unknown direction "
            f"{pin.direction!r} (expected one of {', '.join(DIRECTIONS)})"
        )
    lines = [f"    pin ({pin.name}) {{", f'      direction : "{pin.direction}";']
    if pin.function is not None:
        lines.append(f'      function : "{_escape(pin.function)}";')
    lines.extend(render_pin_capacitance(pin, cell, number))
    for arc in pin.arcs:
        lines.extend(render_arc(arc, cell, pin, library.template_name, number))
    for power in pin.internal_power:
        lines.extend(_render_internal_power(power, cell, pin, library, number))
    for constraint in pin.constraints:
        lines.extend(
            render_constraint(
                constraint, cell, pin, library.constraint_template_name, number
            )
        )
    lines.append("    }")
    return lines


def render_pin_capacitance(
    pin: Pin, cell: Cell, number: Callable[[float], str]
) -> list[str]:
    """The pin's ``capacitance`` attributes, in the order a vendor library
    writes them (bare, then the rise/fall split, then ``max_capacitance``).

    The split must be whole or absent: ``native/statime``'s reader resolves
    ``(Some(rise), Some(fall), _)`` to their mean *before* it looks at the
    bare attribute, so emitting a lone half would have it read as the whole
    pin capacitance.
    """
    if (pin.rise_capacitance_pf is None) != (pin.fall_capacitance_pf is None):
        raise LibertyWriteError(
            f"cell '{cell.name}' pin '{pin.name}': rise_capacitance and "
            "fall_capacitance must be emitted as a pair -- a reader that "
            "prefers the split (native/statime's does) averages the two, "
            "so a lone half would be read as the whole"
        )
    lines = []
    for attribute, value in (
        ("capacitance", pin.capacitance_pf),
        ("rise_capacitance", pin.rise_capacitance_pf),
        ("fall_capacitance", pin.fall_capacitance_pf),
        ("max_capacitance", pin.max_capacitance_pf),
    ):
        if value is not None:
            lines.append(f"      {attribute} : {number(value)};")
    return lines


def render_constraint(
    arc: ConstraintArc,
    cell: Cell,
    pin: Pin,
    template_name: str,
    number: Callable[[float], str],
) -> list[str]:
    lines = ["      timing () {"]
    lines.append(f'        related_pin : "{arc.related_pin}";')
    lines.append(f"        timing_type : {arc.timing_type};")
    emitted = 0
    for group, table in (
        ("rise_constraint", arc.rise_constraint),
        ("fall_constraint", arc.fall_constraint),
    ):
        if table is None:
            continue
        table.validate(
            f"cell '{cell.name}' pin '{pin.name}' {arc.timing_type} "
            f"from '{arc.related_pin}' {group}"
        )
        lines.extend(_render_table(group, table, template_name, number))
        emitted += 1
    if not emitted:
        raise LibertyWriteError(
            f"cell '{cell.name}' pin '{pin.name}' {arc.timing_type} from "
            f"'{arc.related_pin}': a constraint arc needs at least one table"
        )
    lines.append("      }")
    return lines


def render_arc(
    arc: TimingArc,
    cell: Cell,
    pin: Pin,
    template_name: str,
    number: Callable[[float], str],
) -> list[str]:
    """One output-pin ``timing()`` group.

    A forced (async ``preset``/``clear``) arc carries only the direction it
    drives the output in, so a ``None`` table is skipped rather than
    fabricated -- but an arc with no table at all is an error, not an empty
    group (issue #5520).
    """
    if arc.timing_sense not in TIMING_SENSES:
        raise LibertyWriteError(
            f"cell '{cell.name}' pin '{pin.name}' arc from "
            f"'{arc.related_pin}': unknown timing_sense {arc.timing_sense!r} "
            f"(expected one of {', '.join(TIMING_SENSES)})"
        )
    lines = ["      timing () {"]
    lines.append(f'        related_pin : "{arc.related_pin}";')
    lines.append(f"        timing_sense : {arc.timing_sense};")
    lines.append(f"        timing_type : {arc.timing_type};")
    emitted = 0
    for group, table in (
        ("cell_rise", arc.cell_rise),
        ("rise_transition", arc.rise_transition),
        ("cell_fall", arc.cell_fall),
        ("fall_transition", arc.fall_transition),
    ):
        if table is None:
            continue
        where = (
            f"cell '{cell.name}' pin '{pin.name}' arc from '{arc.related_pin}' {group}"
        )
        table.validate(where)
        lines.extend(_render_table(group, table, template_name, number))
        emitted += 1
    if not emitted:
        raise LibertyWriteError(
            f"cell '{cell.name}' pin '{pin.name}' {arc.timing_type} arc from "
            f"'{arc.related_pin}': a timing arc needs at least one table"
        )
    lines.append("      }")
    return lines


def _render_internal_power(
    power: InternalPower,
    cell: Cell,
    pin: Pin,
    library: Library,
    number: Callable[[float], str],
) -> list[str]:
    lines = ["      internal_power () {"]
    lines.append(f'        related_pin : "{power.related_pin}";')
    for group, table in (
        ("rise_power", power.rise_power),
        ("fall_power", power.fall_power),
    ):
        where = (
            f"cell '{cell.name}' pin '{pin.name}' internal_power from "
            f"'{power.related_pin}' {group}"
        )
        table.validate(where)
        lines.extend(_render_table(group, table, library.power_template_name, number))
    lines.append("      }")
    return lines


def _render_table(
    group: str,
    table: Table2D,
    template_name: str,
    number: Callable[[float], str],
) -> list[str]:
    lines = [f"        {group} ({template_name}) {{"]
    lines.append(f'          index_1 ("{_index_text(table.index_1, number)}");')
    lines.append(f'          index_2 ("{_index_text(table.index_2, number)}");')
    lines.append("          values ( \\")
    rendered = [
        '            "' + ", ".join(number(value) for value in row) + '"'
        for row in table.values
    ]
    for offset, row_text in enumerate(rendered):
        suffix = ", \\" if offset + 1 < len(rendered) else " \\"
        lines.append(row_text + suffix)
    lines.append("          );")
    lines.append("        }")
    return lines


def _index_text(axis: tuple[float, ...], number: Callable[[float], str]) -> str:
    return ", ".join(number(value) for value in axis)


def _numberer(precision: int) -> Callable[[float], str]:
    def number(value: float) -> str:
        return format_number(value, precision=precision)

    return number


def _first_table(library: Library) -> Table2D:
    for cell in library.cells:
        for pin in cell.pins:
            for arc in pin.arcs:
                for table in (
                    arc.cell_rise,
                    arc.cell_fall,
                    arc.rise_transition,
                    arc.fall_transition,
                ):
                    if table is not None:
                        return table
    raise LibertyWriteError(
        "a Liberty NLDM library needs at least one timing arc to derive its "
        "lu_table_template axes from"
    )


def _first_power_table(library: Library) -> Table2D | None:
    for cell in library.cells:
        for pin in cell.pins:
            for power in pin.internal_power:
                return power.rise_power
    return None


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')
