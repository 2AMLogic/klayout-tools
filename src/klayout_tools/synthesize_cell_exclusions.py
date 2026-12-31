"""The ``cell_exclusions`` response block: the ``-dont_use`` glob list a run
hands ABC, how it was arrived at, and the disclosure when the engine dropped
it (issue #2382). The shape validation of ``constraints.dont_use`` and
``constraints.dont_use_mode`` is here too.

Split out of ``synthesize.py`` under that file's size ratchet when issue
#11667 gave the block a second application path: ``abc -dont_use`` is "only
supported with Liberty cell libraries" (``help abc``), so a run mapping
through a generated genlib applies the same list by leaving the matching
cells out of the library instead, and says so with the block's additive
``applied_via`` key.

``abc`` never chooses a sequential cell, so the list alone does not bind the
registers. Issue #11930: the patterns that match a sequential Liberty cell are
also handed to ``dfflibmap`` (:func:`dfflibmap_dont_use_globs`), and the block
is then checked against the written netlist
(:func:`check_exclusions_against_netlist`) so ``effective`` never names a
pattern a sequential cell there still matches, and so a delay cell there is
named in a warning (issue #12036).
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from fnmatch import fnmatchcase
from typing import Any

from .liberty_parse import LibertyParseError, parse_liberty
from .synthesize_abc_stages import SynthesizeError
from .synthesize_driving_cell import ABC_DONT_USE_GLOBS, DONT_USE_PATTERN_RE

#: ``warnings.by_category`` key of the dropped-exclusion disclosure.
DONT_USE_UNSUPPORTED_CATEGORY = "dont_use_unsupported"

#: ``warnings.by_category`` key for a requested exclusion that a sequential
#: cell in the written netlist still matches.
DONT_USE_NOT_APPLIED_CATEGORY = "dont_use_not_applied"

#: ``warnings.by_category`` key for a delay cell in the written netlist while
#: the synthesis-only delay-cell default is active.
DELAY_CELL_MAPPED_CATEGORY = "delay_cell_mapped"

#: Liberty cell groups that make a cell sequential.
_SEQUENTIAL_GROUPS = ("ff", "latch", "ff_bank", "latch_bank", "statetable")


#: How a request's own ``constraints.dont_use`` list combines with the
#: built-in per-library ``ABC_DONT_USE_GLOBS`` table (issue #2382).
#:
#: **Why the default is additive rather than replacement.** The two lists
#: exist for different reasons. The built-in table is *library*-scoped and
#: corner-independent -- "keep non-logic cells (power-domain isolation, test
#: probe, scan/clock-gate) out of a mapped netlist" -- so it is correct for
#: every run against that library and a request adding an exclusion of its
#: own almost never means "and stop excluding the probe cells". A request's
#: list, by contrast, is caller-scoped and typically *corner*-dependent: a
#: cell family whose per-transition-polarity delay floor at a slow corner
#: eats a double-digit percentage of the clock budget before any load is
#: entirely reasonable at the nominal corner, so no per-library constant can
#: express it, and ``constraints.clock_period_ns`` alone does not avoid it
#: (ABC optimises area against its own model subject to the target and
#: measurably still selects such a family). Suppressing the built-in table is
#: therefore always an explicit request value -- never an implicit side
#: effect of supplying a list of one's own.
#:
#: - ``"additive"`` (default) -- the built-in table's globs, then the
#:   request's, deduplicated, order preserved.
#: - ``"replace"`` -- only the request's globs; the built-in table is
#:   suppressed for this run. Requires a non-empty ``dont_use``.
#: - ``"none"`` -- no ``-dont_use`` flag at all, not even the built-in
#:   table's (the pre-#807 mapping). Rejects a non-empty ``dont_use``, so
#:   "exclude nothing" can never be spelled the same way as "exclude only
#:   these".
#:
_DONT_USE_MODES: tuple[str, ...] = ("additive", "replace", "none")

#: The :data:`_DONT_USE_MODES` value used when a request supplies
#: ``constraints.dont_use`` without an explicit ``constraints.dont_use_mode``
#: (and, trivially, when it supplies neither).
_DEFAULT_DONT_USE_MODE = "additive"


def _resolve_dont_use_mode(constraints: dict[str, Any]) -> str:
    """The validated ``constraints.dont_use_mode``, defaulting to
    :data:`_DEFAULT_DONT_USE_MODE` when absent (issue #2382).

    Split out of :func:`resolve_dont_use_request` purely to keep that
    function under the repo's cyclomatic-complexity ratchet
    (``scripts/check_complexity_baseline.py``); it carries no behaviour of
    its own beyond the mode half of that function's shape validation.
    """
    mode = constraints.get("dont_use_mode")
    if mode is None:
        return _DEFAULT_DONT_USE_MODE
    if not isinstance(mode, str) or mode not in _DONT_USE_MODES:
        raise SynthesizeError(
            "request.constraints.dont_use_mode must be one of "
            + ", ".join(f"'{value}'" for value in _DONT_USE_MODES)
            + f" (got {mode!r})"
        )
    return mode


def _resolve_dont_use_patterns(constraints: dict[str, Any]) -> tuple[str, ...]:
    """The validated, de-duplicated ``constraints.dont_use`` pattern list
    (issue #2382), empty when the field is absent.

    The list half of :func:`resolve_dont_use_request`'s shape validation,
    split out for the same complexity-ratchet reason as
    :func:`_resolve_dont_use_mode`. Order is preserved across the duplicate
    collapse, matching ``synthesize._resolve_arithmetic``.
    """
    raw = constraints.get("dont_use")
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise SynthesizeError(
            "request.constraints.dont_use must be an array of cell-name/"
            "glob strings (a bare string is not accepted)"
        )
    collected: list[str] = []
    for entry in raw:
        if not isinstance(entry, str) or not entry:
            raise SynthesizeError(
                "request.constraints.dont_use entries must be non-empty "
                f"strings (got {entry!r})"
            )
        if DONT_USE_PATTERN_RE.match(entry) is None:
            raise SynthesizeError(
                f"request.constraints.dont_use entry '{entry}' contains a "
                "character outside a cell name or ABC glob pattern "
                "(allowed: letters, digits, '_', '.', '-', '!', '*', '?', "
                "'[', ']')"
            )
        if entry not in collected:
            collected.append(entry)
    return tuple(collected)


def resolve_dont_use_request(
    constraints: dict[str, Any] | None,
) -> tuple[tuple[str, ...], str]:
    """``(patterns, mode)`` from ``constraints.dont_use`` and
    ``constraints.dont_use_mode`` -- the request-level standard-cell exclusion
    list (issue #2382), validated for *shape* only.

    Pure request validation: nothing here reads the liberty or probes the
    engine, so it is safe to call before any PDK resolution or run-directory
    creation. The liberty-dependent half (does each pattern actually match a
    cell?) is ``synthesize._validate_dont_use_against_liberty``; the merge with the
    built-in per-library table is ``resolve_dont_use_globs``.

    Raises :class:`SynthesizeError` naming the field for a non-array value, a
    non-string/empty entry, an entry containing a character that would corrupt
    the generated ``.ys`` script's ``abc`` line
    (:data:`DONT_USE_PATTERN_RE`), an unknown ``dont_use_mode``, or a
    mode/list combination that contradicts itself -- the same "a request that
    means to constrain the run but expresses it wrongly must not be silently
    downgraded" posture ``synthesize._resolve_delay_target_ps`` already takes.
    Duplicate patterns are collapsed (order preserved), matching
    ``synthesize._resolve_arithmetic``'s own treatment of a duplicated candidate.

    The per-field shape checks live in :func:`_resolve_dont_use_mode` and
    :func:`_resolve_dont_use_patterns`; what remains here is the
    cross-field consistency pair (a mode that contradicts the list).
    """
    if not constraints:
        return (), _DEFAULT_DONT_USE_MODE

    mode = _resolve_dont_use_mode(constraints)
    patterns = _resolve_dont_use_patterns(constraints)

    if mode == "none" and patterns:
        raise SynthesizeError(
            "request.constraints.dont_use_mode 'none' excludes nothing, so it "
            "cannot be combined with a non-empty request.constraints.dont_use "
            "list (use 'replace' to exclude only the listed patterns)"
        )
    if mode == "replace" and not patterns:
        raise SynthesizeError(
            "request.constraints.dont_use_mode 'replace' requires a non-empty "
            "request.constraints.dont_use list (use 'none' to drop the "
            "built-in per-library exclusions without adding any)"
        )
    return patterns, mode


#: Exclusions ``klt synthesize`` adds to the shared ``ABC_DONT_USE_GLOBS``
#: table and ``klt place-and-route`` must **not** read (issue #12036): that
#: table also becomes OpenROAD ``set_dont_use``, which binds
#: ``repair_timing -hold``, the step delay cells exist for.
#:
#: gf180mcu's ``__dly*`` cells (``dlya``..``dlyd`` at ``_1``/``_2``/``_4``, 12
#: per track variant) are logically buffers, so ABC could take one as an
#: ordinary buffer. The PDK's LibreLane ``synth_exclude.cells`` does not list
#: them. The sky130_fd_sc_hd LibreLane ``synth_excluded.cells`` lists its
#: signal and clock delay buffers for PnR timing (issue #12063).
SYNTH_ONLY_DONT_USE_GLOBS: dict[str, tuple[str, ...]] = {
    "gf180mcu_fd_sc_mcu7t5v0": ("gf180mcu_fd_sc_mcu7t5v0__dly*",),
    "gf180mcu_fd_sc_mcu9t5v0": ("gf180mcu_fd_sc_mcu9t5v0__dly*",),
    "sky130_fd_sc_hd": (
        "sky130_fd_sc_hd__dlygate*",
        "sky130_fd_sc_hd__dlymetal*",
        "sky130_fd_sc_hd__clkdlybuf*",
    ),
}


def synthesis_library_defaults(cell_library: str) -> tuple[str, ...]:
    """The built-in exclusions of a ``klt synthesize`` run on
    ``cell_library``: the shared table's, then the synthesis-only ones."""
    shared = ABC_DONT_USE_GLOBS.get(cell_library, ())
    return shared + SYNTH_ONLY_DONT_USE_GLOBS.get(cell_library, ())


def resolve_cell_exclusions(
    *,
    requested: tuple[str, ...],
    mode: str,
    validated: bool | None,
    library_defaults: tuple[str, ...],
    resolved: tuple[str, ...],
    supports_dont_use: Callable[[], bool],
    genlib: bool = False,
) -> tuple[tuple[str, ...], dict[str, Any]]:
    """``(dont_use_globs, cell_exclusions)`` -- the ``-dont_use`` glob list
    actually passed to ABC, plus the response block disclosing how it was
    arrived at.

    The resolved patterns have already been checked against the request's
    driving cell. ``supports_dont_use`` is the engine probe, called only if
    there is something to exclude. If Yosys lacks ``abc -dont_use``, report
    an empty ``effective`` list; a dropped request pattern also triggers
    :func:`dont_use_unsupported_warning`.

    ``genlib`` (issue #11667): the genlib path applies the same list by
    leaving the matching cells out of the generated library instead of
    passing a flag Yosys documents as Liberty-only, so no probe is made and
    the block's additive ``applied_via`` says which of the two happened.
    """
    supported: bool | None = None
    effective: tuple[str, ...] = ()
    if resolved:
        if genlib:
            effective = resolved
        else:
            supported = supports_dont_use()
            effective = resolved if supported else ()
    report: dict[str, Any] = {
        "mode": mode,
        "requested": list(requested),
        "library_defaults": list(library_defaults),
        "effective": list(effective),
        "validated": validated,
        "engine_supports_dont_use": supported,
    }
    if genlib:
        report["applied_via"] = "genlib_omission"
    return effective, report


def dont_use_unsupported_warning(cell_exclusions: dict[str, Any]) -> dict[str, str]:
    """A capability warning when the request asked for a cell exclusion the
    resolved Yosys build's ``abc`` pass cannot express (issue #2382).

    Emitted **only** for a request-supplied list. The built-in
    ``ABC_DONT_USE_GLOBS`` table's own degradation on such a build is
    pre-existing, documented behaviour (issue #807) and stays silent; a
    caller's explicit request silently not taking effect is the failure mode
    worth a warning, since the netlist still contains exactly the cells the
    request meant to keep out of it.
    """
    if cell_exclusions.get("engine_supports_dont_use") is not False:
        return {}
    if not cell_exclusions.get("requested"):
        return {}
    return {
        DONT_USE_UNSUPPORTED_CATEGORY: (
            "The resolved Yosys build's abc pass does not support -dont_use, so "
            "request.constraints.dont_use was not applied: "
            + ", ".join(cell_exclusions["requested"])
            + ". The netlist may still contain those cells."
        )
    }


def delay_cell_warning(
    cell_exclusions: dict[str, Any], instance_counts: dict[str, int]
) -> dict[str, str]:
    """A warning naming the delay cells in the written netlist
    (``instance_counts``) while the :data:`SYNTH_ONLY_DONT_USE_GLOBS` default
    is active, i.e. in ``additive`` mode (issue #12036).

    The exclusion does not reach the netlist on a Yosys build without ``abc
    -dont_use`` (where the default otherwise drops silently), nor for a cell
    the source or ``request.latch_map`` instantiates by name.
    """
    if cell_exclusions["mode"] != "additive":
        return {}
    synth_only = {g for globs in SYNTH_ONLY_DONT_USE_GLOBS.values() for g in globs}
    globs = [g for g in cell_exclusions["library_defaults"] if g in synth_only]
    found = [
        f"{name} ({count})"
        for name, count in sorted(instance_counts.items())
        if any(fnmatchcase(name, glob) for glob in globs)
    ]
    if not found:
        return {}
    reason = (
        "The resolved Yosys build's abc pass does not support -dont_use, so the "
        "default was not applied."
        if cell_exclusions["engine_supports_dont_use"] is False
        else "The source or request.latch_map instantiates them by name, and an "
        "exclusion only binds mapping."
    )
    return {
        DELAY_CELL_MAPPED_CATEGORY: (
            f"The netlist contains delay cells that the built-in {', '.join(globs)} "
            f"exclusion is meant to keep out: {', '.join(found)}. {reason}"
        )
    }


def sequential_cell_names(liberty_path: str) -> frozenset[str]:
    """The Liberty cells carrying a sequential group; empty when the liberty
    cannot be parsed, since nothing is then known to be sequential."""
    try:
        library = parse_liberty(liberty_path)
    except LibertyParseError:
        return frozenset()
    return frozenset(
        cell.args[0]
        for cell in library.children("cell")
        if cell.args and any(cell.children(kind) for kind in _SEQUENTIAL_GROUPS)
    )


def _globs_matching(globs: tuple[str, ...], names: Collection[str]) -> tuple[str, ...]:
    return tuple(g for g in globs if any(fnmatchcase(name, g) for name in names))


def dfflibmap_dont_use_globs(
    liberty_path: str,
    globs: tuple[str, ...],
    supports_dont_use: Callable[[], bool],
) -> tuple[str, ...]:
    """The patterns of ``globs`` to hand ``dfflibmap`` as ``-dont_use``.

    Only those matching at least one sequential cell, so a list that cannot
    change how a register maps leaves the ``dfflibmap`` line as it was. Empty
    when the Yosys build's ``dfflibmap`` has no such option
    (``supports_dont_use``, probed only if some pattern matches).
    """
    if not globs:
        return ()
    matching = _globs_matching(globs, sequential_cell_names(liberty_path))
    return matching if matching and supports_dont_use() else ()


def report_sequential_exclusions(
    cell_exclusions: dict[str, Any],
    *,
    liberty_path: str,
    instance_counts: Collection[str],
    supports_dont_use: Callable[[], bool],
) -> dict[str, str]:
    """Check ``cell_exclusions`` against the written netlist's cell types
    (``instance_counts``), correcting it in place; return the warning, if any.

    A pattern that a sequential cell in the netlist still matches was not
    applied: it moves from ``effective`` to the additive ``not_applied`` list
    with the cells that match it. That happens when ``dfflibmap`` lacks
    ``-dont_use`` (disclosed as ``engine_supports_dfflibmap_dont_use: false``)
    or when the source or ``request.latch_map`` instantiates the cell by name,
    which no exclusion rewrites. As with :func:`dont_use_unsupported_warning`,
    only a request-supplied pattern warns. Both keys are absent otherwise.
    """
    effective = tuple(cell_exclusions["effective"])
    if not effective:
        return {}
    sequential = sequential_cell_names(liberty_path)
    matching = _globs_matching(effective, sequential)
    if not matching:
        return {}
    supported = supports_dont_use()
    if not supported:
        cell_exclusions["engine_supports_dfflibmap_dont_use"] = False
    present = sorted(name for name in instance_counts if name in sequential)
    not_applied = [
        {"pattern": glob, "cells": cells}
        for glob in matching
        if (cells := [name for name in present if fnmatchcase(name, glob)])
    ]
    if not not_applied:
        return {}
    dropped = {entry["pattern"] for entry in not_applied}
    cell_exclusions["effective"] = [g for g in effective if g not in dropped]
    cell_exclusions["not_applied"] = not_applied
    requested = [
        f"{entry['pattern']} ({', '.join(entry['cells'])})"
        for entry in not_applied
        if entry["pattern"] in cell_exclusions["requested"]
    ]
    if not requested:
        return {}
    reason = (
        "The source or request.latch_map instantiates them by name, and an "
        "exclusion only binds mapping."
        if supported
        else "The resolved Yosys build's dfflibmap pass does not support -dont_use."
    )
    return {
        DONT_USE_NOT_APPLIED_CATEGORY: (
            "request.constraints.dont_use was not applied to sequential cells "
            f"that are in the netlist: {'; '.join(requested)}. {reason}"
        )
    }


def check_exclusions_against_netlist(
    cell_exclusions: dict[str, Any],
    *,
    liberty_path: str,
    instance_counts: dict[str, int],
    supports_dont_use: Callable[[], bool],
) -> dict[str, str]:
    """Every warning that needs the written netlist's cell types:
    :func:`report_sequential_exclusions` (which also corrects
    ``cell_exclusions`` in place), then :func:`delay_cell_warning`."""
    return {
        **report_sequential_exclusions(
            cell_exclusions,
            liberty_path=liberty_path,
            instance_counts=instance_counts,
            supports_dont_use=supports_dont_use,
        ),
        **delay_cell_warning(cell_exclusions, instance_counts),
    }


def unmappable_register_hint(message: str, script_path: str) -> str:
    """A suffix for Yosys's ``cannot be legalized`` error when the failed
    script handed ``dfflibmap`` exclusions: Yosys names its internal register
    type, not the exclusions that left nothing to map it onto. ``""`` for any
    other failure."""
    if "cannot be legalized" not in message:
        return ""
    try:
        with open(script_path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return ""
    globs = [
        value
        for tokens in (line.split() for line in lines)
        if tokens[:1] == ["dfflibmap"]
        for flag, value in zip(tokens, tokens[1:], strict=False)
        if flag == "-dont_use"
    ]
    if not globs:
        return ""
    return (
        " -- no usable library cell is left to map this register onto once the "
        f"cell exclusions given to dfflibmap are applied ({', '.join(globs)}). "
        "Relax request.constraints.dont_use, or drop a built-in pattern with "
        "constraints.dont_use_mode."
    )
