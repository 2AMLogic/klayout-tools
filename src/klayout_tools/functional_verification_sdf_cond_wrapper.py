"""Carry an instance's ``COND``-wrapped SDF delays through a generated
``specify`` wrapper (issue #11246).

Icarus applies no ``COND``-wrapped ``IOPATH``, so OpenSTA's ``write_sdf``
output for a cell whose every path on an arc is state-dependent -- the
public ASAP7 ``XOR2xp5_ASAP7_75t_R``, with ``if (~B)``/``if (B)`` on ``A =>
Y`` -- annotates nothing on that arc at some corners, and the #9513 refusal
(:mod:`functional_verification_sdf_cond_twin`) stops the run before it
simulates at zero delay. Folding the conditional delays into one
unconditional delay is ruled out (``r33-q15``: it changes simulated timing).
This module instead carries them: in the build copy of the netlist the
instance is retyped to a generated module with the cell's own ports, one
inner instance of the unmodified cell model, and one ``if`` module path per
``COND`` entry holding that entry's own delays, which Icarus does apply
(measured live on Icarus 13.0 against the real ASAP7 model; ``iverilog -T``
selects the ``min:typ:max`` member of a Verilog path delay exactly as it
does an SDF one). The ``COND`` entries of a wrapped instance leave the
annotation copy of the SDF, so nothing is left for the simulator to discard.

The rewrite is exact or absent. An instance is wrapped only when its
``CELL`` is one the refusal would stop and every delay-bearing ``IOPATH`` in
it is ``COND``-wrapped under ``ABSOLUTE``; the cell model declares exactly
one module with scalar ``input``/``output`` ports; on each SDF arc every
model path is a level-sensitive ``if`` path with a zero delay of its own,
matched one to one with an SDF entry whose condition is equivalent
(:mod:`functional_verification_sdf_cond_model`, decided in
:mod:`functional_verification_sdf_cond_plan`); and the instance is a plain
single instance of a flat structural scope module that is itself
instantiated at most once. Every other shape is recorded as *uncovered*,
with its reason, and the refusal stands unchanged for it. ``INTERCONNECT``
entries onto and from the instance are untouched: the instance keeps its
name, and the wrapper's ports carry the cell's own port names.

The wrapper declares the SDF's ``TIMESCALE`` unit as its ``timeunit`` and a
``timeprecision`` a thousand times finer, which requires SystemVerilog.
A carried delay is the SDF's value to three decimal places whatever the
cell model's own ``timescale``
(issue #7983 cannot recur for a carried arc); VVP's clock may therefore run
finer than the models' own precision. No `` `timescale `` directive is
written, so the units of the sources compiled after the wrapper file (the
annotation shim, whose unit ``INTERCONNECT`` delays land in) are unchanged.
"""

from __future__ import annotations

import os
import re
from typing import Any, NamedTuple

from ._artifact_envelope import hashed_path_envelope as _hashed_path_envelope
from .functional_verification_base import FunctionalVerificationError
from .functional_verification_hdl_units import _non_system_verilog_generation
from .functional_verification_sdf import (
    _SDF_CELLTYPE_RE,
    _read_sdf_text,
    _sdf_cell_entry_removals,
)
from .functional_verification_sdf_cond_entries import (
    _carried,
    _cond_cells,
    _precision,
)
from .functional_verification_sdf_cond_model import (
    is_flat_module,
    module_chunk,
    strip_verilog,
)
from .functional_verification_sdf_cond_plan import (
    INNER_INSTANCE,
    _Plan,
    _plan,
    _Uncovered,
)
from .functional_verification_sdf_cond_twin import _reject_twinless_cond_arcs
from .functional_verification_sdf_unit_syntax import (
    _sdf_matching_paren,
    _sdf_syntax,
    _sdf_timescale,
)

#: The build-dir files of a wrapped run: the wrapper modules, the annotation
#: copy of the SDF, and the netlist copies (one directory per rewritten source).
WRAPPER_FILE = "klt_sdf_cond_wrappers.v"
SDF_COPY = "klt_sdf_cond_wrapper.sdf"
SOURCE_COPIES = "klt_sdf_cond_wrapper_sources"

_MODULE_NAME_RE = re.compile(r"(?<![\w$])module\s+([A-Za-z_][A-Za-z0-9_$]*)")


class _Step(NamedTuple):
    """What :func:`_apply_sdf_cond_wrapper` hands back: the annotation SDF
    path, the sources, the records of the wrapped instances and those left
    to the refusal."""

    sdf_path: str
    sources: list[str]
    carried: list[dict[str, Any]]
    uncovered: list[dict[str, str]]


class _Scope(NamedTuple):
    """The annotation scope's module, ready to be rewritten: which stripped
    source holds it, its chunk, that chunk's offset in the source, its name."""

    host: int
    chunk: str
    offset: int
    name: str


def _scope(stripped: list[str], scope: str, allowed: set[int]) -> _Scope | str:
    """The scope module at ``scope``, or why it cannot be rewritten: it is
    not declared exactly once, it is not a flat structural netlist, or its
    name does not occur ``allowed`` times -- once for its declaration plus
    the instances of it the sources may hold (none for a DUT that is the
    root, one for a bench's or a parent's instance)."""
    chunks = [module_chunk(text, scope) for text in stripped]
    hosts = [index for index, chunk in enumerate(chunks) if chunk is not None]
    if len(hosts) != 1:
        return (
            f"the annotation scope's module {scope!r} is not declared exactly "
            "once in request.sources"
        )
    chunk = next(chunk for chunk in chunks if chunk is not None)
    if not is_flat_module(chunk):
        return f"module {scope!r} is not a flat structural netlist"
    word = re.compile(rf"(?<![\w$]){re.escape(scope)}(?![\w$])")
    occurrences = sum(len(word.findall(text)) for text in stripped)
    if occurrences not in allowed:
        return (
            f"module {scope!r} is instantiated {occurrences - 1} time(s), so its "
            "body cannot be rewritten for one instance"
        )
    return _Scope(hosts[0], chunk, stripped[hosts[0]].index(chunk), scope)


def _locate(scope: _Scope, celltype: str, instance: str) -> tuple[int, int, int]:
    """``(source index, start, end)`` of the module-type token of the one
    plain ``celltype instance (`` declaration that is a module item of the
    scope module; raises :class:`_Uncovered` for every other placement."""
    found = list(
        re.finditer(
            rf"(?<![\w$.]){re.escape(celltype)}(?![\w$])\s+{re.escape(instance)}(?![\w$])\s*\(",
            scope.chunk,
        )
    )
    if len(found) != 1:
        raise _Uncovered(
            f"{celltype} {instance} is not declared once as a plain single "
            f"instance in module {scope.name!r}"
        )
    match = found[0]
    close = _sdf_matching_paren(scope.chunk, match.end() - 1)
    if not scope.chunk[: match.start()].rstrip().endswith(";") or not scope.chunk[
        close + 1 :
    ].lstrip().startswith(";"):
        raise _Uncovered(
            f"instance {instance!r} of {celltype} is not a module item of its own "
            "in the annotation scope"
        )
    return (
        scope.host,
        scope.offset + match.start(),
        scope.offset + match.start() + len(celltype),
    )


def _carry_cond_paths(
    sdf: dict[str, Any],
    annotate_source_path: str,
    sources: list[str],
    scope: str,
    earlier_drops: dict[str, dict[str, Any]],
    pre_dropped_counts: dict[str, int],
    pre_dropped_arcs: dict[str, list[dict[str, str]]],
    *,
    top: str,
    nested: bool,
    output_dir: str,
    build_args: list[str],
) -> tuple[str, list[str], list[str]]:
    """The pipeline's #11246 step around the #9513 refusal: wrap what a
    conditional-path wrapper can carry exactly -- stashing the records on
    ``sdf`` as ``cond_wrappers``, the key the report reads -- then refuse the
    conditional entries that remain, naming the instances left to it.
    Returns the annotation SDF path, the sources and the ``vvp`` arguments
    :func:`_reject_twinless_cond_arcs` asks for."""
    wrapped = _apply_sdf_cond_wrapper(
        annotate_source_path,
        sources,
        scope,
        output_dir,
        top=top,
        nested=nested,
        build_args=build_args,
    )
    sdf["cond_wrappers"] = wrapped.carried
    vvp_args = _reject_twinless_cond_arcs(
        wrapped.sdf_path,
        earlier_drops,
        pre_dropped_counts,
        pre_dropped_arcs,
        uncovered=wrapped.uncovered,
    )
    return wrapped.sdf_path, wrapped.sources, vvp_args


# -- applying ----------------------------------------------------------------


def _wrapper_language_refusal(build_args: list[str]) -> str | None:
    try:
        generation = _non_system_verilog_generation(build_args)
    except FunctionalVerificationError as exc:
        return str(exc)
    if generation is None:
        return None
    return (
        f"options.build_args selects {generation}. The conditional-path wrapper "
        "requires SystemVerilog timeunit and timeprecision"
    )


def _apply_sdf_cond_wrapper(
    sdf_path: str,
    sources: list[str],
    scope: str,
    output_dir: str,
    *,
    top: str,
    nested: bool,
    build_args: list[str],
) -> _Step:
    """Issue #11246's step: the annotation SDF without the wrapped
    instances' ``COND`` entries, ``sources`` with the scope module's build
    copy retyping every wrapped instance and the wrapper module file
    appended, and the ``[{instance, celltype, wrapper, arcs, netlist, file}]``
    records of the wrapped instances beside the ``[{instance, celltype,
    reason}]`` records of those left to the refusal. ``top`` is
    ``hdl_toplevel`` and ``nested`` whether a Verilog bench instantiates it.
    A no-op -- nothing read beyond the SDF, nothing written -- when no cell
    needs a wrapper."""
    text = _read_sdf_text(sdf_path)
    if text is None or "COND" not in text:
        return _Step(sdf_path, sources, [], [])
    cells = _cond_cells(text)
    if not cells:
        return _Step(sdf_path, sources, [], [])
    language_refusal = _wrapper_language_refusal(build_args)
    if language_refusal is not None:
        return _Step(
            sdf_path,
            sources,
            [],
            [
                {
                    "instance": cell.instance,
                    "celltype": cell.celltype,
                    "reason": language_refusal,
                }
                for cell in cells
            ],
        )
    sources = list(sources)
    pairs = _read_sources(sources)
    stripped = [strip_verilog(raw) for _, _, raw in pairs]
    declared = {name for source in stripped for name in _MODULE_NAME_RE.findall(source)}
    # The DUT itself may be instantiated by a bench (once) or by nobody (it
    # is the root); a scoped submodule, by its parent once.
    ready = _scope(stripped, scope, {2 if nested or scope != top else 1})
    plans: list[tuple[_Plan, tuple[int, int, int]]] = []
    uncovered: list[dict[str, str]] = []
    for cell in cells:
        try:
            if isinstance(ready, str):
                raise _Uncovered(ready)
            plans.append(
                (
                    _plan(cell, stripped, declared),
                    _locate(ready, cell.celltype, cell.instance),
                )
            )
        except _Uncovered as exc:
            uncovered.append(
                {
                    "instance": cell.instance,
                    "celltype": cell.celltype,
                    "reason": str(exc),
                }
            )
    if not plans:
        return _Step(sdf_path, sources, [], uncovered)
    unit, precision = _precision(_sdf_timescale(_sdf_syntax(text)))
    os.makedirs(output_dir, exist_ok=True)
    wrapper_path = os.path.join(output_dir, WRAPPER_FILE)
    _write(
        wrapper_path, "".join(_wrapper_text(plan, unit, precision) for plan, _ in plans)
    )
    copies = {
        index: _rewrite_source(
            pairs, index, edits, os.path.join(output_dir, SOURCE_COPIES)
        )
        for index, edits in _grouped(plans)
    }
    for index, copy in copies.items():
        sources[pairs[index][0]] = copy
    sources.append(wrapper_path)
    copied = os.path.join(output_dir, SDF_COPY)
    _write(copied, _edited(text, _sdf_edits(text, plans)))
    return _Step(
        copied,
        sources,
        [
            {
                "instance": plan.cell.instance,
                "celltype": plan.cell.celltype,
                "wrapper": plan.wrapper,
                "arcs": plan.arcs,
                "netlist": copies[index],
                "file": wrapper_path,
            }
            for plan, (index, _, _) in plans
        ],
        uncovered,
    )


def _sdf_edits(
    text: str, plans: list[tuple[_Plan, tuple[int, int, int]]]
) -> list[tuple[int, int, str | None]]:
    """``(start, end, replacement)`` edits for the annotation copy: every
    delay-bearing ``COND`` entry of a wrapped cell cut out (``None``), and
    the cell's ``CELLTYPE`` renamed to its wrapper -- Icarus checks an
    instance's module against the ``CELLTYPE`` even for a cell left with no
    delay entry."""
    edits: list[tuple[int, int, str | None]] = []
    for plan, _ in plans:
        start = plan.cell.start
        edits.extend(
            (span[0], span[1], None)
            for span in _sdf_cell_entry_removals(text, text, start, _carried)[0]
        )
        celltype = _SDF_CELLTYPE_RE.search(
            text, start, _sdf_matching_paren(text, start)
        )
        if celltype is not None:
            edits.append((celltype.start(1), celltype.end(1), plan.wrapper))
    return edits


def _edited(text: str, edits: list[tuple[int, int, str | None]]) -> str:
    """``text`` with each edit's span replaced, every other byte identical."""
    parts: list[str] = []
    cursor = 0
    for start, end, replacement in sorted(edits):
        parts.append(text[cursor:start])
        if replacement is not None:
            parts.append(replacement)
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def _read_sources(sources: list[str]) -> list[tuple[int, str, str]]:
    """``(index, path, text)`` of every readable source, in order."""
    pairs: list[tuple[int, str, str]] = []
    for index, source in enumerate(sources):
        try:
            with open(source, encoding="utf-8", errors="replace") as handle:
                pairs.append((index, source, handle.read()))
        except OSError:
            continue
    return pairs


def _grouped(plans: list[tuple[_Plan, tuple[int, int, int]]]) -> list[tuple[int, list]]:
    """``[(source index, [(start, end, wrapper name), ...])]`` in source order."""
    groups: dict[int, list] = {}
    for plan, (index, start, end) in plans:
        groups.setdefault(index, []).append((start, end, plan.wrapper))
    return sorted(groups.items())


def _rewrite_source(
    pairs: list[tuple[int, str, str]], index: int, edits: list, copy_root: str
) -> str:
    """A build-dir copy of source ``pairs[index]`` with each located
    module-type token replaced by its wrapper's name; the caller's file is
    untouched."""
    _, path, raw = pairs[index]
    for start, end, wrapper in sorted(edits, reverse=True):
        raw = raw[:start] + wrapper + raw[end:]
    copy_dir = os.path.join(copy_root, str(pairs[index][0]))
    os.makedirs(copy_dir, exist_ok=True)
    copy_path = os.path.join(copy_dir, os.path.basename(path))
    _write(copy_path, raw)
    return copy_path


def _wrapper_text(plan: _Plan, unit: str, precision: str) -> str:
    """One wrapper module: the cell's ports re-declared, the SDF's unit, the
    inner instance of the unmodified model, and the ``if`` paths."""
    cell = plan.cell
    ports = ", ".join(f"{port.direction} {port.name}" for port in plan.ports)
    connections = ", ".join(f".{port.name}({port.name})" for port in plan.ports)
    return (
        "// Generated by klt functional-verification -- do not edit.\n"
        f"// Conditional-path wrapper (issue #11246) for {cell.celltype} instance"
        f" {cell.instance}:\n"
        "// Icarus applies no COND-wrapped IOPATH, so the instance's SDF delays\n"
        "// are carried by the `if` module paths below, around the cell model.\n"
        f"module {plan.wrapper} ({ports});\n"
        f"  timeunit {unit};\n"
        f"  timeprecision {precision};\n"
        f"  {cell.celltype} {INNER_INSTANCE} ({connections});\n"
        "  specify\n"
        + "".join(f"    {line}\n" for line in plan.paths)
        + "  endspecify\n"
        "endmodule\n\n"
    )


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _cond_wrapper_report(records: list[dict[str, Any]], out_root: str | None) -> dict:
    """``environment.sdf.cond_path_wrappers`` (issue #11246; additive,
    present only when an instance was wrapped -- the absent-otherwise
    discipline of ``renamed`` and ``output_assign_rewritten``): one
    ``{instance, celltype, wrapper, arcs, netlist, file}`` per wrapped
    instance, ``arcs`` one ``{from, to, paths}`` per SDF arc in file order
    with ``paths`` counting the conditional paths carried on it, ``netlist``
    the build-dir copy of the netlist and ``file`` the wrapper module file,
    both as envelopes. It does not set ``partial`` and adds no ``dropped``
    class: no timing is discarded."""
    if not records:
        return {}
    return {
        "cond_path_wrappers": [
            {
                **{
                    key: record[key]
                    for key in ("instance", "celltype", "wrapper", "arcs")
                },
                "netlist": _hashed_path_envelope(record["netlist"], repo_root=out_root),
                "file": _hashed_path_envelope(record["file"], repo_root=out_root),
            }
            for record in records
        ]
    }
