"""The `klt mom` side of the two-port spiral comparison (klayout-tools issue
#10061). Needs the `klt_mom_native` extension.
"""

from __future__ import annotations

import importlib.util
import json
import math
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from spiral_runs import (
    MOM_ANCHOR_RUNS,
    MOM_RUNS,
    PATH_UM,
    SIGMA_WINDING_S_PER_M,
    THICKNESS_UM,
    WIDTH_UM,
)
from spiral_summary import sample


def _driver():
    """This directory's `driver.py`, under a name of its own: other examples
    have modules called `driver` too."""
    spec = importlib.util.spec_from_file_location(
        "spiral_two_port_driver", Path(__file__).with_name("driver.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def mom_stackup(stack: str) -> list[dict[str, Any]]:
    """`driver.STACKUP`, or the same winding over a ground plane at `z = 0`."""
    driver = _driver()

    if stack == "wafer":
        return driver.STACKUP
    return [
        driver.STACKUP[0],
        {
            "z0_um": 0.0,
            "z1_um": driver.OXIDE_TOP_UM,
            "permittivity": 3.9,
            "ground_plane": True,
        },
    ]


def _run_mom(
    work: Path, frequencies_hz: list[float], segment_um: float, **spec_keys: Any
) -> list[dict[str, Any]]:
    """The `full_wave_sweep` of one `klt mom` solve of the winding."""
    from klayout_tools import mom

    driver = _driver()

    gds, spec = work / "spiral.gds", work / "spiral.mom.json"
    driver.write_spiral(gds)
    spec.write_text(
        json.dumps(
            {
                "background_permittivity": 3.9,
                "segment_size_um": segment_um,
                "frequencies_hz": frequencies_hz,
                **spec_keys,
            }
        )
    )
    return mom.run_mom(str(gds), str(spec))["full_wave_sweep"]


def mom_evaluator(
    preset: dict[str, Any], work: Path
) -> Callable[[list[float]], list[dict[str, Any]]]:
    """The whole two-port `klt mom` solve at each requested frequency."""

    def evaluate(frequencies_hz: list[float]) -> list[dict[str, Any]]:
        sweep = _run_mom(
            work,
            frequencies_hz,
            preset["segment_size_um"],
            panel_size_um=preset["panel_size_um"],
            ports=[{}, {}],
            stackup=mom_stackup(preset["stack"]),
        )
        out = []
        for point in sweep:
            w = point["winding_two_port"]
            sample_ = {"frequency_hz": point["frequency_hz"]}
            for key, name, unit in (
                ("z_ohm", "driving_point_impedance", "ohm"),
                ("series_impedance_ohm", "series_impedance", "ohm"),
                ("shunt_admittance_s", "shunt_admittance", "s"),
            ):
                sample_[key] = [w[f"{name}_real_{unit}"], w[f"{name}_imag_{unit}"]]
            if "substrate_impedance_real_ohm" in point:
                sample_["substrate_impedance_ohm"] = [
                    point["substrate_impedance_real_ohm"][0][0],
                    point["substrate_impedance_imag_ohm"][0][0],
                ]
            out.append(sample_)
        return out

    return evaluate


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


def series_kernel(
    work: Path, frequencies_hz: list[float], segment_um: float
) -> list[complex]:
    """`Z_fw`: the sweep's own series matrix, with no substrate in the stack."""
    driver = _driver()

    sweep = _run_mom(
        work,
        frequencies_hz,
        segment_um,
        panel_size_um=60.0,
        stackup=[driver.STACKUP[0]],
    )
    return [
        complex(
            p["impedance_matrix_real_ohm"][0][0], p["impedance_matrix_imag_ohm"][0][0]
        )
        for p in sweep
    ]


def composed_evaluator(
    preset: dict[str, Any], anchors: list[dict[str, Any]], work: Path
) -> Callable[[list[float]], list[dict[str, Any]]]:
    """`klt mom`'s two-port model over the wafer, recomposed from its parts:
    `Zs = R_dc + Z_fw + Z_sub`, `Z = Zs / (1 + Zs Y / 2)`. `Z_fw` is solved at
    each frequency on the series mesh, the shunt susceptance over the ground
    plane at the panel mesh (the wafer surface is a ground to the electric
    field), and `Z_sub` and the shunt conductance come from the anchors."""
    r_dc = PATH_UM * 1e-6 / (SIGMA_WINDING_S_PER_M * WIDTH_UM * THICKNESS_UM * 1e-12)
    shunt = {"stack": "grounded_oxide", "segment_size_um": 60.0}
    shunt["panel_size_um"] = preset["panel_size_um"]

    def evaluate(frequencies_hz: list[float]) -> list[dict[str, Any]]:
        fw = series_kernel(work, frequencies_hz, preset["series_segment_size_um"])
        shunts = mom_evaluator(shunt, work)(frequencies_hz)
        out = []
        for f, z_fw, point in zip(frequencies_hz, fw, shunts, strict=True):
            z_sub = interpolate(anchors, "substrate_impedance_ohm", f)
            zs = r_dc + z_fw + z_sub
            conductance = [
                [a["shunt_admittance_s"][0] / a["frequency_hz"] ** 2, a["frequency_hz"]]
                for a in anchors
            ]
            g = f**2 * _linear(conductance, f)
            y = complex(g, point["shunt_admittance_s"][1])
            z = zs / (1.0 + zs * y / 2.0)
            out.append(
                {
                    "frequency_hz": f,
                    "z_ohm": [z.real, z.imag],
                    "series_impedance_ohm": [zs.real, zs.imag],
                    "shunt_admittance_s": [y.real, y.imag],
                    "substrate_impedance_ohm": [z_sub.real, z_sub.imag],
                }
            )
        return out

    return evaluate


def _linear(table_: list[list[float]], frequency_hz: float) -> float:
    for (low, f0), (high, f1) in zip(table_, table_[1:], strict=False):
        if f0 <= frequency_hz <= f1:
            return low + (high - low) * (frequency_hz - f0) / (f1 - f0)
    raise ValueError(f"{frequency_hz} Hz is outside the anchor frequencies")


def run_mom_preset(name: str, work: Path, results: dict[str, Any]) -> dict[str, Any]:
    start = time.monotonic()
    preset = {**MOM_ANCHOR_RUNS, **MOM_RUNS}[name]
    if name in MOM_ANCHOR_RUNS:
        points = mom_evaluator({"stack": "wafer", **preset}, work)(
            preset["frequencies_hz"]
        )
    elif preset["stack"] == "wafer":
        anchors = results["mom"][preset["substrate_from"]]["points"]
        points = sample(composed_evaluator(preset, anchors, work))
    else:
        points = sample(mom_evaluator(preset, work))
    print(f"[klt mom] {name}: {len(points)} samples, {time.monotonic() - start:.0f}s")
    return {"preset": preset, "points": points}
