"""Declaration-order sensitivity of ``klt synthesize``'s mapped figures.

Issue #10226. ``instance_count`` and ``area_um2`` are presented as
properties of the design, but they are also properties of the **order of
the declarations in the source**. Permuting only the top module's
single-line ``reg`` declarations -- the same multiset of lines, every
variant elaborating -- leaves the netlist handed to ABC identical by every
``stat`` figure after ``synth -noabc`` and still moves the mapped instance
count by several percent, in both directions. The as-written ordering is
not an extreme of its own reorderings, so a difference of a few tens of
cells between two versions of an RTL file cannot be told apart, on single
runs, from an ordering artifact.

This module measures that noise floor rather than removing it (the curated
option; a canonical order for ABC's input would remove the artifact and is
a possible follow-up). ``--order-sensitivity N [--seed S]`` re-runs *this
run's own mapping* on ``N`` seeded permutations of the eligible declaration
lines and reports ``min``/``median``/``max`` of both figures in an additive
``sensitivity`` block, with the as-written run as the control. The band is
taken over the permutations alone: folding the control into it would hide
the one case worth seeing, a control that sits outside the band of its own
reorderings. The top-level figures are never touched.

Which lines move, and how they are reordered, is
:mod:`klayout_tools.synthesize_declaration_order`: whole lines, only
provably neutral ones, every variant the same multiset of lines as the
source, re-checked (:func:`~klayout_tools.synthesize_declaration_order.
same_line_multiset`) before anything is run. What a reorder can still
change is the one positional thing Verilog has -- a `` `define `` takes
effect from its own line onward -- and Yosys rejects such a variant
("Non-constant range in declaration"); it is *reported and excluded*
(:func:`measure`), never silently dropped or counted.

Each variant is one more full mapping run, in its own directory under the
run's, with the same liberty, exclusions, ABC settings, tie cells, latch
map, macro declarations, parameters and defines as the as-written run. The
permutations are a pure function of ``(seed, index, size)``, independent of
the Python version and of ``N``: the same seed gives the same permutations,
and a larger ``N`` extends a smaller one. See ``docs/cli/synthesize.md``,
"Declaration-order sensitivity", for the response contract.
"""

from __future__ import annotations

import os
import statistics
from dataclasses import dataclass
from typing import Any

from . import env_provenance, env_provenance_repo
from ._jsonnum import is_int
from .synthesize_abc_stages import SynthesizeError, run_mapping
from .synthesize_abc_timing import plan_abc_stats_capture
from .synthesize_arithmetic_stages import _EngineOptions
from .synthesize_declaration_order import (
    comment_free_lines,
    find_module,
    movable_reg_lines,
    permute,
    same_line_multiset,
    variant_permutation,
)

#: The seed used when ``--seed`` is not given.
DEFAULT_SEED = 0

#: Longest engine message echoed into a failed variant's ``reason``; the
#: complete log stays beside the variant's script either way.
_REASON_LIMIT = 500


def resolve(n: Any, seed: Any) -> tuple[int | None, int]:
    """Validate ``--order-sensitivity``/``--seed``: ``(None, DEFAULT_SEED)``
    when no measurement was asked for; otherwise ``n`` must be an integer of
    at least ``1`` (there is no permutation to run for zero), ``seed`` an
    integer or ``None`` for :data:`DEFAULT_SEED`, and :class:`SynthesizeError`
    names the flag otherwise. There is deliberately no upper cap on ``n`` --
    each variant is one mapping run, and the cost is the caller's to choose
    -- but this runs before any engine work, so a bad value fails fast."""
    if n is None:
        return None, DEFAULT_SEED
    if not is_int(n) or n < 1:
        raise SynthesizeError("--order-sensitivity requires an integer >= 1")
    if seed is None:
        return n, DEFAULT_SEED
    if not is_int(seed):
        raise SynthesizeError("--seed requires an integer")
    return n, seed


def band(values: list[float]) -> dict[str, float] | None:
    """``{"min", "median", "max"}`` over ``values`` (the median of an even
    count is the mean of the two middle values), or ``None`` for none."""
    if not values:
        return None
    return {
        "min": min(values),
        "median": statistics.median(values),
        "max": max(values),
    }


@dataclass(frozen=True)
class MappingContext:
    """Everything a variant's mapping must share with the as-written run,
    so the band measures the reorder and nothing else: the sources Yosys
    read, the engine options the control script was built with, and every
    other script input :func:`klayout_tools.synthesize._write_script` takes.

    ``repo_root`` is the as-written run's own Yosys ``cwd`` when no
    statistics capture is staged (relative `` `include ``/``$readmemh``
    paths then resolve exactly as they did); ``out_root`` is the root
    :func:`~klayout_tools.env_provenance.repo_relative_path` normalises
    every reported path against.
    """

    sources: tuple[str, ...]
    hdl_toplevel: str
    engine_options: _EngineOptions
    adder_sources: tuple[str, ...]
    adder_techmap_path: str | None
    latch_techmap_path: str | None
    macro_inputs: tuple[dict[str, str], ...]
    parameters: dict[str, int | str] | None
    defines: dict[str, str | None] | None
    output_dir: str
    repo_root: Any
    out_root: Any


@dataclass(frozen=True)
class _Located:
    """The source that declares the top module, with its lines."""

    source: str
    lines: list[str]
    code_lines: list[str]
    span: tuple[int, int, int]


def response_fields(
    *, n: int | None, seed: int, as_written: dict[str, Any], context: MappingContext
) -> dict[str, Any]:
    """The fragment :func:`klayout_tools.synthesize.run_synthesize` merges
    in: ``{"sensitivity": block}`` when ``n`` was given, ``{}`` otherwise,
    so a run without the flag emits exactly the response it did before
    this issue. ``as_written`` is the response built so far; its
    ``instance_count``/``area_um2`` become the control."""
    if n is None:
        return {}
    return {"sensitivity": measure(n, seed, as_written, context)}


def _locate(sources: tuple[str, ...], hdl_toplevel: str) -> _Located | None:
    """The first source that declares ``module <hdl_toplevel>``, or
    ``None`` when none does (the module comes from a macro or an include)."""
    from .synthesize import SynthesizeError

    for source in sources:
        try:
            with open(source, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError) as exc:
            raise SynthesizeError(
                f"could not read RTL source '{source}': {exc}"
            ) from exc
        code_lines = comment_free_lines(text)
        span = find_module(code_lines, hdl_toplevel)
        if span is not None:
            return _Located(source, text.split("\n"), code_lines, span)
    return None


def measure(
    n: int, seed: int, as_written: dict[str, Any], context: MappingContext
) -> dict[str, Any]:
    """The ``sensitivity`` block for one run (see ``docs/cli/synthesize.md``).

    ``status`` is ``"ok"`` when at least one variant was measured (the band
    then covers exactly the measured ones and ``failed`` counts the rest),
    ``"top_module_not_found"`` or ``"no_movable_declarations"`` when there
    was nothing to permute, or ``"all_variants_failed"`` when every variant
    was excluded. The band is ``null`` in each of those last three cases --
    never a copy of the control standing in for a measurement.
    """
    control = {
        "instance_count": as_written["instance_count"],
        "area_um2": as_written["area_um2"],
    }
    located = _locate(context.sources, context.hdl_toplevel)
    if located is None:
        return _block(
            n,
            seed,
            0,
            [],
            control,
            "top_module_not_found",
            f"no source declares module '{context.hdl_toplevel}' literally "
            "-- nothing was permuted",
        )
    movable = movable_reg_lines(located.code_lines, located.span)
    if len(movable) < 2:
        return _block(
            n,
            seed,
            len(movable),
            [],
            control,
            "no_movable_declarations",
            f"module '{context.hdl_toplevel}' has {len(movable)} single-line reg "
            "declaration(s) eligible to move; at least 2 are needed -- nothing "
            "was permuted",
        )
    trial_root = os.path.join(context.output_dir, "order_sensitivity")
    variants = [
        _measure_variant(index, seed, located, movable, context, trial_root)
        for index in range(n)
    ]
    return _block(n, seed, len(movable), variants, control)


def _block(
    n: int,
    seed: int,
    movable_count: int,
    variants: list[dict[str, Any]],
    control: dict[str, Any],
    status: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Assemble the block. ``status``/``reason`` come from the caller when
    nothing was run; with variants they follow the measured count."""
    measured = [variant for variant in variants if variant["status"] == "ok"]
    if status is None:
        status = "ok" if measured else "all_variants_failed"
        reason = (
            None
            if measured
            else f"all {n} permuted variants failed to synthesize and were excluded "
            "-- no band; see variants[].reason"
        )
    return {
        "n": n,
        "seed": seed,
        "status": status,
        "reason": reason,
        "movable_declarations": movable_count,
        "as_written": control,
        "variants": variants,
        "measured": len(measured),
        "failed": len(variants) - len(measured),
        "instance_count": band([v["instance_count"] for v in measured]),
        "area_um2": band([v["area_um2"] for v in measured]),
    }


def _failure_reason(exc: Exception, output_dir: str, repo_root: Any) -> str:
    """A failed variant's engine message, made commit-safe: paths under the
    run directory become relative to it (so neither a run id nor an
    absolute path reaches a report that may be committed), the home
    directory shows as ``~``, and the text is bounded."""
    from .synthesize_memory import _scrub_paths

    text = str(exc).replace(output_dir.rstrip(os.sep) + os.sep, "")
    return _scrub_paths(text[:_REASON_LIMIT], env_provenance_repo.plain_root(repo_root))


def _measure_variant(
    index: int,
    seed: int,
    located: _Located,
    movable: list[int],
    context: MappingContext,
    trial_root: str,
) -> dict[str, Any]:
    """Stage and map permutation ``index``: write the reordered source into
    ``<run>/order_sensitivity/variant_<index>/`` and run the same script
    :func:`klayout_tools.synthesize._write_script` builds for the control,
    output paths aside.

    Any engine failure -- a macro use landed above its definition, a
    timeout, an ABC error -- is reported on the returned entry and nothing
    is raised: the variant is excluded from the band by :func:`_block`,
    never silently dropped. Only the same-multiset invariant is a hard
    :class:`SynthesizeError`, since it can be nothing but this module's own
    defect, and it is checked before any engine runs.
    """
    from .synthesize import (
        SynthesizeError,
        _read_produced_netlist,
        _read_stats,
        _write_constr,
        _write_script,
        _write_text_file,
    )

    top = context.hdl_toplevel
    options = context.engine_options
    trial_dir = os.path.join(trial_root, f"variant_{index}")
    entry: dict[str, Any] = {
        "index": index,
        "status": "failed",
        "instance_count": None,
        "area_um2": None,
        "reason": None,
        "source_path": None,
        "script_path": None,
        "netlist_path": None,
    }

    def relative(path: str) -> dict[str, Any]:
        return env_provenance.repo_relative_path(path, repo_root=context.out_root)

    variant_lines = permute(
        located.lines, movable, variant_permutation(seed, index, len(movable))
    )
    if not same_line_multiset(located.lines, variant_lines):
        raise SynthesizeError(
            f"order-sensitivity variant {index} is not a reordering of "
            f"'{os.path.basename(located.source)}' -- nothing was run"
        )
    try:
        os.makedirs(trial_dir, exist_ok=False)
        # The copy keeps the source's basename (so its extension, which
        # selects `-sv`) and reads includes from the original's directory,
        # which Yosys searches after the copy's own.
        variant_path = os.path.join(trial_dir, os.path.basename(located.source))
        _write_text_file(variant_path, "\n".join(variant_lines))
        entry["source_path"] = relative(variant_path)
        sources = [
            variant_path if source == located.source else source
            for source in context.sources
        ]
        script_path = os.path.join(trial_dir, f"synth_{top}.ys")
        netlist_path = os.path.join(trial_dir, f"{top}_synth.v")
        stats_path = os.path.join(trial_dir, f"{top}_stats.json")
        constr_path = abc_log_path = None
        if options.constr_inputs is not None:
            constr_path = os.path.join(trial_dir, f"{top}_abc.constr")
            abc_log_path = os.path.join(trial_dir, f"{top}_abc.log")
            _write_constr(constr_path, *options.constr_inputs)
        capture = plan_abc_stats_capture(
            trial_dir,
            constrained=constr_path is not None,
            user_script=options.abc_script_path,
            abc_fast=options.abc_fast,
            delay_target_ps=options.delay_target_ps,
        )
        scripts = _write_script(
            abc_timeout_s=options.abc_timeout_s,
            abc_fast=options.abc_fast,
            abc_script_path=options.abc_script_path,
            script_path=script_path,
            sources=sources,
            hdl_toplevel=top,
            liberty_path=options.liberty_path,
            stats_path=stats_path,
            netlist_path=netlist_path,
            constr_path=constr_path,
            abc_log_path=abc_log_path,
            delay_target_ps=options.delay_target_ps,
            dont_use_globs=options.dont_use_globs,
            tie_cells=options.tie_cells,
            adder_sources=context.adder_sources,
            adder_techmap_path=context.adder_techmap_path,
            latch_techmap_path=context.latch_techmap_path,
            macro_inputs=context.macro_inputs,
            parameters=context.parameters,
            defines=context.defines,
            include_dirs=(os.path.dirname(located.source),),
            stats_capture=capture,
        )
        entry["script_path"] = relative(script_path)
        run_mapping(
            scripts, cwd=trial_dir if capture is not None else context.repo_root
        )
        _read_produced_netlist(netlist_path)
        module_stats = _read_stats(
            stats_path, top, abc_script_path=options.abc_script_path
        )
    except SynthesizeError as exc:
        entry["reason"] = _failure_reason(exc, context.output_dir, context.repo_root)
        return entry
    entry.update(
        status="ok",
        instance_count=module_stats["num_cells"],
        area_um2=module_stats["area"],
        netlist_path=relative(netlist_path),
    )
    return entry
