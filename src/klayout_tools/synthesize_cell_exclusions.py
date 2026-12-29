"""The ``cell_exclusions`` response block: the ``-dont_use`` glob list a run
hands ABC, how it was arrived at, and the disclosure when the engine dropped
it (issue #2382).

Split out of ``synthesize.py`` under that file's size ratchet when issue
#11667 gave the block a second application path: ``abc -dont_use`` is "only
supported with Liberty cell libraries" (``help abc``), so a run mapping
through a generated genlib applies the same list by leaving the matching
cells out of the library instead, and says so with the block's additive
``applied_via`` key.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .synthesize_driving_cell import ABC_DONT_USE_GLOBS

#: ``warnings.by_category`` key of the dropped-exclusion disclosure.
DONT_USE_UNSUPPORTED_CATEGORY = "dont_use_unsupported"

#: Exclusions ``klt synthesize`` adds to the shared ``ABC_DONT_USE_GLOBS``
#: table and ``klt place-and-route`` must **not** read (issue #12036): that
#: table also becomes OpenROAD ``set_dont_use``, which binds
#: ``repair_timing -hold``, the step delay cells exist for.
#:
#: gf180mcu's ``__dly*`` cells (``dlya``..``dlyd`` at ``_1``/``_2``/``_4``, 12
#: per track variant) are logically buffers, so ABC could take one as an
#: ordinary buffer. The PDK's LibreLane ``synth_exclude.cells`` does not list
#: them; its sky130_fd_sc_hd counterpart does exclude that library's delay
#: buffers from synthesis.
SYNTH_ONLY_DONT_USE_GLOBS: dict[str, tuple[str, ...]] = {
    library: (f"{library}__dly*",)
    for library in ("gf180mcu_fd_sc_mcu7t5v0", "gf180mcu_fd_sc_mcu9t5v0")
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
