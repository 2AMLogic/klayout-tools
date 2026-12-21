"""Antenna-ratio limits, per-gate accumulation, verdicts and coverage for ERC."""

from __future__ import annotations

from typing import Any

from . import erc_antenna_gf180mcu as _gf180
from .coverage import build_check_coverage, work_id
from .erc_antenna_names import match_antenna_layers
from .erc_spec import ErcError

#: The stable ``coverage`` skip reason for every non-gate antenna level of a
#: ``findings_only`` run (issue #2219): the caller asked for the
#: ``erc_findings`` read only, so the per-gate accumulation those verdicts
#: are derived from was never performed. A *requested*-work skip in exactly
#: the sense :data:`REASON_MISSING_ANTENNA_PDK` already is -- both are the
#: caller declining to supply what the antenna half needs -- so it lands in
#: ``skipped`` rather than ``inapplicable``. See :func:`~klayout_tools.erc.run_erc`.
REASON_FINDINGS_ONLY = "findings_only"

#: ``coverage.inapplicable`` reason (issue #2896): the cell has no transistor
#: gate, so the antenna half has nothing to grade.
REASON_NO_GATES = "no_gates"

#: The skip reason for a level that could have been graded had ``--pdk``
#: named a PDK with an antenna-ratio table (or named one at all), or had the
#: spec's ``antenna_limits`` carried an entry for its layer (issue #4090).
REASON_MISSING_ANTENNA_PDK = "missing_antenna_pdk"


def _antenna_skip_reason(pdk: str | None, findings_only: bool) -> str:
    """Why a non-gate ``levels[]`` entry came back ungraded, as the stable
    ``coverage.skipped[].reason`` token for it."""
    if findings_only:
        return REASON_FINDINGS_ONLY
    return REASON_MISSING_ANTENNA_PDK if pdk is None else "missing_antenna_limit"


def _counted_antenna_records(
    gates: list[dict[str, Any]], reason: str, checked_count: int, omit_tables: bool
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Each gate has one reference, and all unchecked non-reference levels
    share the run's skip reason. The groups partition those two sets."""
    skipped_count = sum(len(gate["levels"]) - 1 for gate in gates) - checked_count
    skip_id = work_id("antenna") if omit_tables else work_id("antenna", "levels")
    reference = "gate_reference_level" if omit_tables else "gate_reference_levels"
    skipped = (
        [{"id": skip_id, "reason": reason, "count": skipped_count}]
        if skipped_count
        else []
    )
    return skipped, [
        {
            "id": work_id("antenna", reference),
            "reason": "gate_reference_level",
            "count": len(gates),
        }
    ]


def _antenna_coverage(
    gates: list[dict[str, Any]],
    pdk: str | None,
    findings_only: bool = False,
    omit_tables: bool = False,
    compact: bool = False,
) -> dict[str, Any]:
    """Count skipped and reference work for graded runs and collapsed modes.

    A gate carrying ``antenna_exemption`` (issue #9453, a declared supply
    net) is neither checked nor skipped: all of its levels are one
    ``inapplicable`` record per gate, so the exemption is disclosed and
    never makes an otherwise complete run partial."""
    checked = []
    if not findings_only:
        checked = [
            work_id("antenna", gate["gate_id"], level["layer"])
            for gate in gates
            if "antenna_exemption" not in gate
            for level in gate["levels"][1:]
            if level["verdict"] in {"pass", "violate"}
        ]
    skipped: list[dict[str, Any]] = []
    inapplicable: list[dict[str, Any]] = [
        {
            "id": work_id("antenna", gate["gate_id"]),
            "reason": gate["antenna_exemption"]["reason"],
            "count": len(gate["levels"]),
        }
        for gate in gates
        if "antenna_exemption" in gate
    ]
    graded = [gate for gate in gates if "antenna_exemption" not in gate]
    reason = _antenna_skip_reason(pdk, findings_only)
    if not gates:
        # (issue #2896) Nothing to accumulate against: inapplicable, not
        # skipped -- no antenna work was requested that failed to run.
        inapplicable.append({"id": work_id("antenna"), "reason": REASON_NO_GATES})
    elif graded and (checked or omit_tables or compact):
        skipped, counted = _counted_antenna_records(
            graded, reason, len(checked), omit_tables
        )
        inapplicable.extend(counted)
    else:
        for gate in graded:
            for index, level in enumerate(gate["levels"]):
                identity = work_id("antenna", gate["gate_id"], level["layer"])
                if index == 0:
                    inapplicable.append(
                        {"id": identity, "reason": "gate_reference_level"}
                    )
                else:
                    skipped.append({"id": identity, "reason": reason})
    return {
        "scope": "antenna",
        **build_check_coverage(
            checked=checked, skipped=skipped, inapplicable=inapplicable
        ),
    }


#: Real sky130 antenna-ratio limits ("MAX_EGAR" -- the maximum effective-
#: area/gate-area ratio *without* an antenna diode), transcribed from the
#: official SkyWater sky130 antenna-rule table for the 5-metal "S8D" stack
#: option:
#: https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/table-Ia-antenna-rules-s8d.csv
#: -- each value is that table's own "Max EA/A w/o diode" column for the
#: named rule id (fetched 2026-08-12 via `gh search code` against
#: `google/skywater-pdk`, the canonical SkyWater sky130 PDK repository).
#:
#: Verified stack-invariant for every role below: the poly/licon1/li1/mcon/
#: met1/via1/met2 limits are identical across every sky130 metal-stack
#: option table checked (S8D, S8P/SP8P/S8P-10R, S8TM/S8TMC/S8TMA-5R,
#: S8P12/S8PIR/S8PF-10R, S8TNV-5R -- `docs/rules/antenna/table-I{a,e,c,g,b}-
#: antenna-rules-*.csv`), so this one table applies to every sky130 stack
#: variant, not just S8D specifically. met3-and-above limits are
#: intentionally not transcribed here -- a candidate follow-on, not a
#: silent omission (matching `decks/sky130.py`'s own convention of calling
#: out every deliberately-uncovered rule rather than pretending full
#: coverage). Not because the limit varies: every published upper-metal
#: row is 400 in "Max EA/A w/o diode", the same as met1/met2. What varies
#: by stack option is the tables' `FLT` column (the final layer thickness
#: in um per `docs/rules/antenna/definitions.csv` -- not a ratio; it turns
#: a perimeter into an etched sidewall area) and which upper-metal rows a
#: stack publishes under which rule id (S8D names its met3 row `.indm.1`;
#: only the S8P/S8P12 tables publish rows above met3, and S8P12's
#: `met5.1` row is described as Met4). `klt erc` cannot tell which stack
#: option a layout was fabricated for, so callers supply those limits per
#: spec through `antenna_limits` (issue #10217; docs/cli/erc.md, "Sky130
#: antenna-ratio limits").
#:
#: `licon1`/`mcon`/`via1` are kept here for citation completeness but are
#: never matched against a `stackup` role in practice: those are `klt erc`
#: *via* roles (see `_validate_vias`), not `stackup` roles, so they never
#: get a `levels[]` entry to attach a verdict to -- see the connectivity model in
#: `klayout_tools.erc`. The source table also treats them
#: as area-only "Horizontal" checks (`<via-layer> area/gate area`, no
#: perimeter term) rather than the perimeter-based "Vertical" checks the
#: `stackup` roles use, a distinction this connectivity-area-only model
#: does not represent either way.
_SKY130_ANTENNA_RATIO_MAX_EGAR: dict[str, tuple[float, str]] = {
    "poly": (50.0, ".poly.1"),
    "licon1": (3.0, ".licon.1"),
    "li1": (75.0, ".li.1"),
    "mcon": (3.0, ".mcon.1"),
    "met1": (400.0, ".met1.1"),
    "via1": (6.0, ".via.1"),
    "met2": (400.0, ".met2.1"),
}

_SKY130_ANTENNA_SOURCE_URL = (
    "https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/"
    "table-Ia-antenna-rules-s8d.csv"
)

#: IHP SG13G2 antenna-ratio limit (maximum cumulative metal area / gate area
#: *without* a protection diode), from IHP-Open-PDK v0.3.0
#: `ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/sg13g2_tech_default.json`
#: key `Ant_b` (= 200; the runset is `rule_decks/antenna.drc`, which checks
#: it cumulatively at Metal1..Metal5, TopMetal1 and TopMetal2). Fetched
#: 2026-10-17 from the local v0.3.0 snapshot.
#:
#: Only Ant.b is representable as a `levels[]` verdict. Ant.a (GatPoly over
#: field oxide), Ant.c (Cont/gate) and Ant.d (cumulative via/gate) are not:
#: the gate role is never graded and cont/via are `vias[]` roles, not
#: `stackup` roles (same reason sky130's licon1/mcon/via1 never get a
#: verdict). Ant.e/Ant.f (the with-diode limits, 20000 and 500) are not used
#: because `klt erc` does not model protection diodes, so the conservative
#: "w/o diode" limit applies, as for sky130.
_SG13G2_ANTENNA_RATIO_MAX_EGAR: dict[str, tuple[float, str]] = {
    "Metal1": (200.0, "Ant_b"),
    "Metal2": (200.0, "Ant_b"),
    "Metal3": (200.0, "Ant_b"),
    "Metal4": (200.0, "Ant_b"),
    "Metal5": (200.0, "Ant_b"),
    "TopMetal1": (200.0, "Ant_b"),
    "TopMetal2": (200.0, "Ant_b"),
}

_SG13G2_ANTENNA_SOURCE_URL = (
    "https://github.com/IHP-GmbH/IHP-Open-PDK/blob/v0.3.0/ihp-sg13g2/"
    "libs.tech/klayout/tech/drc/rule_decks/sg13g2_tech_default.json"
)

#: PDK name -> (role name -> (limit, source rule id)) lookup for `--pdk`.
#: sky130, ihp-sg13g2, gf180mcu; sg13cmos5l/asap7 are candidate follow-ons.
_ANTENNA_LIMITS_BY_PDK: dict[str, dict[str, tuple[float, str]]] = {
    "sky130": _SKY130_ANTENNA_RATIO_MAX_EGAR,
    "ihp-sg13g2": _SG13G2_ANTENNA_RATIO_MAX_EGAR,
    "gf180mcu": _gf180.ANTENNA_RATIO_MAX_EGAR,
}

_ANTENNA_SOURCE_URL_BY_PDK: dict[str, str] = {
    "sky130": _SKY130_ANTENNA_SOURCE_URL,
    "ihp-sg13g2": _SG13G2_ANTENNA_SOURCE_URL,
    "gf180mcu": _gf180.ANTENNA_SOURCE_URL,
}

#: Tail of `levels[].antenna_ratio_source`: the limit used (always no-diode).
_ANTENNA_SOURCE_NOTE_BY_PDK: dict[str, str] = {
    "sky130": "'Max EA/A w/o diode' column",
    "ihp-sg13g2": "IHP-Open-PDK v0.3.0, w/o-diode limit",
    "gf180mcu": _gf180.ANTENNA_SOURCE_NOTE,
}


def _resolve_antenna_limits(pdk: str | None) -> dict[str, tuple[float, str]] | None:
    """Resolve ``--pdk`` to its antenna-ratio limit table.

    Returns ``None`` when ``pdk`` is ``None`` -- antenna ratios are still
    computed and reported on every level (see ``run_erc``), just with no
    PDK limit to compare against, so every level's ``verdict`` comes back
    ``"unchecked"``.

    Raises :class:`ErcError` for an unrecognised ``pdk`` name, matching
    ``klt drc``'s own ``--deck`` convention: an unknown name is a clean
    exit-1 error (not an argparse usage error), checked eagerly before any
    layout is even loaded.
    """
    if pdk is None:
        return None
    limits = _ANTENNA_LIMITS_BY_PDK.get(pdk)
    if limits is None:
        raise ErcError(
            f"unknown --pdk {pdk!r} (supported: "
            f"{', '.join(sorted(_ANTENNA_LIMITS_BY_PDK))})"
        )
    return limits


def _merge_antenna_limits(
    pdk_limits: dict[str, tuple[float, str]] | None,
    pdk: str | None,
    spec_limits: list[dict[str, Any]],
    stackup_names: list[str],
) -> dict[str, tuple[float, str]] | None:
    """Resolve PDK limits by stackup name, then apply the spec's overrides."""
    merged: dict[str, tuple[float, str]] = {}
    if pdk_limits is not None and pdk is not None:
        rules = match_antenna_layers(pdk_limits, stackup_names[1:], pdk)
        for layer, (value, rule_id) in rules.items():
            merged[layer] = (
                value,
                f"{_ANTENNA_SOURCE_URL_BY_PDK[pdk]} rule {rule_id!r}, "
                f"{_ANTENNA_SOURCE_NOTE_BY_PDK[pdk]}",
            )
    for i, entry in enumerate(spec_limits):
        merged[entry["layer"]] = (
            entry["max_ratio"],
            f"spec antenna_limits[{i}]: {entry['source']}",
        )
    return merged or None


def _antenna_remedy(
    levels: list[dict[str, Any]], index: int, net: str | None
) -> dict[str, Any]:
    """``levels[].remedy`` for a single ``verdict: "violate"`` level (issue
    #908, epic #713 Phase 3 -- "fix guidance"): recommend the standard
    antenna-violation fix -- diode insertion or layer jumping -- naming the
    specific net and layer, so the violation is directly actionable rather
    than just flagged.

    Layer jumping is recommended only when both hold:

    - **the violation is layer-local**: the immediately preceding
      ``stackup`` level (``levels[index - 1]``, when one exists) does *not*
      itself violate. When a lower level already violates, that excess is
      already baked into every level above it (``cumulative_area_um2``
      only ever grows going up the stackup) -- redistributing this net's
      routing to an adjacent layer cannot undo a violation that originated
      lower down, so jumping is not a real fix there.
    - **an adjacent stackup level has margin**: either neighbour
      (``levels[index - 1]`` or ``levels[index + 1]``, whichever exists)
      reports ``verdict == "pass"`` -- i.e. it has headroom under its own
      limit, so shifting more of this net's routing onto that layer is a
      real option. The higher neighbour is preferred when both qualify
      (continuing the route forward, onto the next fabrication step, is
      the more common real remedy); the lower neighbour is used when only
      it has margin (e.g. the violating level is the last in the stackup).

    Every other case falls back to diode insertion -- the general-purpose
    remedy (an antenna diode bleeds off accumulated charge regardless of
    which layer is at fault), used whenever the layer-jumping
    preconditions above are not met.
    """
    level = levels[index]
    layer = level["layer"]
    ratio = level["antenna_ratio"]
    limit = level["antenna_ratio_max"]
    # `net` is `None` for an unlabelled gate (see `gates[].net`) -- name it
    # in prose rather than interpolating the bare Python `None` repr.
    net_desc = f"net {net!r}" if net is not None else "this unlabelled net"

    lower = levels[index - 1] if index > 0 else None
    higher = levels[index + 1] if index + 1 < len(levels) else None

    layer_local = lower is None or lower["verdict"] != "violate"
    higher_margin = higher is not None and higher["verdict"] == "pass"
    lower_margin = lower is not None and lower["verdict"] == "pass"

    if layer_local and (higher_margin or lower_margin):
        target = higher if higher_margin else lower
        return {
            "type": "layer_jumping",
            "net": net,
            "layer": layer,
            "target_layer": target["layer"],
            "justification": (
                f"{net_desc} exceeds the antenna-ratio limit at {layer!r} "
                f"(ratio {ratio:.3g} > {limit:.3g}); {target['layer']!r} has "
                f"margin (ratio {target['antenna_ratio']:.3g} <= "
                f"{target['antenna_ratio_max']:.3g}) -- route more of this "
                f"net's connection through {target['layer']!r} instead of "
                f"continuing to accumulate area on {layer!r}"
            ),
        }

    if layer_local:
        reason = (
            "no adjacent stackup level has margin to absorb the excess "
            "routing (a layer-local violation with no jump target)"
        )
    else:
        reason = (
            "the violation is already present at the preceding stackup "
            f"level ({lower['layer']!r}), so it carries forward regardless "
            f"of how routing on {layer!r} is redistributed"
        )
    return {
        "type": "diode_insertion",
        "net": net,
        "layer": layer,
        "target_layer": None,
        "justification": (
            f"{net_desc} exceeds the antenna-ratio limit at {layer!r} "
            f"(ratio {ratio:.3g} > {limit:.3g}); {reason} -- insert an "
            f"antenna diode on this net at {layer!r} to bleed off "
            "accumulated charge"
        ),
    }


def _accumulated_levels(
    l2n: Any,
    net: Any,
    stackup: list[dict[str, Any]],
    layer_index: dict[str, int],
    gate_poly_region: Any,
    gate_area_um2: float,
    dbu2_um2: float,
    antenna_limits: dict[str, tuple[float, str]] | None,
) -> list[dict[str, Any]]:
    """One gate net's full ``levels[]``: the layer-by-layer accumulation of
    connected conductor area (Phase 1a), each non-gate level's antenna-ratio
    verdict against the resolved PDK limit (Phase 1b), and each violating
    level's remedy (Phase 3).

    This is ``klt erc``'s expensive inner loop -- one
    ``polygons_of_net(...).merged().area()`` per ``stackup`` role per gate
    net -- and the work a ``findings_only`` run skips entirely (issue
    #2219, see :func:`_skipped_accumulation_levels`). ``gate_poly_region``
    is the caller's already-merged gate-role region, reused as
    ``stackup[0]``'s own step region rather than re-extracted: the two are
    the same region by construction (same net, same layer index), so this
    is a free level off the walk.
    """
    levels: list[dict[str, Any]] = []
    cumulative_um2 = 0.0
    for i, entry in enumerate(stackup):
        if i == 0:
            step_region = gate_poly_region
        else:
            step_region = l2n.polygons_of_net(net, layer_index[entry["name"]]).merged()
        step_um2 = step_region.area() * dbu2_um2
        cumulative_um2 += step_um2

        # `cumulative_area_um2 / gate_area_um2` per docs/cli/erc.md's
        # own Phase-1a "Phase scope" note on what 1b delivers. The gate
        # role itself (i == 0) is never PDK-checked: its ratio is
        # trivially 1.0 (cumulative == gate area at that level), and
        # the source table's own poly rule measures a different
        # quantity entirely (poly perimeter, not cumulative connected
        # area) -- not something this area-only model computes.
        antenna_ratio = round(cumulative_um2 / gate_area_um2, 6)
        limit_entry = (
            None
            if i == 0 or antenna_limits is None
            else antenna_limits.get(entry["name"])
        )
        if limit_entry is not None:
            limit_value, antenna_ratio_source = limit_entry
            antenna_ratio_max: float | None = limit_value
            verdict = "violate" if antenna_ratio > limit_value else "pass"
        else:
            antenna_ratio_max = None
            antenna_ratio_source = None
            verdict = "unchecked"

        levels.append(
            {
                "layer": entry["name"],
                "step_area_um2": round(step_um2, 9),
                "cumulative_area_um2": round(cumulative_um2, 9),
                "antenna_ratio": antenna_ratio,
                "antenna_ratio_max": antenna_ratio_max,
                "antenna_ratio_source": antenna_ratio_source,
                "verdict": verdict,
            }
        )

    # Fix guidance (issue #908, epic #713 Phase 3) -- a second pass over
    # the now-complete `levels` list, since a remedy for level `i` may
    # look at `levels[i + 1]` (see `_antenna_remedy`). `None` for every
    # non-violating level (including every level when `pdk` was omitted,
    # since `verdict` is then always "unchecked").
    for i, level in enumerate(levels):
        level["remedy"] = (
            _antenna_remedy(levels, i, net.name or None)
            if level["verdict"] == "violate"
            else None
        )
    return levels


def _skipped_accumulation_levels(
    stackup: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One gate net's ``levels[]`` for a ``findings_only`` run (issue
    #2219): every role still enumerated, in fabrication order, but with
    every accumulated quantity ``null`` -- the accumulation those numbers
    come from was never performed.

    ``null`` rather than a plausible-looking ``0.0`` on purpose: a zero
    area is a real, checkable measurement ("nothing connects here") and is
    exactly the measurement ``erc.floating_gate`` keys off, so reporting it
    for work that never ran would make an un-accumulated report
    indistinguishable from a layout of entirely floating gates. Every
    level's ``verdict`` is ``"unchecked"`` and every one lands in
    ``coverage.skipped`` with reason :data:`REASON_FINDINGS_ONLY`, so the
    envelope says which antenna work was declined and why.
    """
    return [
        {
            "layer": entry["name"],
            "step_area_um2": None,
            "cumulative_area_um2": None,
            "antenna_ratio": None,
            "antenna_ratio_max": None,
            "antenna_ratio_source": None,
            "verdict": "unchecked",
            "remedy": None,
        }
        for entry in stackup
    ]


def _antenna_verdict(levels: list[dict[str, Any]]) -> str:
    """One gate's aggregate ``antenna_verdict`` (issue #1997).

    Only ``levels[1:]`` (the non-gate roles) count towards "graded"
    coverage: ``levels[0]`` (the gate role itself) is *always*
    ``"unchecked"`` by construction (see :func:`_accumulated_levels`), so
    its presence must never, on its own, downgrade an otherwise
    fully-graded gate to ``"pass_partial"``. Among the graded levels:
    ``"violate"`` wins outright regardless of coverage; absent a violation,
    ``"pass_partial"`` reports that at least one graded level passed but at
    least one other graded level's own role wasn't in the selected PDK's
    limit table (e.g. sky130's table has no met3-5 entries -- see "Sky130
    antenna-ratio limits" in docs/cli/erc.md) or ``--pdk`` was omitted
    entirely for some otherwise-checkable subset; plain ``"pass"`` only
    when every graded level was actually compared against a limit and none
    violated; ``"unchecked"`` when no graded level was ever compared at all
    (e.g. ``--pdk`` omitted, a ``findings_only`` run, or a single-role
    stackup).
    """
    graded_verdicts = {level["verdict"] for level in levels[1:]}
    if "violate" in graded_verdicts:
        return "violate"
    if "pass" in graded_verdicts:
        return "pass_partial" if "unchecked" in graded_verdicts else "pass"
    return "unchecked"
