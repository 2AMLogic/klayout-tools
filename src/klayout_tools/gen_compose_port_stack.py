"""Via-stack sizing and ladder progression helpers for ``gen_compose_port_search``.

Split out of :mod:`~.gen_compose_port_search` so both modules stay well under
the 500-line per-file size ratchet. Pure sizing, ladder slicing, and failure
formatting -- no KLayout ``db`` dependency.
"""

from __future__ import annotations

import math
from typing import Any, NamedTuple, NoReturn

from .decks import UnknownDeckError, get_deck, get_nominal_dbu
from .gen import GenError
from .gen_compose_base import GenComposeError, LayerRuleError
from .gen_compose_routing import pdk_family
from .gen_compose_via_cuts import _array_extra_um, _stack_sizes, landing_pad_half_dbu
from .gen_layer_params import mfg_grid_um

_LayerPair = tuple[int, int]
_ViaHop = tuple[_LayerPair, _LayerPair, _LayerPair]


class _LayerFailure(NamedTuple):
    evaluated: int
    truncated: bool
    step: int
    counts: dict[str, int]
    samples: dict[str, list[str]]


def _min_spacing_um(variant: str, layer: _LayerPair) -> float:
    """Tightest plain ``space`` rule (um) on ``layer``; ``0.0`` if none."""
    try:
        family = pdk_family(variant)
        rules = get_deck(family)
        dbu_um = get_nominal_dbu(family)
    except (GenError, UnknownDeckError):
        return 0.0
    best = 0.0
    for rule in rules:
        if (
            rule.check == "space"
            and rule.layer == layer
            and rule.other_layer is None
            and rule.derived_layer is None
        ):
            best = max(best, rule.threshold_dbu * dbu_um)
    return best


def _array_pitches_um(
    variant: str,
    cuts_um: dict[_LayerPair, float],
    array: tuple[int, int],
    dbu_um: float,
) -> dict[_LayerPair, float]:
    """Centre-to-centre pitch (um) of each via layer's cut array."""
    if array == (1, 1):
        return {}
    pitches: dict[_LayerPair, float] = {}
    for via, side in cuts_um.items():
        unit = 2 * (mfg_grid_um(pdk_family(variant), via) or dbu_um)
        raw = side + _min_spacing_um(variant, via)
        pitches[via] = math.ceil(raw / unit - 1e-9) * unit
    return pitches


def _layer_stack_footprint(
    variant: str,
    start_layer: _LayerPair,
    up_to_layer: _LayerPair,
    ladder: tuple[_ViaHop, ...],
    array: tuple[int, int],
    dbu: float,
    pad_override_um: float | None,
    minimal_ladder: bool,
) -> tuple[
    dict[_LayerPair, float],
    dict[_LayerPair, int],
    dict[_LayerPair, int],
    dict[_LayerPair, float],
    dict[_LayerPair, int],
]:
    try:
        hop_pads_um, cuts_um = _stack_sizes(
            variant, ladder, pad_override_um, minimal_ladder, (start_layer, up_to_layer)
        )
    except LayerRuleError as exc:
        raise GenComposeError(str(exc)) from exc
    pitches_um = _array_pitches_um(variant, cuts_um, array, dbu)
    pads_um: dict[_LayerPair, float] = {} if ladder else {start_layer: 0.0}
    pad_half: dict[_LayerPair, int] = {}
    cut_half: dict[_LayerPair, int] = {}
    for via, lower, upper in ladder:
        extra = _array_extra_um(array, pitches_um[via]) if pitches_um else 0.0
        for metal in (lower, upper):
            side = hop_pads_um[metal, via] + extra
            pads_um[metal] = max(pads_um.get(metal, 0.0), side)
            half = landing_pad_half_dbu(side, cuts_um[via], dbu)
            pad_half[metal] = max(pad_half.get(metal, 0), half)
        cut_half[via] = max(1, math.ceil((cuts_um[via] + extra) / (2 * dbu) - 1e-9))
    space_dbu = {
        pair: int(round(_min_spacing_um(variant, pair) / dbu))
        for pair in {**pad_half, **cut_half}
    }
    return pads_um, pad_half, cut_half, pitches_um, space_dbu


def _candidate_ladders(
    net_layer: _LayerPair, ladder: tuple[_ViaHop, ...]
) -> list[tuple[_LayerPair, tuple[_ViaHop, ...]]]:
    plans: list[tuple[_LayerPair, tuple[_ViaHop, ...]]] = [(net_layer, ladder)]
    if ladder and ladder[0][1] == net_layer:
        plans.extend((upper, ladder[i + 1 :]) for i, (_, _, upper) in enumerate(ladder))
    return plans


def _raise_no_landing(
    name: str,
    up_to: str,
    dbu: float,
    failures: list[tuple[_LayerPair, _LayerFailure]],
    truncated: bool,
) -> NoReturn:
    net_layer, primary = failures[0]
    if not any(failure.evaluated for _, failure in failures):
        raise GenComposeError(
            f"ports_from_labels: no candidate landing point for port '{name}' on "
            f"layer {net_layer[0]}/{net_layer[1]}: no grid point at "
            f"grid_um={primary.step * dbu:g} falls inside the net shapes and the "
            "net has no shape to place a fallback point in -- lower access.grid_um "
            "or check the net's geometry"
        )
    summary = ", ".join(f"{k}: {v}" for k, v in primary.counts.items())
    detail_lines = "; ".join(s for samples in primary.samples.values() for s in samples)
    higher = "".join(
        f"; higher layer {layer[0]}/{layer[1]}: "
        f"{failure.evaluated} candidate(s) rejected ("
        + ", ".join(f"{k}: {v}" for k, v in failure.counts.items())
        + ")"
        for layer, failure in failures[1:]
    )
    raise GenComposeError(
        f"ports_from_labels: no legal landing for port '{name}' on layer "
        f"{net_layer[0]}/{net_layer[1]} up to '{up_to}' -- "
        f"{primary.evaluated} candidate(s) rejected ({summary})"
        + (f". e.g. {detail_lines}" if detail_lines else "")
        + higher
        + (" [candidate cap reached]" if truncated else "")
    )


def _landing_result(
    x: int,
    y: int,
    dbu: float,
    label_xy: tuple[int, int],
    start_layer: _LayerPair,
    access: dict[str, Any],
    ladder: tuple[_ViaHop, ...],
    pads_um: dict[_LayerPair, float],
    pitches_um: dict[_LayerPair, float],
    evaluated: int,
    truncated: bool,
    *,
    grid_step_um: float,
) -> dict[str, Any]:
    array = access["via_array"]
    return {
        "x_um": x * dbu,
        "y_um": y * dbu,
        "grid_step_um": grid_step_um,
        "distance_from_label_um": math.hypot(
            x * dbu - label_xy[0] * dbu, y * dbu - label_xy[1] * dbu
        ),
        "layer": {"layer": start_layer[0], "datatype": start_layer[1]},
        "up_to": access["up_to"],
        "via_count": len(ladder) * array[0] * array[1],
        "via_array": list(array),
        "via_pitch_um": {
            f"{via[0]}/{via[1]}": pitch for via, pitch in pitches_um.items()
        },
        "pad_sides_um": {
            f"{pair[0]}/{pair[1]}": side for pair, side in pads_um.items()
        },
        "pad_side_um": pads_um.get(start_layer, 0.0),
        "candidates_evaluated": evaluated,
        "truncated": truncated,
    }
