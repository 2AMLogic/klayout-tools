"""What the two-port spiral comparison reads out of a run's samples, and
the comparison of the two solvers (klayout-tools issue #10061). Pure Python:
no solver is needed to replay the recorded results.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from spiral_runs import (
    FEM_RUNS,
    GEODE_FEM_COMMIT,
    MAX_RATIO,
    MOM_ANCHOR_RUNS,
    MOM_ROLES,
    MOM_RUNS,
    QUANTITIES,
    STACKS,
)

#: The frequencies every run starts from, Hz.
INITIAL_HZ = [1e9, 2e9, 4e9, 6e9, 9e9, 13e9, 19e9, 27e9, 36e9, 46e9, 60e9]

#: Refine until the samples next to the Q peak are within this ratio of it ...
PEAK_SPACING = 1.12

#: ... and the pair bracketing the resonance within this ratio.
SRF_SPACING = 1.02


def _z(point: dict[str, Any]) -> complex:
    return complex(*point["z_ohm"])


def _q(point: dict[str, Any]) -> float:
    z = _z(point)
    return z.imag / z.real


def _peak_index(points: list[dict[str, Any]]) -> int | None:
    interior = [
        i
        for i in range(1, len(points) - 1)
        if _q(points[i]) > _q(points[i - 1]) and _q(points[i]) > _q(points[i + 1])
    ]
    return max(interior, key=lambda i: _q(points[i])) if interior else None


def _crossing_index(points: list[dict[str, Any]]) -> int | None:
    """The last inductive sample before the first `Im Z` sign change."""
    for i in range(len(points) - 1):
        if _z(points[i]).imag > 0.0 >= _z(points[i + 1]).imag:
            return i
    return None


def _parabola(x: list[float], y: list[float]) -> tuple[float, float]:
    """The vertex `(x, y)` of the parabola through three samples."""
    d1 = (y[1] - y[0]) / (x[1] - x[0])
    d2 = (y[2] - y[1]) / (x[2] - x[1])
    a = (d2 - d1) / (x[2] - x[0])
    xv = 0.5 * (x[0] + x[1]) - d1 / (2.0 * a)
    yv = y[0] + d1 * (xv - x[0]) + a * (xv - x[0]) * (xv - x[1])
    return xv, yv


def _peak(points: list[dict[str, Any]], i: int, stride: int) -> tuple[float, float]:
    """`(frequency, Q)` of the parabola in `ln f` through samples `i` and
    `i +- stride`."""
    three = [points[i - stride], points[i], points[i + stride]]
    xv, yv = _parabola(
        [math.log(p["frequency_hz"]) for p in three], [_q(p) for p in three]
    )
    return math.exp(xv), yv


def _crossing(points: list[dict[str, Any]], i: int) -> tuple[float, float]:
    """The resonance between samples `i` and `i + 1`, and its interpolation
    error. `Im(1/Z)` vanishes where `Im Z` does and is nearly linear there,
    where `Im Z` itself is not; the error is the difference between the linear
    and the three-sample quadratic interpolation."""

    def b(k: int) -> float:
        return (1.0 / _z(points[k])).imag

    f = [points[i]["frequency_hz"], points[i + 1]["frequency_hz"]]
    b0, b1 = b(i), b(i + 1)
    linear = f[0] - b0 * (f[1] - f[0]) / (b1 - b0)
    third = i - 1 if i > 0 else i + 2
    x0, x1, x2 = f[0], f[1], points[third]["frequency_hz"]
    d1 = (b1 - b0) / (x1 - x0)
    a = ((b(third) - b1) / (x2 - x1) - d1) / (x2 - x0)
    # Newton's method on the quadratic from the linear root.
    root = linear
    for _ in range(20):
        value = b0 + d1 * (root - x0) + a * (root - x0) * (root - x1)
        root -= value / (d1 + a * (2.0 * root - x0 - x1))
    return root, abs(root - linear)


def summarize(points: list[dict[str, Any]]) -> dict[str, Any]:
    """The compared quantities of one run's samples, and the frequency
    sampling error of each. A quantity the samples do not bracket raises."""
    points = sorted(points, key=lambda p: p["frequency_hz"])
    i = _peak_index(points)
    j = _crossing_index(points)
    if i is None or j is None:
        raise ValueError("the samples do not bracket both the Q peak and the SRF")
    f_peak, q_peak = _peak(points, i, 1)
    # The same parabola through the next samples out measures what the
    # sampling is worth.
    wide = 2 if 2 <= i < len(points) - 2 else 1
    f_wide, q_wide = _peak(points, i, wide)
    srf, srf_error = _crossing(points, j)
    low = points[0]
    return {
        "q_peak": q_peak,
        "q_peak_frequency_hz": f_peak,
        "srf_hz": srf,
        "l_1ghz_h": _z(low).imag / (2.0 * math.pi * low["frequency_hz"]),
        "r_1ghz_ohm": _z(low).real,
        "sampling_error": {
            "q_peak": abs(q_wide - q_peak),
            "q_peak_frequency_hz": abs(f_wide - f_peak),
            "srf_hz": srf_error,
            "l_1ghz_h": 0.0,
        },
    }


def sample(evaluate: Callable[[list[float]], list[dict[str, Any]]]) -> list[dict]:
    """Samples of `evaluate` that bracket the Q peak and the resonance to the
    spacing above: the initial frequencies, extended upward until `Im Z`
    changes sign, then geometric midpoints around both."""
    points = evaluate(list(INITIAL_HZ))
    while _crossing_index(points) is None:
        top = points[-1]["frequency_hz"]
        if top > 3e11:
            raise ValueError("no resonance below 300 GHz")
        points += evaluate([top * 1.25])
    for _ in range(12):
        f = [p["frequency_hz"] for p in points]
        wanted = set()
        i = _peak_index(points)
        if i is None:
            raise ValueError("no interior Q peak")
        for lo, hi in ((i - 1, i), (i, i + 1)):
            if f[hi] / f[lo] > PEAK_SPACING:
                wanted.add(math.sqrt(f[lo] * f[hi]))
        j = _crossing_index(points)
        if f[j + 1] / f[j] > SRF_SPACING:
            wanted.add(math.sqrt(f[j] * f[j + 1]))
        if not wanted:
            return points
        points = sorted(
            points + evaluate(sorted(wanted)), key=lambda p: p["frequency_hz"]
        )
    raise ValueError("the sampling did not settle")


def check_comparable(results: dict[str, Any]) -> None:
    """Refuse runs of another preset, solver revision, driver or mesh source."""
    for side, presets in (("fem", FEM_RUNS), ("mom", {**MOM_ANCHOR_RUNS, **MOM_RUNS})):
        for name, run in results.get(side, {}).items():
            if run.get("preset") != presets.get(name):
                raise ValueError(f"{side} run {name!r} does not match its preset")
    sources = {
        (run.get("geode_fem_commit"), run.get("driver_sha256"), run.get("mesh_sha256"))
        for run in results.get("fem", {}).values()
    }
    if len(sources) > 1 or (sources and next(iter(sources))[0] != GEODE_FEM_COMMIT):
        raise ValueError("FEM runs have mixed or unexpected solver or driver sources")


def extrapolate(levels: list[float]) -> tuple[float, float, float | None]:
    """`(reference, error, ratio)` of a quantity on three refinements of a
    fixed ratio. Steps that shrink monotonically are summed as the geometric
    series they start (Aitken) and the whole correction is the error; steps
    that do not leave the finest value, with its last step as the error."""
    first, second = levels[1] - levels[0], levels[2] - levels[1]
    ratio = second / first if first else None
    if ratio is not None and 0.0 < ratio < MAX_RATIO:
        tail = second * ratio / (1.0 - ratio)
        return levels[2] + tail, abs(tail), ratio
    return levels[2], abs(second), ratio


def cross_check(results: dict[str, Any]) -> dict[str, Any]:
    """Reference values, error estimates and differences per stack.

    The FEM reference is the extrapolation of its three finest meshes
    (`extrapolate`) plus the box change of the medium mesh (`mid` to
    `large`). The `klt mom` reference is its fine run plus its panel change
    (`MOM_ROLES`). The other error terms are the last step of their sweeps in
    absolute value, and the frequency sampling error of both references is
    added. A difference larger than the sum is flagged.
    """
    check_comparable(results)
    out: dict[str, Any] = {}
    for stack in STACKS:
        fem = {
            n.split("/")[1]: summarize(r["points"])
            for n, r in results["fem"].items()
            if n.startswith(stack + "/")
        }
        mom = {
            n.split("/")[1]: summarize(r["points"])
            for n, r in results["mom"].items()
            if n.startswith(stack + "/") and n in MOM_RUNS
        }
        roles = {role: mom[name] for role, name in MOM_ROLES[stack].items()}
        rows = {}
        for key in QUANTITIES:
            mesh_ref, mesh_error, ratio = extrapolate(
                [fem[level][key] for level in ("medium", "fine", "finer")]
            )
            fem_ref = mesh_ref + fem["box_large"][key] - fem["medium"][key]
            panel = roles["panel_fine"][key] - roles["panel_base"][key]
            mom_ref = roles["fine"][key] + panel
            fem_terms = {
                "mesh": mesh_error,
                "box": abs(fem["box_large"][key] - fem["medium"][key]),
                "sampling": fem["finer"]["sampling_error"][key],
            }
            mom_terms = {
                "segment": abs(roles["fine"][key] - roles["segment_step"][key]),
                "panel": abs(panel),
                "sampling": roles["fine"]["sampling_error"][key],
            }
            if "substrate_step" in roles:
                mom_terms["substrate"] = abs(
                    roles["fine"][key] - roles["substrate_step"][key]
                )
            estimate = sum(fem_terms.values()) + sum(mom_terms.values())
            difference = fem_ref - mom_ref
            rows[key] = {
                "fem": fem_ref,
                "fem_mesh_step_ratio": ratio,
                "klt_mom": mom_ref,
                "difference": difference,
                "relative_difference": difference / fem_ref,
                "fem_error": fem_terms,
                "klt_mom_error": mom_terms,
                "estimate": estimate,
                "exceeds_estimate": abs(difference) > estimate,
            }
        out[stack] = {"quantities": rows, "fem_runs": fem, "klt_mom_runs": mom}
    out["wafer"]["strap_wide_minus_medium"] = {
        key: out["wafer"]["fem_runs"]["strap_wide"][key]
        - out["wafer"]["fem_runs"]["medium"][key]
        for key in QUANTITIES
    }
    return out


def table(check: dict[str, Any]) -> str:
    lines = [
        "| stack | quantity | FEM | klt mom | FEM - klt mom | estimate | exceeds |",
        "|---|---|---:|---:|---:|---:|---|",
    ]
    units = {
        "q_peak": (1.0, "Q peak"),
        "q_peak_frequency_hz": (1e-9, "Q-peak frequency, GHz"),
        "srf_hz": (1e-9, "SRF, GHz"),
        "l_1ghz_h": (1e9, "Im Z / w at 1 GHz, nH"),
    }
    for stack in STACKS:
        for key, row in check[stack]["quantities"].items():
            scale, label = units[key]
            lines.append(
                f"| {stack} | {label} | {row['fem'] * scale:.4g} "
                f"| {row['klt_mom'] * scale:.4g} "
                f"| {row['difference'] * scale:+.3g} "
                f"({row['relative_difference']:+.1%}) "
                f"| {row['estimate'] * scale:.3g} "
                f"| {'yes' if row['exceeds_estimate'] else 'no'} |"
            )
    return "\n".join(lines)
