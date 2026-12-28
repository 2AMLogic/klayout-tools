"""Pre-dispatch validation of ``corners.supply_v`` targets (issues #2706,
#2867, #2894 and #9463) and ``corners.params`` names (issue #3035).

Split out of :mod:`klayout_tools.sim` to keep it under its per-file size
ceiling; :func:`_validate_supply_override_targets` is called there before any
probe or backend dispatch, and its report-level warnings ride the request's
resolved form into both the ``--dry-run`` and the real report. Lexical only:
the netlist's top level and the ``.include``/``.lib`` closure
:mod:`klayout_tools.sim_alter_scan` can read, never a SPICE parser.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from . import sim_supply_waveform
from .sim_alter_scan import (
    _classify_declared_targets,
    _included_declarations,
    _netlist_declarations,
    _supply_near_misses,
    _top_level_waveform_sources,
    _walk_included_declarations,
)
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim import CornerPoint

#: The report-level warning :func:`_validate_supply_override_targets` returns
#: for a ``corners.supply_v`` key that names no readable element while a
#: readable voltage source is a near-miss of it, over an include closure this
#: host could not resolve (issue #9463) -- so absence could not be proven
#: and the key was not refused. Never on a corner.
SUPPLY_V_NEAR_MISS_CODE = "supply_v_near_miss"


def _param_target_hint(param: str, sources: list[str]) -> str:
    if sources:
        names = ", ".join(repr(s) for s in sources)
        return (
            f"To sweep the supply, key corners.supply_v by the source itself "
            f"({names} reads {param!r}); to sweep the parameter, use a "
            "parameter axis (corners.params, issue #3035) instead"
        )
    return (
        "Key corners.supply_v by the name of a DC voltage source, or sweep the "
        "parameter with a parameter axis (corners.params, issue #3035) instead"
    )


def _keyed_sources(candidates: list[str]) -> str:
    """``voltage source Vclkhi (keyed 'vclkhi')`` for a ``supply_v`` near-miss
    (issue #9463): each candidate as the deck spells its type letter, beside
    the key that actually addresses it."""
    noun = "source" if len(candidates) == 1 else "sources"
    keyed = ", ".join(f"{c.capitalize()} (keyed {c!r})" for c in candidates)
    return f"voltage {noun} {keyed}"


def _validate_supply_override_targets(
    netlist_path: str,
    corner_points: list[CornerPoint],
    param_file: str | None = None,
    decks: Sequence[Sequence[tuple[str, str]]] = (),
) -> list[dict[str, Any]]:
    """Reject a ``supply_v`` override that ngspice's ``alter`` cannot apply.

    Two silent no-ops fail the request as a whole rather than simulating
    the wrong voltage: a source with an explicit PWL/PULSE/SIN/... waveform
    (#2706), and a name that is only a top-level ``.param`` with no element
    of that name (#2867). Validates the actual expanded points (including
    worker ``_explicit_points``). Inspection is lexical: the waveform rule
    reads the top-level netlist file only, the ``.param`` rule additionally
    follows ``.include``/``.lib`` references to look for an element of that
    name, and an unresolved declaration is never assumed DC or absent.

    Returns the report-level ``supply_v_near_miss`` warnings (issue #9463):
    a key that names no element among the declarations this host could read
    while a readable voltage source is a near-miss of it (``clkhi`` against
    ``Vclkhi``, whose key is ``vclkhi``). Over a resolved closure such a key
    is refused instead, with the same near-miss named; over an unresolved
    one absence cannot be proven, so the request is accepted and warned."""
    targets = sorted({key for point in corner_points for key in point.supply_v})
    if not targets:
        return []
    try:
        with open(netlist_path, encoding="utf-8") as handle:
            text = handle.read()
    except (OSError, UnicodeDecodeError):
        return []
    waveforms = _top_level_waveform_sources(text)
    scaled = {name for point in corner_points for name in point.supply_waveforms}
    for name in sorted(scaled):
        # Fail closed on anything the rewrite cannot reproduce exactly.
        sim_supply_waveform.find_source(
            text, name, option="corners.supply_waveforms", error_cls=SimError
        )
    for target in targets:
        waveform = waveforms.get(target.strip().lower())
        if waveform is not None and target not in scaled:
            hint = (
                "; to scale its levels per corner instead, list it in "
                "corners.supply_waveforms (supported for "
                + "/".join(k.upper() for k in sim_supply_waveform.SCALABLE_KINDS)
                + " sources)"
            )
            raise SimError(
                f"corners.supply_v override of source {target!r} is not "
                f"supported: the netlist declares it with an explicit "
                f"{waveform.upper()} waveform, and ngspice's `alter "
                f"{target}=<value>` has no effect on it (the run would "
                "silently simulate the netlist's own waveform). Declare the "
                "source as a plain DC value, or remove it from "
                "corners.supply_v" + hint
            )
    decl = _netlist_declarations(text)
    included, _, complete = _walk_included_declarations(
        netlist_path, text, param_file, decks
    )
    param_only, unknown = _classify_declared_targets(
        decl, included if complete else None, targets
    )
    for target, sources in param_only.items():
        raise SimError(
            f"corners.supply_v key {target!r} names a .param, not a source: "
            f"the netlist declares `.param {target}=...` and no element "
            f"{target!r}, and ngspice's `alter {target}=<value>` cannot change "
            "a .param (expressions that read it -- a source value, a SIN() "
            "amplitude -- were evaluated when the deck was parsed, so every "
            "corner would silently simulate the nominal value). "
            + _param_target_hint(target, sources)
        )
    readable = decl.elements | included
    for target in unknown:
        message = (
            f"corners.supply_v key {target!r} names no element and no .param "
            "in the netlist (including every .include/.lib it pulls in): "
            f"ngspice's `alter {target}=<value>` would address nothing, so "
            "every corner would silently simulate the nominal value. Check "
            "the spelling against the voltage-source name declared in the "
            "netlist"
        )
        candidates = _supply_near_misses(target, readable)
        if candidates:
            names = " or ".join(repr(c) for c in candidates)
            message += (
                f" -- did you mean {names}? A corners.supply_v key is the "
                "voltage source's full element name including its type "
                f"letter: the netlist declares {_keyed_sources(candidates)}, "
                f"and {target!r} matches nothing"
            )
        raise SimError(message)
    return [
        {
            "severity": "warning",
            "code": SUPPLY_V_NEAR_MISS_CODE,
            "key": target,
            "candidates": candidates,
            "message": (
                f"corners.supply_v key {target!r} names no element among the "
                "netlist declarations this host could read, which declare "
                f"{_keyed_sources(candidates)}: a corners.supply_v key is the "
                "source's full element name including its type letter, so "
                f"ngspice's `alter {target}=<value>` would address nothing "
                "and every corner would silently simulate the nominal value. "
                "Not refused only because an .include/.lib reference of the "
                "netlist could not be resolved on this host, so absence "
                "cannot be proven: key the source by its full element name, "
                "or make the include resolvable to have the check run in full"
            ),
        }
        for target in targets
        if not complete
        and target.strip().lower() not in readable
        and (candidates := _supply_near_misses(target, readable))
    ]


def _validate_param_targets(
    netlist_path: str,
    corner_points: list[CornerPoint],
    param_file: str | None = None,
    decks: Sequence[Sequence[tuple[str, str]]] = (),
) -> None:
    """Reject a ``corners.params`` name that no top-level ``.param`` declares
    (issue #3035), before any dispatch.

    ngspice's ``alterparam`` of an unknown name only logs ``parameter ... not
    found`` and carries on, which would let every corner simulate the
    nominal value and pass. Lexical, with the same conclusiveness rule as
    :func:`_classify_declared_targets`: the scan covers the top-level file
    and its resolved ``.include``/``.lib`` closure, and when any reference
    cannot be read nothing is reported here -- :func:`_run_corner` still
    fails the corner if the engine itself rejects the target. A name only
    declared inside a ``.subckt`` is not a top-level ``.param`` and is
    reported (subcircuit-local targeting is out of scope)."""
    targets = sorted({name for point in corner_points for name in point.params})
    if not targets:
        return
    try:
        with open(netlist_path, encoding="utf-8") as handle:
            decl = _netlist_declarations(text := handle.read())
    except (OSError, UnicodeDecodeError):
        return
    declared = set(decl.params)
    if decl.includes or param_file:
        closure = _included_declarations(netlist_path, text, param_file, decks)
        if closure is None:
            return
        declared |= closure[1]
    for target in targets:
        if target not in declared:
            raise SimError(
                f"corners.params name {target!r} is not declared by any "
                "top-level `.param` in the netlist (including every "
                ".include/.lib it pulls in): ngspice's `alterparam` of an "
                "unknown name changes nothing, so every corner would "
                "silently simulate the nominal value. Declare "
                f"`.param {target}=<default>` at the top level (subcircuit-"
                "local parameters cannot be targeted)"
            )
