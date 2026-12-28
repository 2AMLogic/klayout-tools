"""Timing-table checks for ``klt liberty check`` (issue #9384), split out of
:mod:`klayout_tools.liberty_check` to keep that module under the file-size
ratchet.

Every ``values`` group in a library -- a delay, transition or power table in
a ``timing()`` / ``internal_power()`` group, a pin's ``max_capacitance``
table, ... -- is checked the same way: its entries must be finite numbers,
and its rows and columns must fill the shape its indices declare. The
indices come from the table itself where it declares them, else from the
template it names (``lu_table_template`` / ``power_lut_template`` /
``constraint_template`` / ``template``, or the predefined ``scalar``). An
axis that resolves nowhere is a finding only when it is needed: a table
carrying both ``index_1`` and ``index_2`` is fully shaped whether or not its
template exists.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from .liberty_parse import Group, group_label

Findings = list[dict[str, Any]]

#: Group kinds that declare a lookup-table template a ``values`` group cites.
TEMPLATE_KINDS = (
    "lu_table_template",
    "power_lut_template",
    "constraint_template",
    "template",
)

#: Liberty's predefined zero-axis template; a library does not declare it.
PREDEFINED_TEMPLATES = frozenset({"scalar"})

INDEX_KEYS = ("index_1", "index_2", "index_3")

#: The cell-level groups that name a pin.
PIN_KINDS = frozenset({"pin", "bus", "bundle", "pg_pin"})


@dataclass(frozen=True)
class Where:
    """A group's place in the library: its ``/``-joined path and the cell
    and pin that enclose it (``None`` outside any)."""

    label: str
    cell: str | None = None
    pin: str | None = None


@dataclass(frozen=True)
class Context:
    """What a check reports against: the input's path, the library's
    templates by name, and the findings being collected."""

    path: str
    templates: dict[str, Group]
    findings: Findings


def finding(
    code: str, message: str, path: str, where: Where | None = None, **extra: Any
) -> dict[str, Any]:
    """One structured finding: its ``code`` and ``message``, the input
    ``path``, and the cell / pin / group path it belongs to."""
    return {
        "code": code,
        "message": message,
        "path": path,
        "cell": where.cell if where else None,
        "pin": where.pin if where else None,
        "group": where.label if where else None,
        **extra,
    }


def check_tables(
    library: Group, root: str, path: str, findings: Findings
) -> dict[int, dict[str, Any]]:
    """Check every ``index_N`` and every ``values`` group in ``library``.

    Returns the checked tables' summaries keyed by group identity, so the
    report's ``timing()`` entries can cite the tables already checked."""
    templates = {
        g.args[0]: g
        for kind in TEMPLATE_KINDS
        for g in library.children(kind)
        if g.args
    }
    context = Context(path, templates, findings)
    tables: dict[int, dict[str, Any]] = {}
    for group, where in walk(library, Where(root)):
        check_indices(group, where, context)
        if "values" in group.complex_attributes:
            tables[id(group)] = check_table(group, where, context)
    return tables


def walk(group: Group, where: Where) -> Iterator[tuple[Group, Where]]:
    """Every group below ``group`` in document order, with its place."""
    for child in group.groups:
        child_where = _place(child, where)
        yield child, child_where
        yield from walk(child, child_where)


def _place(group: Group, parent: Where) -> Where:
    label = f"{parent.label}/{group_label(group.kind, group.args)}"
    if group.args and group.kind == "cell":
        return Where(label, cell=group.args[0])
    if group.args and group.kind in PIN_KINDS:
        return Where(label, parent.cell, group.args[0])
    return Where(label, parent.cell, parent.pin)


def check_table(group: Group, where: Where, context: Context) -> dict[str, Any]:
    """Check one ``values`` group's entries and shape; return its summary."""
    template_name = group.args[0] if group.args else None
    template = context.templates.get(template_name) if template_name else None
    summary: dict[str, Any] = {
        "name": group_label(group.kind, group.args),
        "template": template_name,
    }
    rows = [numbers(row) for row in group.complex_attributes["values"]]
    check_entries([entry for row in rows for entry in row], "values", where, context)
    summary["value_count"] = sum(len(row) for row in rows)
    axes = table_axes(group, template, template_name, where, context)
    if axes is None:
        summary["dimension"] = summary["shape"] = None
        return summary
    summary["dimension"] = len(axes)
    summary["shape"] = list(expected_shape(axes))
    if not shape_ok(rows, axes):
        message = shape_message(rows, axes, where.label)
        context.findings.append(
            finding("table_shape", message, context.path, where, template=template_name)
        )
    return summary


def check_indices(group: Group, where: Where, context: Context) -> None:
    """Every ``index_N`` a group declares itself is finite and numeric."""
    for name, args in group.complex_attributes.items():
        if name in INDEX_KEYS:
            check_entries(numbers(" ".join(args)), name, where, context)


def check_entries(
    entries: list[str], what: str, where: Where, context: Context
) -> None:
    """Reject the ``entries`` that are not finite numbers, one finding for
    the non-numeric ones and one for the non-finite ones."""
    non_numeric: list[str] = []
    non_finite: list[str] = []
    for entry in entries:
        try:
            value = float(entry)
        except ValueError:
            non_numeric.append(entry)
            continue
        if not math.isfinite(value):
            non_finite.append(entry)
    for code, bad, adjective in (
        ("non_numeric_value", non_numeric, "non-numeric"),
        ("non_finite_value", non_finite, "non-finite"),
    ):
        if bad:
            listed = ", ".join(f"'{entry}'" for entry in bad)
            message = f"{where.label}: {what} has {adjective} entries: {listed}"
            context.findings.append(
                finding(code, message, context.path, where, values=bad)
            )


def numbers(text: str) -> list[str]:
    """The numeric entries of one ``index_N`` / ``values`` argument."""
    return text.replace(",", " ").split()


def table_axes(
    group: Group,
    template: Group | None,
    template_name: str | None,
    where: Where,
    context: Context,
) -> list[int] | None:
    """A table's axis lengths: its own ``index_N`` where declared, else its
    template's. ``None`` and a finding when an axis resolves nowhere -- an
    undefined template only matters when the table does not carry both
    ``index_1`` and ``index_2`` itself."""
    inline = [n for n in (1, 2, 3) if f"index_{n}" in group.complex_attributes]
    if _needs_template(template, template_name, len(inline)):
        if template_name:
            named = (
                f"names template '{template_name}', which the library does not define"
            )
        else:
            named = "names no template"
        message = f"{where.label}: {named}; its shape cannot be checked"
        context.findings.append(
            finding(
                "unresolved_template",
                message,
                context.path,
                where,
                template=template_name,
            )
        )
        return None
    axes = axis_lengths(group, template)
    if not _axes_complete(group, template, axes, template_name):
        message = gap_message(group, template, len(axes), template_name, where.label)
        context.findings.append(
            finding(
                "unresolved_dimension",
                message,
                context.path,
                where,
                template=template_name,
            )
        )
        return None
    return axes


def _needs_template(
    template: Group | None, template_name: str | None, inline: int
) -> bool:
    """Whether the table's shape depends on a template it does not have: one
    it names but the library does not define, or none at all -- unless it
    carries both ``index_1`` and ``index_2`` itself."""
    return template is None and template_name not in PREDEFINED_TEMPLATES and inline < 2


def _axes_complete(
    group: Group, template: Group | None, axes: list[int], template_name: str | None
) -> bool:
    """Whether the resolved axes are the whole set: no ``index_N`` beyond
    them, and at least one -- the predefined ``scalar`` is the only template
    allowed to declare none."""
    gap = any(declares(group, template, key) for key in INDEX_KEYS[len(axes) :])
    return not gap and (bool(axes) or template_name in PREDEFINED_TEMPLATES)


def declares(group: Group, template: Group | None, key: str) -> bool:
    return key in group.complex_attributes or (
        template is not None and key in template.complex_attributes
    )


def axis_lengths(group: Group, template: Group | None) -> list[int]:
    axes: list[int] = []
    for key in INDEX_KEYS:
        holder = group if key in group.complex_attributes else template
        if holder is None or key not in holder.complex_attributes:
            break
        axes.append(len(numbers(" ".join(holder.complex_attributes[key]))))
    return axes


def gap_message(
    group: Group,
    template: Group | None,
    found: int,
    template_name: str | None,
    label: str,
) -> str:
    later = next(
        (key for key in INDEX_KEYS[found:] if declares(group, template, key)), None
    )
    tail = "; its shape cannot be checked"
    if later is None:
        return (
            f"{label}: names template '{template_name}', which declares no index{tail}"
        )
    return f"{label}: declares {later} without index_{found + 1}{tail}"


def expected_shape(axes: list[int]) -> tuple[int, int]:
    """``(rows, columns)`` a ``values`` list over these axis lengths takes
    (a 3-D table stacks ``index_1 x index_2`` rows of ``index_3``)."""
    if not axes:
        return 1, 1
    if len(axes) == 1:
        return axes[0], 1
    return math.prod(axes[:-1]), axes[-1]


def shape_ok(rows: list[list[str]], axes: list[int]) -> bool:
    """Whether ``rows`` fills the expected shape: one row per ``index_1``
    value (the usual quoted form), every value its own row (the unquoted
    form), or -- 1-D only -- one row holding the whole axis."""
    expected_rows, expected_cols = expected_shape(axes)
    widths = {len(row) for row in rows}
    row_form = len(rows) == expected_rows and widths == {expected_cols}
    flat_form = widths == {1} and len(rows) == expected_rows * expected_cols
    one_row = len(axes) == 1 and len(rows) == 1 and widths == set(axes)
    return row_form or flat_form or one_row


def shape_message(rows: list[list[str]], axes: list[int], label: str) -> str:
    expected_rows, expected_cols = expected_shape(axes)
    widths = "/".join(str(width) for width in sorted({len(row) for row in rows})) or "0"
    source = " x ".join(f"index_{n + 1}" for n in range(len(axes))) or "a scalar table"
    return (
        f"{label}: values is {len(rows)} row(s) of width {widths}, expected "
        f"{expected_rows} row(s) of width {expected_cols} ({source})"
    )
