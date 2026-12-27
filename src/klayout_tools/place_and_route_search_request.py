"""``request.utilization_search`` for ``klt place-and-route`` (issue #11291):
the opt-in density-frontier search's request validation and trial grid.

A utilization-floorplanned request names one ``floorplan.utilization_pct``.
Finding the smallest core that still routes and closes timing then means
running the flow at several densities and comparing the reports by hand.
``request.utilization_search`` makes that one declarative run: inclusive
utilization bounds, a step, an optional list of aspect ratios and gate
limits, evaluated per trial by :mod:`klayout_tools.place_and_route_search_gates`
and orchestrated by :mod:`klayout_tools.place_and_route_search`. Every other
request field -- netlist, PDK, constraints, seed -- is held fixed across
trials.

Everything here is shape validation: it raises :class:`PlaceAndRouteError`
before any OpenROAD process starts, and a request without the key returns
``None`` so the single-run contract is byte-identical. See
``docs/cli/place-and-route.md``, "Density-frontier search".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._jsonnum import is_finite_number, is_int
from .place_and_route_base import PlaceAndRouteError

#: The request key that opts a ``klt place-and-route`` request into the search.
REQUEST_KEY = "utilization_search"

_ALLOWED_KEYS = frozenset(
    {
        "min_pct",
        "max_pct",
        "step_pct",
        "tolerance_pct",
        "aspect_ratios",
        "max_trials",
        "gates",
    }
)

#: Utilizations are resolved to 1e-6 percentage points: every grid point,
#: refinement probe and trial name is exact at this many decimals.
PCT_DECIMALS = 6
RESOLUTION_PCT = 10**-PCT_DECIMALS

#: The most grid points a search may name, over all aspect ratios. Each is a
#: whole place-and-route run, so a larger grid is a typo.
MAX_GRID_POINTS = 1000

#: Gate limit keys accepted under ``utilization_search.gates``, in the
#: documented evaluation order of ``place_and_route_search_gates.GATE_ORDER``.
#: Each is optional; the defaults are :data:`DEFAULT_GATES`.
GATE_KEYS = (
    "max_route_drc_violations",
    "max_global_route_overflow",
    "min_setup_slack_ns",
    "min_hold_slack_ns",
    "max_transition_violations",
    "max_capacitance_violations",
)

#: Violation and overflow limits are counts: a negative ceiling is a typo.
_COUNT_GATES = frozenset(
    {
        "max_route_drc_violations",
        "max_global_route_overflow",
        "max_transition_violations",
        "max_capacitance_violations",
    }
)

#: Default gate limits: zero violations and zero overflow, 0 ns setup and hold.
DEFAULT_GATES: dict[str, float] = {
    "max_route_drc_violations": 0,
    "max_global_route_overflow": 0,
    "min_setup_slack_ns": 0,
    "min_hold_slack_ns": 0,
    "max_transition_violations": 0,
    "max_capacitance_violations": 0,
}


@dataclass(frozen=True)
class UtilizationSearchSpec:
    """The validated search: what varies between trials, and the gates."""

    min_pct: float
    max_pct: float
    step_pct: float
    tolerance_pct: float
    aspect_ratios: tuple[float, ...]
    max_trials: int | None
    gates: dict[str, float]


def _pct(value: Any, key: str) -> float:
    if not is_finite_number(value):
        raise PlaceAndRouteError(
            f"request.{REQUEST_KEY}.{key} must be a finite number (got {value!r})"
        )
    return float(value)


def _positive(value: Any, key: str) -> float:
    value = _pct(value, key)
    if value <= 0:
        raise PlaceAndRouteError(f"request.{REQUEST_KEY}.{key} must be > 0")
    return value


def _resolvable(value: Any, key: str) -> float:
    """A positive step or tolerance no finer than the search can resolve."""
    value = _positive(value, key)
    if value < RESOLUTION_PCT:
        raise PlaceAndRouteError(
            f"request.{REQUEST_KEY}.{key} must be >= {RESOLUTION_PCT:g} "
            f"(got {value:g}): utilizations resolve to {PCT_DECIMALS} decimals"
        )
    return value


def _grid_size(min_pct: float, max_pct: float, step_pct: float) -> tuple[int, bool]:
    """``(whole steps including min_pct, whether max_pct is appended)`` for
    :func:`grid_points`, computed without allocating the grid."""
    count = int((max_pct - min_pct) / step_pct) + 1
    return count, round_pct(min_pct + (count - 1) * step_pct) < max_pct


def _validate_aspect_ratios(raw: Any, floorplan: dict[str, Any]) -> tuple[float, ...]:
    where = f"request.{REQUEST_KEY}.aspect_ratios"
    if raw is None:
        # One aspect ratio: the floorplan's own, or OpenROAD's default.
        return (_positive(floorplan.get("aspect_ratio", 1.0), "aspect_ratio"),)
    if not isinstance(raw, list) or not raw:
        raise PlaceAndRouteError(f"{where} must be a non-empty array of numbers > 0")
    ratios = tuple(
        _positive(value, f"aspect_ratios[{index}]") for index, value in enumerate(raw)
    )
    duplicates = sorted({ratio for ratio in ratios if ratios.count(ratio) > 1})
    if duplicates:
        raise PlaceAndRouteError(
            f"{where} names aspect ratio(s) more than once: "
            + ", ".join(f"{ratio:g}" for ratio in duplicates)
        )
    return ratios


def _validate_gates(raw: Any) -> dict[str, float]:
    if raw is None:
        return dict(DEFAULT_GATES)
    where = f"request.{REQUEST_KEY}.gates"
    if not isinstance(raw, dict):
        raise PlaceAndRouteError(f"{where} must be a JSON object")
    unknown = sorted(set(raw) - set(GATE_KEYS))
    if unknown:
        raise PlaceAndRouteError(f"{where} has unknown key(s): {', '.join(unknown)}")
    gates = dict(DEFAULT_GATES)
    for key, value in raw.items():
        if not is_finite_number(value):
            raise PlaceAndRouteError(
                f"{where}.{key} must be a finite number (got {value!r})"
            )
        if key in _COUNT_GATES and value < 0:
            raise PlaceAndRouteError(f"{where}.{key} must be >= 0")
        gates[key] = float(value)
    return gates


def _validate_span(raw: dict[str, Any]) -> tuple[float, float, float, float]:
    """``(min_pct, max_pct, step_pct, tolerance_pct)``: inclusive bounds, a
    positive step, and an optional tolerance no coarser than the step."""
    where = f"request.{REQUEST_KEY}"
    min_pct = round_pct(_pct(raw.get("min_pct"), "min_pct"))
    max_pct = round_pct(_pct(raw.get("max_pct"), "max_pct"))
    if not 0 < min_pct <= max_pct <= 100:
        raise PlaceAndRouteError(
            f"{where} bounds must satisfy 0 < min_pct <= max_pct <= 100 "
            f"(got min_pct={min_pct:g}, max_pct={max_pct:g})"
        )
    step_pct = _resolvable(raw.get("step_pct"), "step_pct")
    tolerance_pct = raw.get("tolerance_pct")
    if tolerance_pct is None:
        tolerance_pct = step_pct
    elif _resolvable(tolerance_pct, "tolerance_pct") > step_pct:
        raise PlaceAndRouteError(
            f"{where}.tolerance_pct must be <= step_pct (a tolerance coarser "
            "than the grid adds no trial; omit it to search the grid alone)"
        )
    return min_pct, max_pct, step_pct, float(tolerance_pct)


def validate_utilization_search(
    request: dict[str, Any],
) -> UtilizationSearchSpec | None:
    """Validate ``request.utilization_search`` against the rest of the request.

    ``None`` when the key is absent. Raises :class:`PlaceAndRouteError` for a
    malformed search, for a request it cannot vary (a non-``utilization``
    floorplan, a ``target_stage`` short of ``route``) or for one it cannot
    combine with (``pdk.rebuild_corners``) -- before any engine starts.
    """
    if REQUEST_KEY not in request:
        return None
    raw = request[REQUEST_KEY]
    where = f"request.{REQUEST_KEY}"
    if not isinstance(raw, dict):
        raise PlaceAndRouteError(f"{where} must be a JSON object")
    unknown = sorted(set(raw) - _ALLOWED_KEYS)
    if unknown:
        raise PlaceAndRouteError(f"{where} has unknown key(s): {', '.join(unknown)}")

    floorplan = request.get("floorplan")
    if not isinstance(floorplan, dict) or floorplan.get("method") != "utilization":
        raise PlaceAndRouteError(
            f"{where} requires request.floorplan.method 'utilization' (it varies "
            "floorplan.utilization_pct and floorplan.aspect_ratio per trial)"
        )
    if request.get("target_stage", "route") != "route":
        raise PlaceAndRouteError(
            f"{where} requires target_stage 'route' (a candidate must complete "
            "detailed route and the corner sweep to pass)"
        )
    pdk = request.get("pdk")
    if isinstance(pdk, dict) and "rebuild_corners" in pdk:
        raise PlaceAndRouteError(
            f"{where} and request.pdk.rebuild_corners are mutually exclusive"
        )

    min_pct, max_pct, step_pct, tolerance_pct = _validate_span(raw)
    max_trials = raw.get("max_trials")
    if max_trials is not None and not (is_int(max_trials) and max_trials >= 1):
        raise PlaceAndRouteError(f"{where}.max_trials must be an integer >= 1")
    aspect_ratios = _validate_aspect_ratios(raw.get("aspect_ratios"), floorplan)
    points = sum(_grid_size(min_pct, max_pct, step_pct)) * len(aspect_ratios)
    if points > MAX_GRID_POINTS:
        raise PlaceAndRouteError(
            f"{where} names {points} grid points (more than "
            f"{MAX_GRID_POINTS}); raise step_pct or narrow the bounds"
        )
    return UtilizationSearchSpec(
        min_pct=min_pct,
        max_pct=max_pct,
        step_pct=step_pct,
        tolerance_pct=tolerance_pct,
        aspect_ratios=aspect_ratios,
        max_trials=max_trials,
        gates=_validate_gates(raw.get("gates")),
    )


def round_pct(value: float) -> float:
    # Kill binary float noise in `min + k * step` so equal grid points compare
    # equal and the trial directory name is stable.
    return round(value, PCT_DECIMALS)


def grid_points(spec: UtilizationSearchSpec) -> list[float]:
    """The requested-utilization grid for one aspect ratio: ``min_pct``,
    ``min_pct + step_pct``, ..., through ``max_pct`` inclusive -- with
    ``max_pct`` itself appended when the span is not a whole number of steps.
    Ascending, so a trial's index is its density rank.
    """
    count, append_max = _grid_size(spec.min_pct, spec.max_pct, spec.step_pct)
    points = [round_pct(spec.min_pct + index * spec.step_pct) for index in range(count)]
    if append_max:
        points.append(spec.max_pct)
    return points


def trial_name(aspect_index: int, utilization_pct: float) -> str:
    """The stable per-trial directory name under the search's ``trials/``:
    the aspect ratio's request order, then the requested utilization."""
    text = f"{utilization_pct:.{PCT_DECIMALS}f}".rstrip("0").rstrip(".")
    return f"ar{aspect_index}_u{text}"
