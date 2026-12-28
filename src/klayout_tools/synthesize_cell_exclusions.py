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

#: ``warnings.by_category`` key of the dropped-exclusion disclosure.
DONT_USE_UNSUPPORTED_CATEGORY = "dont_use_unsupported"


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
