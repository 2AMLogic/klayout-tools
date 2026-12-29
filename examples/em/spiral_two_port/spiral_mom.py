"""The `klt mom` side of the two-port spiral comparison (klayout-tools issue
#10061). Needs the `klt_mom_native` extension.
"""

from __future__ import annotations

import importlib.util
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from spiral_record import anchor_digests, stack_of
from spiral_runs import MOM_ANCHOR_RUNS, MOM_RUNS, dc_resistance_ohm
from spiral_summary import interpolate, line_impedance, sample, shunt_conductance


def _driver():
    """This directory's `driver.py`, under a name of its own: other examples
    have modules called `driver` too."""
    spec = importlib.util.spec_from_file_location(
        "spiral_two_port_driver", Path(__file__).with_name("driver.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def solver_fingerprint() -> str:
    """Which `klt_mom_native` is loaded: the digest of the Rust sources it was
    built from."""
    import klt_mom_native

    return klt_mom_native.__source_fingerprint__


def mom_stackup(stack: str) -> list[dict[str, Any]]:
    """`driver.STACKUP`, or the same winding over a ground plane at `z = 0`."""
    driver = _driver()

    if stack == "wafer":
        return driver.STACKUP
    winding, _, oxide = driver.STACKUP
    return [winding, {**oxide, "ground_plane": True}]


def physical_inputs(stack: str) -> dict[str, Any]:
    """What `stack` is physically, recorded with every run of either solver:
    its layers, materials and return ground, and the winding's footprint."""
    boxes = _driver()._tiled_spiral_boxes()
    return {
        "stackup": mom_stackup(stack),
        "winding_boxes_um": [list(box) for box in boxes],
    }


def _run_mom(
    work: Path,
    frequencies_hz: list[float],
    segment_um: float,
    sweep: str = "full_wave_sweep",
    **spec_keys: Any,
) -> list[dict[str, Any]]:
    """The `sweep` section of one `klt mom` solve of the winding."""
    from klayout_tools import mom

    driver = _driver()

    gds, spec = work / "spiral.gds", work / "spiral.mom.json"
    driver.write_spiral(gds)
    spec.write_text(
        json.dumps(
            {
                "background_permittivity": driver.STACKUP[-1]["permittivity"],
                "segment_size_um": segment_um,
                "frequencies_hz": frequencies_hz,
                **spec_keys,
            }
        )
    )
    return mom.run_mom(str(gds), str(spec))[sweep]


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


def shunt_evaluator(
    preset: dict[str, Any], work: Path
) -> Callable[[list[float]], list[dict[str, Any]]]:
    """The winding's shunt admittance over the wafer alone (`shunt_only`)."""

    def evaluate(frequencies_hz: list[float]) -> list[dict[str, Any]]:
        sweep = _run_mom(
            work,
            frequencies_hz,
            preset["segment_size_um"],
            sweep="shunt_sweep",
            panel_size_um=preset["panel_size_um"],
            shunt_only=True,
            stackup=mom_stackup("wafer"),
        )
        return [
            {
                "frequency_hz": point["frequency_hz"],
                "shunt_admittance_s": [
                    point["admittance_matrix_real_s"][0][0],
                    point["admittance_matrix_imag_s"][0][0],
                ],
            }
            for point in sweep
        ]

    return evaluate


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
    preset: dict[str, Any],
    anchors: list[dict[str, Any]],
    work: Path,
    conductance_anchors: list[dict[str, Any]],
) -> Callable[[list[float]], list[dict[str, Any]]]:
    """`klt mom`'s two-port model over the wafer, recomposed from its parts:
    `Zs = R_dc + Z_fw + Z_sub`, `Z = Zs / (1 + Zs Y / 2)`. `Z_fw` is solved at
    each frequency on the series mesh, the shunt susceptance over the ground
    plane at the panel mesh (the wafer surface is a ground to the electric
    field). `Z_sub` comes from `anchors`, and the shunt conductance from
    `conductance_anchors`, solved over the wafer at the panel mesh."""
    shunt = {"stack": "grounded_oxide", "segment_size_um": 60.0}
    shunt["panel_size_um"] = preset["panel_size_um"]
    r_dc = dc_resistance_ohm(mom_stackup("wafer")[0])

    def evaluate(frequencies_hz: list[float]) -> list[dict[str, Any]]:
        fw = series_kernel(work, frequencies_hz, preset["series_segment_size_um"])
        shunts = mom_evaluator(shunt, work)(frequencies_hz)
        out = []
        for f, z_fw, point in zip(frequencies_hz, fw, shunts, strict=True):
            z_sub = interpolate(anchors, "substrate_impedance_ohm", f)
            zs = r_dc + z_fw + z_sub
            g = shunt_conductance(conductance_anchors, f)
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


def line_evaluator(
    evaluate: Callable[[list[float]], list[dict[str, Any]]],
) -> Callable[[list[float]], list[dict[str, Any]]]:
    """`evaluate`'s `Zs` and total `Y` as a uniform transmission line shorted
    at its far end, `Z = sqrt(Zs / Y) tanh(sqrt(Zs Y))`, in place of the pi
    network's `Zs / (1 + Zs Y / 2)`."""

    def line(frequencies_hz: list[float]) -> list[dict[str, Any]]:
        out = []
        for point in evaluate(frequencies_hz):
            z = line_impedance(
                complex(*point["series_impedance_ohm"]),
                complex(*point["shunt_admittance_s"]),
            )
            out.append({**point, "z_ohm": [z.real, z.imag]})
        return out

    return line


def run_mom_preset(name: str, work: Path, results: dict[str, Any]) -> dict[str, Any]:
    start = time.monotonic()
    preset = {**MOM_ANCHOR_RUNS, **MOM_RUNS}[name]
    digests = {}
    inputs = physical_inputs(stack_of(preset))
    if name in MOM_ANCHOR_RUNS:
        if preset.get("shunt_only"):
            evaluate = shunt_evaluator(preset, work)
        else:
            evaluate = mom_evaluator({"stack": "wafer", **preset}, work)
        points = evaluate(preset["frequencies_hz"])
    else:
        if preset["stack"] == "wafer":
            # What this run is computed from: `save` refuses it if the
            # record's anchors have changed by the time it is written.
            digests = anchor_digests(results, preset)
            for anchor in digests:
                made_by = results["mom"][anchor].get("solver_fingerprint")
                if made_by != solver_fingerprint():
                    raise ValueError(
                        f"{anchor} was solved by another klt_mom_native build;"
                        " run it again first"
                    )
                if results["mom"][anchor].get("inputs") != physical_inputs("wafer"):
                    raise ValueError(
                        f"{anchor} was solved on another stackup; run it again first"
                    )
            evaluate = composed_evaluator(
                preset,
                results["mom"][preset["substrate_from"]]["points"],
                work,
                results["mom"][preset["conductance_from"]]["points"],
            )
        else:
            evaluate = mom_evaluator(preset, work)
        if preset.get("line"):
            evaluate = line_evaluator(evaluate)
        points = sample(evaluate)
    print(f"[klt mom] {name}: {len(points)} samples, {time.monotonic() - start:.0f}s")
    run = {
        "preset": preset,
        "solver_fingerprint": solver_fingerprint(),
        "inputs": inputs,
    }
    if digests:
        run["anchors_sha256"] = digests
    return {**run, "points": points}
