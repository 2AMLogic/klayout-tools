"""What the two-port spiral comparison reads out of a run's samples, and
the comparison of the two solvers (klayout-tools issue #10061). Pure Python:
no solver is needed to replay the recorded results.
"""

from __future__ import annotations

import cmath
import hashlib
import json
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
    R_DC_OHM,
    STACKS,
)
from spiral_unmatched import closure_h, cross_section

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
    """The resonance between samples `i` and `i + 1` by the three-sample
    quadratic and by linear interpolation. `Im(1/Z)` vanishes where `Im Z`
    does and is nearly linear there, where `Im Z` itself is not."""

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
    return root, linear


def summarize(points: list[dict[str, Any]]) -> dict[str, Any]:
    """The compared quantities of one run's samples, what each becomes under
    a coarser sampling rule (`resampled`), and the difference between the two
    (`sampling_error`). A quantity the samples do not bracket raises."""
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
    srf, srf_linear = _crossing(points, j)
    low = points[0]
    values = {
        "q_peak": q_peak,
        "q_peak_frequency_hz": f_peak,
        "srf_hz": srf,
        "l_1ghz_h": _z(low).imag / (2.0 * math.pi * low["frequency_hz"]),
        "r_1ghz_ohm": _z(low).real,
    }
    resampled = {
        "q_peak": q_wide,
        "q_peak_frequency_hz": f_wide,
        "srf_hz": srf_linear,
        "l_1ghz_h": values["l_1ghz_h"],
    }
    return {
        **values,
        "resampled": resampled,
        "sampling_error": {k: abs(resampled[k] - values[k]) for k in resampled},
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


def interpolation_check(mom: dict[str, Any]) -> dict[str, Any]:
    """How far the interpolated substrate correction of the recomposed wafer
    model is from direct `klt mom` solves between the anchor frequencies, as
    the largest difference relative to the series impedance."""
    anchors = mom["wafer/anchor_seg30"]["points"]
    worst, at = 0.0, None
    for point in mom["wafer/between_seg30"]["points"]:
        f = point["frequency_hz"]
        difference = abs(
            interpolate(anchors, "substrate_impedance_ohm", f)
            - complex(*point["substrate_impedance_ohm"])
        ) / abs(complex(*point["series_impedance_ohm"]))
        if difference > worst:
            worst, at = difference, f
    return {"max_relative_to_series_impedance": worst, "at_hz": at}


def interpolate(anchors: list[dict[str, Any]], key: str, frequency_hz: float):
    """`anchors[key] / (j f)` interpolated in `ln f` by the cubic through the
    four anchors around `frequency_hz`. Never extrapolates."""
    f = [a["frequency_hz"] for a in anchors]
    if not f[0] <= frequency_hz <= f[-1]:
        raise ValueError(f"{frequency_hz} Hz is outside the anchor frequencies")
    above = next(i for i, value in enumerate(f) if value >= frequency_hz)
    start = max(0, min(above - 2, len(f) - 4))
    near = range(start, start + 4)
    x = math.log(frequency_hz)
    total = 0j
    for i in near:
        weight = 1.0
        for k in near:
            if k != i:
                weight *= (x - math.log(f[k])) / (math.log(f[i]) - math.log(f[k]))
        total += weight * complex(*anchors[i][key]) / (1j * f[i])
    return total * 1j * frequency_hz


def line_impedance(zs: complex, y: complex) -> complex:
    """`sqrt(zs / y) tanh(sqrt(zs y))`: the impedance of a uniform line with
    total series impedance `zs` and shunt admittance `y`, shorted at its far
    end."""
    return cmath.sqrt(zs / y) * cmath.tanh(cmath.sqrt(zs * y))


def with_resistance(points: list[dict[str, Any]], extra_ohm: float) -> list[dict]:
    """The line diagnostic's samples with `extra_ohm` added to `Zs`."""
    out = []
    for point in points:
        z = line_impedance(
            complex(*point["series_impedance_ohm"]) + extra_ohm,
            complex(*point["shunt_admittance_s"]),
        )
        out.append({**point, "z_ohm": [z.real, z.imag]})
    return out


def anchor_digests(results: dict[str, Any], preset: dict[str, Any]) -> dict[str, str]:
    """A digest of the samples of each anchor run a composed `preset` reads,
    as `results` holds them now. A missing anchor has an empty digest."""
    digests = {}
    names = {preset.get("substrate_from"), preset.get("conductance_from")} - {None}
    for name in sorted(names):
        points = results.get("mom", {}).get(name, {}).get("points")
        text = json.dumps(points, sort_keys=True).encode()
        digests[name] = hashlib.sha256(text).hexdigest() if points else ""
    return digests


def stale_runs(results: dict[str, Any]) -> list[str]:
    """The composed runs not computed from the anchor samples in `results`, or
    not by the solver build that made them."""
    out = []
    mom = results.get("mom", {})
    for name, run in mom.items():
        digests = anchor_digests(results, run.get("preset", {}))
        if digests and (
            run.get("anchors_sha256") != digests
            or "" in digests.values()
            or any(
                mom[a].get("solver_fingerprint") != run.get("solver_fingerprint")
                for a in digests
            )
        ):
            out.append(name)
    return out


def check_comparable(results: dict[str, Any]) -> None:
    """Refuse runs of another preset, solver revision, driver, mesh source or
    stackup, `klt mom` runs of more than one solver build, and composed runs
    whose anchors have changed."""
    for side, presets in (("fem", FEM_RUNS), ("mom", {**MOM_ANCHOR_RUNS, **MOM_RUNS})):
        for name, run in results.get(side, {}).items():
            if run.get("preset") != presets.get(name):
                raise ValueError(f"{side} run {name!r} does not match its preset")
    _check_fem_runs(results.get("fem", {}))
    _check_mom_builds(results.get("mom", {}))
    if stale := stale_runs(results):
        raise ValueError(f"not computed from the recorded anchors: {sorted(stale)}")


def _check_fem_runs(runs: dict[str, Any]) -> None:
    # Imported here: `fem_mesh` imports `spiral_mom`, which imports this module.
    from fem_mesh import stack_inputs

    for name, run in runs.items():
        if run.get("port1_um") != [-30.0, -30.0]:
            raise ValueError(f"FEM run {name!r} must drive port 1 at (-30, -30) um")
        if run.get("stack_inputs") != stack_inputs(run["preset"]["stack"]):
            raise ValueError(f"FEM run {name!r} was solved on another stackup")
    sources = {
        (run.get("geode_fem_commit"), run.get("driver_sha256"), run.get("mesh_sha256"))
        for run in runs.values()
    }
    if len(sources) > 1 or (sources and next(iter(sources))[0] != GEODE_FEM_COMMIT):
        raise ValueError("FEM runs have mixed or unexpected solver or driver sources")


def _check_mom_builds(runs: dict[str, Any]) -> None:
    for name, run in runs.items():
        # Samples carried over from another build are accepted only where no
        # full-wave solve ran.
        if "reused_from_fingerprint" in run and not run["preset"].get("shunt_only"):
            raise ValueError(f"klt mom run {name!r} must be solved, not carried over")
    builds = {run.get("solver_fingerprint") for run in runs.values()}
    if len(builds) > 1 or None in builds:
        raise ValueError("klt mom runs have mixed or unrecorded solver builds")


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


def _fem_reference(
    levels: dict[str, dict[str, float]], key: str
) -> tuple[float, float, float | None]:
    """`(reference, mesh error, step ratio)`: the extrapolation of the three
    finest meshes plus the box change of the medium one."""
    mesh_ref, mesh_error, ratio = extrapolate(
        [levels[level][key] for level in ("medium", "fine", "finer")]
    )
    box = levels["box_large"][key] - levels["medium"][key]
    return mesh_ref + box, mesh_error, ratio


def _mom_reference(roles: dict[str, dict[str, float]], key: str) -> float:
    """The fine run plus the panel change."""
    return roles["fine"][key] + roles["panel_fine"][key] - roles["panel_base"][key]


def cross_check(results: dict[str, Any]) -> dict[str, Any]:
    """Reference values, error estimates and differences per stack.

    The FEM reference is the extrapolation of its three finest meshes
    (`extrapolate`) plus the box change of the medium mesh (`mid` to
    `large`). The `klt mom` reference is its fine run plus its panel change
    (`MOM_ROLES`). The other error terms are the last step of their sweeps in
    absolute value. The sampling term of each reference is its change when
    every run it combines is read with the coarser sampling rule, so it goes
    through the extrapolation and the corrections as the values do. A
    difference larger than the sum is flagged.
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
            fem_ref, mesh_error, ratio = _fem_reference(fem, key)
            panel = roles["panel_fine"][key] - roles["panel_base"][key]
            mom_ref = _mom_reference(roles, key)
            coarse_fem = {n: r["resampled"] for n, r in fem.items()}
            coarse_mom = {n: r["resampled"] for n, r in roles.items()}
            fem_terms = {
                "mesh": mesh_error,
                "box": abs(fem["box_large"][key] - fem["medium"][key]),
                "sampling": abs(_fem_reference(coarse_fem, key)[0] - fem_ref),
            }
            mom_terms = {
                "segment": abs(roles["fine"][key] - roles["segment_step"][key]),
                "panel": abs(panel),
                "sampling": abs(_mom_reference(coarse_mom, key) - mom_ref),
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
        section = cross_section(stack)
        lossy = summarize(
            with_resistance(
                results["mom"][f"{stack}/line"]["points"],
                (section["loss_factor"] - 1.0) * R_DC_OHM,
            )
        )
        out[stack] = {
            # What the two sides cannot match, estimated by neither of them.
            "unmatched": {
                "closure_h": closure_h(stack),
                "cross_section_h": section["inductance_h"],
                "loss_factor": section["loss_factor"],
            },
            "quantities": rows,
            "fem_runs": fem,
            "klt_mom_runs": mom,
            # A diagnostic, outside every reference and estimate above.
            "line_diagnostic": {
                key: {
                    "value": mom["line"][key],
                    "relative_difference": (rows[key]["fem"] - mom["line"][key])
                    / rows[key]["fem"],
                    # ... and with `R_dc` scaled by the loss factor.
                    "with_loss_factor": lossy[key],
                }
                for key in QUANTITIES
            },
        }
    out["wafer"]["interpolation_check"] = interpolation_check(results["mom"])
    out["wafer"]["strap_wide_minus_medium"] = {
        key: out["wafer"]["fem_runs"]["strap_wide"][key]
        - out["wafer"]["fem_runs"]["medium"][key]
        for key in QUANTITIES
    }
    return out


def table(check: dict[str, Any]) -> str:
    lines = [
        "| stack | quantity | FEM | klt mom | FEM - klt mom | estimate "
        "| exceeds | line diagnostic | line with loss factor |",
        "|---|---|---:|---:|---:|---:|---|---:|---:|",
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
            line = check[stack]["line_diagnostic"][key]
            lines.append(
                f"| {stack} | {label} | {row['fem'] * scale:.4g} "
                f"| {row['klt_mom'] * scale:.4g} "
                f"| {row['difference'] * scale:+.3g} "
                f"({row['relative_difference']:+.1%}) "
                f"| {row['estimate'] * scale:.3g} "
                f"| {'yes' if row['exceeds_estimate'] else 'no'} "
                f"| {line['value'] * scale:.4g} "
                f"| {line['with_loss_factor'] * scale:.4g} |"
            )
    return "\n".join(lines)
