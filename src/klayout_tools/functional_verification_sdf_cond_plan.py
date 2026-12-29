"""The planning half of the conditional-path wrapper (issue #11246): the
wrapper module one SDF ``CELL`` would become, or the reason none can be
exact.

:func:`_plan` reads the cell model (:mod:`functional_verification_sdf_cond_model`)
against the cell's twinless ``COND`` entries
(:mod:`functional_verification_sdf_cond_entries`) and raises
:class:`_Uncovered` for every shape the wrapper does not cover exactly:
an instance that more than one ``CELL`` names (retyping it would leave the
other blocks' ``CELLTYPE`` naming a module it no longer is), an instance
whose ``INSTANCE`` is neither a plain identifier nor one escaped one (a
hierarchical path), a ``CELL`` with
an unconditional ``IOPATH`` or another entry form beside the conditional
ones, a ``CELLTYPE`` the sources do not declare once as a module of scalar
``input``/``output`` ports with a readable ``specify`` block, an arc the
model does not declare or declares unconditionally, a model path that is
``ifnone``, edge-sensitive or carries a delay of its own, a model ``if``
condition with no equivalent ``COND`` entry (that state would run at the
model's own delay) or a ``COND`` entry with no model path, and an entry
whose ports or operands are outside the forms the wrapper writes.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from .functional_verification_sdf import _VERILOG_SIMPLE_IDENT_RE
from .functional_verification_sdf_cond_entries import _Cell, _Entry
from .functional_verification_sdf_cond_model import (
    _ConditionError,
    _Port,
    equivalent,
    model_paths,
    module_chunk,
    module_ports,
    parse_condition,
    render,
    zero_delay,
)
from .functional_verification_sdf_rename import _sdf_escaped_identifier

#: The one instance inside a wrapper: the unmodified cell model.
INNER_INSTANCE = "klt_cond_inner"
WRAPPER_PREFIX = "klt_cond_wrap_"


def _module_declarations(module: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w$])module\s+{re.escape(module)}(?![\w$])")


class _Model(NamedTuple):
    """What the sources say about one cell type, read once per run."""

    declared: int
    chunks: int
    ports: list[_Port] | None
    paths: list | None


class _Plan(NamedTuple):
    """A wrappable cell: its wrapper module's name, port declarations,
    ``specify`` lines and the ``arcs`` its report entry lists."""

    cell: _Cell
    wrapper: str
    ports: list[_Port]
    paths: list[str]
    arcs: list[dict[str, Any]]
    #: ``(timeunit, timeprecision)``, filled in once the operands are known.
    precision: tuple[str, str] = ("", "")


class _Uncovered(Exception):
    """Why an instance cannot be wrapped exactly; the refusal stands for it."""


def _read_model(celltype: str, stripped: list[str]) -> _Model:
    declared = sum(
        len(_module_declarations(celltype).findall(text)) for text in stripped
    )
    chunks = [chunk for text in stripped if (chunk := module_chunk(text, celltype))]
    if declared != 1 or len(chunks) != 1:
        return _Model(declared, len(chunks), None, None)
    return _Model(declared, 1, module_ports(chunks[0]), model_paths(chunks[0]))


def _module_suffix(instance: str) -> str:
    """The instance's name as a module-name suffix: the identifier itself,
    or -- for an escaped SDF spelling -- the Verilog name it spells, with
    every character outside a simple identifier replaced by ``_`` (so
    ``u_blk\\/_1_`` names ``klt_cond_wrap_<cell>_u_blk__1_``)."""
    name = re.sub(r"\\(.)", r"\1", instance)
    return re.sub(r"[^A-Za-z0-9_$]", "_", name)


def _check_cell(cell: _Cell, divider: str) -> None:
    """Raise :class:`_Uncovered` unless the SDF side of ``cell`` is a form the
    wrapper covers, whatever its model says. An ``INSTANCE`` may be one
    escaped identifier under ``divider`` -- the shape a flattened netlist
    gives a leaf cell, which Icarus resolves like a plain name (issue
    #11653) -- but never a hierarchical path."""
    if not (
        _VERILOG_SIMPLE_IDENT_RE.fullmatch(cell.instance)
        or _sdf_escaped_identifier(cell.instance, divider)
    ):
        raise _Uncovered(f"its INSTANCE {cell.instance!r} is not a plain identifier")
    if not _VERILOG_SIMPLE_IDENT_RE.fullmatch(cell.celltype):
        raise _Uncovered(f"its CELLTYPE {cell.celltype!r} is not a plain identifier")
    if cell.blocks > 1:
        raise _Uncovered(
            f"{cell.blocks} CELL blocks name this instance, and the wrapper "
            "carries the delays of one block only"
        )
    if cell.bare:
        raise _Uncovered(
            "its CELL also holds an unconditional IOPATH with delay operands"
        )
    if not cell.clean:
        raise _Uncovered(
            "its CELL holds an entry the wrapper does not carry (CONDELSE, "
            "INCREMENT or a non-IOPATH delay entry)"
        )


def _plan(
    cell: _Cell,
    stripped: list[str],
    declared: set[str],
    models: dict[str, _Model],
    divider: str,
) -> _Plan:
    """The wrapper for ``cell``; raises :class:`_Uncovered` for every shape
    the wrapper does not cover exactly."""
    _check_cell(cell, divider)
    model = models.get(cell.celltype) or models.setdefault(
        cell.celltype, _read_model(cell.celltype, stripped)
    )
    if model.declared != 1 or model.chunks != 1:
        raise _Uncovered(
            f"request.sources declares module {cell.celltype!r} "
            f"{model.declared} times, not once"
        )
    ports, paths = model.ports, model.paths
    if ports is None:
        raise _Uncovered(
            f"the ports of module {cell.celltype!r} are not all scalar inputs "
            "and outputs with plain names"
        )
    if paths is None:
        raise _Uncovered(
            f"the specify block of module {cell.celltype!r} has a path "
            "statement the wrapper cannot read"
        )
    wrapper = WRAPPER_PREFIX + cell.celltype + "_" + _module_suffix(cell.instance)
    if wrapper in declared or INNER_INSTANCE in {port.name for port in ports}:
        raise _Uncovered(f"the wrapper module name {wrapper!r} is already taken")
    inputs = {port.name for port in ports if port.direction == "input"}
    lines: list[str] = []
    arcs: list[dict[str, Any]] = []
    for source, target in dict.fromkeys((e.source, e.target) for e in cell.entries):
        entries = [e for e in cell.entries if (e.source, e.target) == (source, target)]
        lines.extend(_arc_lines(paths, entries, inputs))
        arcs.append({"from": source, "to": target, "paths": len(entries)})
    return _Plan(cell, wrapper, ports, lines, arcs)


def _arc_lines(paths: list, entries: list[_Entry], inputs: set[str]) -> list[str]:
    """The ``specify`` lines of one arc, once the model's conditional paths
    on it and the SDF's entries correspond one to one."""
    source, target = entries[0].source, entries[0].target
    arc = f"{source} => {target}"
    model = _model_paths_on(paths, source, target)
    trees = [
        _parsed(path.condition, "the model's `if` condition", arc, inputs)
        for path in model
    ]
    matched = [
        _parsed(entry.condition, "the COND condition", arc, inputs) for entry in entries
    ]
    for entry in entries:
        if entry.delays is None:
            raise _Uncovered(
                f"the COND entry {entry.condition!r} on {arc} has a form the wrapper "
                "does not carry (an edge-qualified port, a bit-select, or operands "
                "other than one or two numbers or full min:typ:max triples)"
            )
    _one_to_one(trees, matched)
    return [
        f"if ({render(tree)}) ({source} => {target}) = {_delay(entry)};"
        for tree, entry in zip(matched, entries, strict=True)
    ]


def _model_paths_on(paths: list, source: str, target: str) -> list:
    """The model's paths on one arc, each a level-sensitive ``if`` path with
    a zero delay of its own; raises :class:`_Uncovered` otherwise. A path
    whose terminals could not be read counts on every arc."""
    arc = f"{source} => {target}"
    model = [
        p for p in paths if p.target in (target, None) and p.source in (source, None)
    ]
    if not model:
        raise _Uncovered(f"the model declares no path {arc}")
    for path in model:
        if path.ifnone:
            raise _Uncovered(f"the model declares an `ifnone` path {arc}")
        if path.condition is None:
            raise _Uncovered(f"the model declares an unconditional path {arc}")
        if path.edge or path.source is None or path.target is None:
            raise _Uncovered(
                f"the model's conditional path {arc} is not level-sensitive"
            )
        if not zero_delay(path.delay):
            raise _Uncovered(
                f"the model's own delay on `if ({path.condition})` {arc} is not "
                "zero, so the inner instance would add it"
            )
    return model


def _one_to_one(trees: list[tuple], matched: list[tuple]) -> None:
    """Raise :class:`_Uncovered` unless every model condition has exactly
    one equivalent SDF condition and every SDF condition one model path."""
    used: set[int] = set()
    for tree in trees:
        hits = [index for index, other in enumerate(matched) if equivalent(tree, other)]
        if len(hits) != 1 or hits[0] in used:
            raise _Uncovered(
                "a conditional path of the model has no equivalent COND entry, "
                "so that state would run at the model's own delay"
            )
        used.add(hits[0])
    if len(used) != len(matched):
        raise _Uncovered("a COND entry matches no conditional path of the model")


def _parsed(condition: str, what: str, arc: str, inputs: set[str]) -> tuple:
    try:
        return parse_condition(condition, inputs)
    except _ConditionError:
        raise _Uncovered(
            f"{what} {condition!r} on {arc} is outside the wrapper's grammar or "
            "names a signal that is not a scalar input port of the cell"
        ) from None


def _delay(entry: _Entry) -> str:
    delays = entry.delays
    assert delays is not None
    # Parenthesized even when single: Verilog rejects a bare min:typ:max.
    return f"({', '.join(delays)})"
