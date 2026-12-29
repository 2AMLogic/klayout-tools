"""Split-cut pitch diagnostics and the GF180 selected-rule deck result for
``klt place-and-route`` (issue #9239).

``request.power.connects[].split_cuts`` reaches OpenROAD verbatim as
``add_pdn_connect -split_cuts {<layer> <width>}``. On the reported build
(``26Q3-1510-g6cb3f2b704``) that makes ``pdngen`` emit the two via stacks
sandwiching the named layer as single-cut vias on a ``<width>`` pitch: a
``width`` below the stack's cut size gives overlapping cuts, and a ``width``
off the manufacturing grid puts every enclosing metal shape off-grid.
``route_drc_violation_count`` is TritonRoute's signal-routing report, so a
run can read ``0`` while ``klt drc --deck gf180mcu`` rejects the PDN.

Two advisory halves close that gap; neither changes ``status``, the exit
code, ``route_drc_violation_count`` or the power-placement audit, and the
caller's tuning is still passed through unchanged:

- :func:`input_warnings` -- the pitch precheck: the *effective* connects
  (explicit or preset-resolved) against the loaded tech LEF's
  ``VIARULE ... GENERATE`` cut ``RECT`` for each stack adjacent to the split
  layer, and against ``MANUFACTURINGGRID``, in exact decimal arithmetic.
  Runs right after ``_resolve_lef``, before any stage Tcl, on every PDK.
- :func:`deck_result` -- the measured half: for a completed gf180mcu 7T/9T
  5 V route with a ``Metal3`` split, the seven deck rules the reported run
  tripped (:data:`SPLIT_CUTS_DRC_RULES`) on the final merged GDS through
  :func:`klayout_tools.drc.run_drc`, counted in ``power.split_cuts_drc``.

Lives outside ``place_and_route.py`` to keep that file under its size
ceiling (the ``place_and_route_deck_warnings.py`` precedent).
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from .lef_header import parse_lef_header
from .place_and_route_deck_warnings import (
    GF180MCU_DECK,
    GF180MCU_MV_LIBRARIES,
    SPLIT_CUTS_DRC_RULES,
)
from .place_and_route_post_route import post_route_pass

#: The one split layer :func:`deck_result` is measured for: the ORFS
#: ``-split_cuts {Metal3 0.128}`` tuning, whose adjacent stacks (Via2, Via3)
#: are the layers :data:`SPLIT_CUTS_DRC_RULES` name. Any other split layer
#: touches stacks those rules do not cover, so it is reported ``not_checked``.
SPLIT_CUTS_SCOPE_LAYER = "Metal3"

_PITCH_WARNING = "split_cuts pitch warning (issue #9239): "

#: ``(rule name, [(cut width, cut height), ...])`` for one ``VIARULE ... GENERATE``.
_Candidates = list[tuple[str, list[tuple[Decimal, Decimal]]]]
#: Candidate rules keyed by the two routing layers they connect (lower-cased).
_Cuts = dict[frozenset[str], _Candidates]

_COMMENT_RE = re.compile(r"#[^\n]*")
#: A top-level ``LAYER <name>`` block header (a ``LAYER <name> ;`` statement
#: never matches: its ``;`` is not whitespace), in declaration order.
_LAYER_HEADER_RE = re.compile(r"^[ \t]*LAYER[ \t]+(\S+)[ \t]*$", re.MULTILINE)
#: ``VIARULE <name> GENERATE``: the only via-rule kind ``pdngen`` generates from.
_VIARULE_GENERATE_RE = re.compile(
    r"^[ \t]*VIARULE[ \t]+(\S+)[ \t]+GENERATE[ \t]*$\n(.*?)^[ \t]*END[ \t]+\1[ \t]*$",
    re.MULTILINE | re.DOTALL,
)
_LAYER_STATEMENT_RE = re.compile(r"\bLAYER[ \t]+(\S+)[ \t]*;")
_RECT_RE = re.compile(
    r"\bRECT[ \t]+([-+0-9.eE]+)[ \t]+([-+0-9.eE]+)[ \t]+([-+0-9.eE]+)[ \t]+"
    r"([-+0-9.eE]+)[ \t]*;"
)


def _fmt(value: Decimal | float | str) -> str:
    """``0.26``/``0.005``/``10`` without a trailing zero or exponent."""
    return f"{Decimal(str(value)).normalize():f}"


def _routing_stack(clean: str, types: dict[str, str | None]) -> list[str]:
    """Routing layer names in declaration order (bottom to top)."""
    return [
        match.group(1)
        for match in _LAYER_HEADER_RE.finditer(clean)
        if types.get(match.group(1).lower()) == "ROUTING"
    ]


def _via_rule_cuts(clean: str, types: dict[str, str | None]) -> _Cuts:
    """Every cut ``RECT`` of every ``VIARULE ... GENERATE`` block, keyed by
    the routing layers it connects; the cut layer is whichever ``LAYER``
    section is not routing, so the LEF reference's statement order (bottom,
    cut, top) and gf180mcu's (bottom, top, cut) read the same."""
    cuts: _Cuts = {}
    for name, body in _VIARULE_GENERATE_RE.findall(clean):
        routing: list[str] = []
        sizes: list[tuple[Decimal, Decimal]] = []
        sections = list(_LAYER_STATEMENT_RE.finditer(body))
        for index, section in enumerate(sections):
            end = (
                sections[index + 1].start() if index + 1 < len(sections) else len(body)
            )
            if types.get(section.group(1).lower()) == "ROUTING":
                routing.append(section.group(1).lower())
                continue
            for rect in _RECT_RE.finditer(body[section.end() : end]):
                x0, y0, x1, y1 = (Decimal(token) for token in rect.groups())
                sizes.append((x1 - x0, y1 - y0))
        if len(routing) == 2:
            cuts.setdefault(frozenset(routing), []).append((name, sizes))
    return cuts


def _find(stack: list[str], name: str) -> int | None:
    """Index of ``name`` in ``stack``, matching case-insensitively."""
    lowered = [layer.lower() for layer in stack]
    return lowered.index(name.lower()) if name.lower() in lowered else None


def _stack_entry(bottom: str, top: str) -> dict[str, Any]:
    return dict(
        layers=[bottom, top], status="unavailable", cut_um=None, rules=[], reason=None
    )


def _span_problem(stack: list[str], lower: str, upper: str, split: str) -> str | None:
    """Why the split's adjacent stacks cannot be located, or ``None``."""
    lo, hi, k = (_find(stack, layer) for layer in (lower, upper, split))
    if lo is None or hi is None:
        missing = [layer for layer in (lower, upper) if _find(stack, layer) is None]
        state = (
            "are not routing layers" if len(missing) > 1 else "is not a routing layer"
        )
        return f"{' and '.join(missing)} {state} in the tech LEF"
    if k is None:
        return f"split layer {split} is not a routing layer in the tech LEF"
    if not lo <= k <= hi:
        return (
            f"split layer {split} is outside the {lower}-{upper} span, so no via "
            "stack of this connection touches it"
        )
    return None


def _stack_check(
    bottom: str, top: str, candidates: _Candidates, pitch: Decimal
) -> dict[str, Any]:
    """Resolve one adjacent stack's cut size and compare ``pitch`` to it.
    Which candidate ``pdngen`` generates depends on the strap geometry, so
    every candidate's cut ``RECT`` must agree before the stack is ``ok``."""
    entry = _stack_entry(bottom, top)
    names = sorted({name for name, _ in candidates})
    sizes = {size for _, rule_sizes in candidates for size in rule_sizes}
    if not candidates:
        entry["reason"] = (
            f"the tech LEF has no VIARULE GENERATE that connects {bottom} and {top}"
        )
    elif not sizes:
        entry["reason"] = (
            f"VIARULE {', '.join(names)} connects {bottom} and {top} but "
            "declares no cut RECT"
        )
    elif len(sizes) > 1:
        entry["status"] = "ambiguous"
        cited = ", ".join(
            f"{name}: {_fmt(size[0])} x {_fmt(size[1])} um"
            for name, rule_sizes in candidates
            for size in rule_sizes
        )
        entry["reason"] = (
            f"candidate via rules disagree on the cut size ({cited}); which one "
            "pdngen generates depends on the strap geometry"
        )
    else:
        width, height = sizes.pop()
        entry.update(cut_um=[width, height], rules=names)
        entry["status"] = "overlap" if pitch < width or pitch < height else "ok"
    return entry


def _stack_checks(
    stack: list[str], rules: _Cuts, lower: str, upper: str, split: str, pitch: Decimal
) -> list[dict[str, Any]]:
    problem = _span_problem(stack, lower, upper, split)
    if problem is not None:
        return [{**_stack_entry(lower, upper), "reason": problem}]
    lo, hi, k = (_find(stack, layer) for layer in (lower, upper, split))
    assert lo is not None and hi is not None and k is not None  # located above
    checks = []
    for neighbour in (k - 1, k + 1):
        if not lo <= neighbour <= hi:  # outside the connection's span
            continue
        bottom, top = sorted((stack[neighbour], stack[k]), key=stack.index)
        key = frozenset((bottom.lower(), top.lower()))
        checks.append(_stack_check(bottom, top, rules.get(key, []), pitch))
    return checks


def _head(connect: dict[str, Any]) -> dict[str, Any]:
    """The request echo every pitch warning opens with."""
    lower, upper = connect["layers"]
    split = connect["split_cuts"]
    return {
        "layers": [lower, upper],
        "split_layer": split["layer"],
        "width_um": split["width_um"],
    }


def _diagnose(
    connect: dict[str, Any], stack: list[str], rules: _Cuts, grid: Decimal | None
) -> dict[str, Any]:
    split = connect["split_cuts"]
    lower, upper = connect["layers"]
    pitch = Decimal(str(split["width_um"]))
    return {
        **_head(connect),
        "stacks": _stack_checks(stack, rules, lower, upper, split["layer"], pitch),
        "grid_um": grid,
        # Exact decimal remainder: an off-grid pitch cannot round onto it.
        "grid_status": (
            "unavailable"
            if grid is None
            else "on_grid"
            if pitch % grid == 0
            else "off_grid"
        ),
    }


def diagnose_split_cuts(connects: list[dict[str, Any]], lef_text: str) -> list[dict]:
    """Per tuned ``connects[]`` entry (those carrying ``split_cuts``, in
    request order) the pitch diagnostics derived from the tech LEF ``text``:
    ``_head`` plus ``stacks`` -- ``{"layers": [bottom, top], "status",
    "cut_um": [w, h] | None, "rules": [VIARULE names], "reason"}`` for each
    via stack adjacent to the split layer inside the connection's span --
    and ``grid_um``/``grid_status``. A stack's ``status`` is ``"overlap"``
    (the pitch is below the resolved cut), ``"ok"``, ``"ambiguous"``
    (candidate rules disagree) or ``"unavailable"`` (``reason`` says why).
    The grid comparison is exact decimal arithmetic on the request's own
    literal, so an off-grid pitch cannot round onto the grid.
    """
    header = parse_lef_header(lef_text)
    clean = _COMMENT_RE.sub("", lef_text)
    types = {layer["name"].lower(): layer["type"] for layer in header["layers"]}
    grid_um = header["manufacturing_grid_um"]
    grid = None if grid_um is None else Decimal(str(grid_um))
    stack, rules = _routing_stack(clean, types), _via_rule_cuts(clean, types)
    return [
        _diagnose(connect, stack, rules, grid)
        for connect in connects
        if connect.get("split_cuts") is not None
    ]


def _applied(diagnostic: dict[str, Any]) -> str:
    lower, upper = diagnostic["layers"]
    split = diagnostic["split_layer"]
    return (
        f"request.power.connects entry {lower}-{upper} applies "
        f"add_pdn_connect -split_cuts {{{split} {diagnostic['width_um']}}}"
    )


def _overlap_warning(diagnostic: dict[str, Any]) -> str:
    citing = "; ".join(
        f"{bottom}-{top}: {_fmt(stack['cut_um'][0])} x {_fmt(stack['cut_um'][1])} um "
        f"cut ({', '.join(stack['rules'])})"
        for stack in diagnostic["stacks"]
        if stack["status"] == "overlap"
        for bottom, top in (stack["layers"],)
    )
    return (
        _PITCH_WARNING
        + _applied(diagnostic)
        + f"; the requested pitch {diagnostic['width_um']} um is below the tech LEF "
        "via-rule cut size, so pdngen emits overlapping cuts (negative cut "
        f"spacing) -- {citing}; use a pitch at or above the cut size, or omit "
        "split_cuts so pdngen emits ordinary via arrays"
    )


def _grid_warning(diagnostic: dict[str, Any]) -> str:
    grid = _fmt(diagnostic["grid_um"])
    return (
        _PITCH_WARNING
        + _applied(diagnostic)
        + f"; the requested pitch {diagnostic['width_um']} um is not a multiple of the "
        f"tech LEF MANUFACTURINGGRID {grid} um, so pdngen places the split vias "
        f"and their landing metal off the manufacturing grid; use a multiple of "
        f"{grid} um, or omit split_cuts so pdngen emits ordinary via arrays"
    )


def _unresolved_warning(diagnostic: dict[str, Any]) -> str | None:
    notes = [
        f"{stack['layers'][0]}-{stack['layers'][1]} stack: {stack['reason']}"
        for stack in diagnostic["stacks"]
        if stack["status"] in ("ambiguous", "unavailable")
    ]
    if diagnostic["grid_status"] == "unavailable":
        notes.append("manufacturing grid: the tech LEF declares no MANUFACTURINGGRID")
    if not notes:
        return None
    return (
        _PITCH_WARNING
        + _applied(diagnostic)
        + "; could not verify the pitch against the tech LEF -- "
        + "; ".join(notes)
        + "; run klt drc on gds_path for the verdict"
    )


def _warnings_for(diagnostic: dict[str, Any]) -> list[str]:
    """Overlap first, then the grid, then whatever could not be checked."""
    warnings = []
    if any(stack["status"] == "overlap" for stack in diagnostic["stacks"]):
        warnings.append(_overlap_warning(diagnostic))
    if diagnostic["grid_status"] == "off_grid":
        warnings.append(_grid_warning(diagnostic))
    unresolved = _unresolved_warning(diagnostic)
    if unresolved is not None:
        warnings.append(unresolved)
    return warnings


def input_warnings(power: dict[str, Any] | None, tech_lef: str) -> list[str]:
    """``warnings[]`` entries for every effective ``power.connects[]`` entry
    that carries ``split_cuts`` (explicit or preset-resolved -- the same
    validated block by now). ``[]`` without ``request.power`` or a split.

    Up to three entries per tuned connect, in this order: the pitch is below
    a resolved cut on an adjacent stack; the pitch is off the manufacturing
    grid; a check could not be made (no generate rule or cut ``RECT``, the
    candidate rules disagree, the split touches no stack of this connect, no
    grid is declared, the tech LEF is unreadable). A split whose every check
    passes is silent.
    """
    if power is None:
        return []
    tuned = [connect for connect in power["connects"] if connect.get("split_cuts")]
    if not tuned:
        return []
    try:
        with open(tech_lef, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        return [
            _PITCH_WARNING
            + _applied(_head(connect))
            + "; could not verify the pitch against the tech LEF -- tech LEF "
            f"could not be read ({exc.strerror}); run klt drc on gds_path for "
            "the verdict"
            for connect in tuned
        ]
    diagnostics = diagnose_split_cuts(tuned, text)
    return [
        warning for diagnostic in diagnostics for warning in _warnings_for(diagnostic)
    ]


def _unmeasured() -> dict[str, Any]:
    """The block before anything ran: ``violation_count`` is ``None`` because
    no count exists yet, never a fabricated ``0``."""
    return {
        "deck": GF180MCU_DECK,
        "status": "not_checked",
        "reason": None,
        "violation_count": None,
        "rules_selected": list(SPLIT_CUTS_DRC_RULES),
        "rules_checked": [],
        "rule_counts": {},
    }


def _fill(result: dict[str, Any], report: dict[str, Any]) -> None:
    checked = [
        rule
        for rule in SPLIT_CUTS_DRC_RULES
        if rule in report["coverage"]["rules_checked"]
    ]
    counts = {rule: report["rule_counts"].get(rule, 0) for rule in checked}
    total = sum(counts.values())
    result.update(
        rules_checked=checked,
        rule_counts=counts,
        violation_count=total if checked else None,
    )
    if total:
        result["status"] = "violations"
    elif len(checked) == len(SPLIT_CUTS_DRC_RULES):
        result["status"] = "clean_partial"
    else:
        unchecked = [rule for rule in SPLIT_CUTS_DRC_RULES if rule not in checked]
        result["reason"] = (
            f"{len(unchecked)} of the {len(SPLIT_CUTS_DRC_RULES)} selected rules did "
            f"not run on gds_path ({', '.join(unchecked)}: layer absent or grid not "
            "representable), so the zero count is not a clean verdict; run klt drc "
            f"--deck {GF180MCU_DECK} on gds_path"
        )


def deck_result(
    cell_library: str,
    power: dict[str, Any] | None,
    gds_path: str | None,
    top: str,
) -> dict[str, Any] | None:
    """``power.split_cuts_drc`` for one run, or ``None`` when nothing applies:
    no ``request.power``, no effective ``split_cuts``, no merged GDS (every
    stage before ``"route"``), or a cell library outside the gf180mcu 7T/9T
    5 V pair the selected rules were measured on.

    The seven :data:`SPLIT_CUTS_DRC_RULES` run on the merged ``gds_path``'s
    ``top`` cell through :func:`klayout_tools.drc.run_drc` with
    ``max_violations=0`` (counts only). ``status`` is ``"violations"`` when
    any rule counted a hit, ``"clean_partial"`` when all seven ran and
    counted none, and otherwise ``"not_checked"`` with a ``reason`` naming
    what was not covered -- a deck error included, since a check that did
    not run must never read as clean. ``violation_count`` is ``None``
    whenever no rule ran.
    """
    if power is None or gds_path is None or cell_library not in GF180MCU_MV_LIBRARIES:
        return None
    split_layers = {
        connect["split_cuts"]["layer"]
        for connect in power["connects"]
        if connect.get("split_cuts") is not None
    }
    if not split_layers:
        return None
    result = _unmeasured()
    outside = sorted(
        layer
        for layer in split_layers
        if layer.lower() != SPLIT_CUTS_SCOPE_LAYER.lower()
    )
    if outside:
        result["reason"] = (
            f"split layer {', '.join(outside)} is outside the measured scope of these "
            f"rules: they cover a {SPLIT_CUTS_SCOPE_LAYER} split (the Metal2-"
            f"{SPLIT_CUTS_SCOPE_LAYER} and {SPLIT_CUTS_SCOPE_LAYER}-Metal4 stacks) "
            f"only; run klt drc --deck {GF180MCU_DECK} on gds_path"
        )
        return result
    with post_route_pass("split_cuts_drc"):  # named while it runs (#11743)
        try:
            from . import drc  # local: only this check needs the DRC engine

            report = drc.run_drc(
                gds_path,
                GF180MCU_DECK,
                top=top,
                rules=list(SPLIT_CUTS_DRC_RULES),
                max_violations=0,
            )
        except Exception as exc:  # the deck is advisory: never fail the route
            result["reason"] = f"deck error: {exc}"
            return result
        _fill(result, report)
    return result


def attach(
    power_info: dict[str, Any],
    cell_library: str,
    power: dict[str, Any] | None,
    gds_path: str | None,
    top: str,
) -> None:
    """Set ``power_info["split_cuts_drc"]`` on the response's ``power`` echo:
    the :func:`deck_result` block, or ``None`` when nothing applies, so the
    key is always present like every other ``power`` member."""
    power_info["split_cuts_drc"] = deck_result(cell_library, power, gds_path, top)
