"""The recorded runs of the two-port spiral comparison (klayout-tools issue
#10061): the fixture's constants and each solver's presets.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))
from helpers.mom_winding_fixtures import (
    THICKNESS_UM,
    WIDTH_UM,
)

#: The geode-fem revision the recorded runs were built against (0.10.0).
GEODE_FEM_COMMIT = "5ef7b05cf5139813aefa822c802340ef565c4f6f"

STACKS = ("grounded_oxide", "wafer")

QUANTITIES = ("q_peak", "q_peak_frequency_hz", "srf_hz", "l_1ghz_h")


def surface_resistance_ohm(sigma_s_per_m: float) -> float:
    """The FEM walls' surface resistance: the one whose uniform current gives
    `klt mom`'s DC resistance per length, `perimeter / (sigma * area)`."""
    return (2e-6 * (WIDTH_UM + THICKNESS_UM)) / (
        sigma_s_per_m * WIDTH_UM * THICKNESS_UM * 1e-12
    )


Z0_OHM = 50.0

#: The winding's centreline length, um.
PATH_UM = 660.0


def dc_resistance_ohm(winding: dict[str, Any]) -> float:
    """The DC resistance of the path in `winding`, a stackup's conductor layer."""
    thickness_um = winding["z1_um"] - winding["z0_um"]
    area_m2 = WIDTH_UM * thickness_um * 1e-12
    return PATH_UM * 1e-6 / (winding["conductivity_S_per_m"] * area_m2)


#: Mesh steps shrinking more slowly than this are not extrapolated.
MAX_RATIO = 0.8

#: Where geode-fem's own direct solve checks `fem_solve.py`, Hz.
CHECK_HZ = 3.0e10

#: FEM mesh levels: cell size on the winding, growth with distance and the
#: largest cell. Each level refines all three.
_MESHES = {
    "coarse": {"h_um": 1.6, "slope": 0.6, "h_far_um": 100.0},
    "medium": {"h_um": 1.1, "slope": 0.45, "h_far_um": 80.0},
    "fine": {"h_um": 0.75, "slope": 0.3, "h_far_um": 60.0},
    "finer": {"h_um": 0.52, "slope": 0.3, "h_far_um": 60.0},
}

#: PEC box half-width and ceiling, um. The mesh levels share the middle one.
_BOXES = {"small": 200.0, "mid": 300.0, "large": 450.0}


def _fem_preset(
    stack: str, mesh: str = "medium", box: str = "mid", strap_um: float = 2.0
) -> dict[str, Any]:
    return {
        "stack": stack,
        **_MESHES[mesh],
        "box_half_um": _BOXES[box],
        "box_top_um": _BOXES[box],
        "strap_width_um": strap_um,
    }


FEM_RUNS: dict[str, dict[str, Any]] = {}

for _stack in STACKS:
    for _mesh in _MESHES:
        FEM_RUNS[f"{_stack}/{_mesh}"] = _fem_preset(_stack, _mesh)
    for _box in ("small", "large"):
        FEM_RUNS[f"{_stack}/box_{_box}"] = _fem_preset(_stack, box=_box)

#: The wafer's ports need a ground strap that `klt mom` does not have; this
#: run widens it to measure what it is worth.
FEM_RUNS["wafer/strap_wide"] = _fem_preset("wafer", strap_um=6.0)

#: The frequencies, Hz, at which the wafer's substrate correction is solved.
ANCHOR_HZ = [1e9, 2e9, 4e9, 7e9, 11e9, 17e9, 24e9, 31e9, 37e9, 44e9, 54e9, 75e9]

#: Fewer for the finest substrate mesh, which costs four times as much.
ANCHOR_FINE_HZ = [1e9, 4e9, 9e9, 17e9, 27e9, 37e9, 52e9, 75e9]


def _direct(segment: float, panel: float) -> dict[str, Any]:
    return {
        "stack": "grounded_oxide",
        "segment_size_um": segment,
        "panel_size_um": panel,
    }


#: The run holding `klt mom`'s wafer shunt conductance for each panel size.
_CONDUCTANCE_FROM = {
    20.0: "wafer/anchor_seg30",
    5.0: "wafer/shunt_panel5",
    2.5: "wafer/shunt_panel2p5",
}


def _composed(fw: float, sub: str, panel: float) -> dict[str, Any]:
    return {
        "conductance_from": _CONDUCTANCE_FROM[panel],
        "stack": "wafer",
        "series_segment_size_um": fw,
        "substrate_from": sub,
        "panel_size_um": panel,
    }


#: Direct wafer solves between the anchors, at the preset mesh: what
#: interpolating the substrate correction is worth (`cross_check`).
BETWEEN_HZ = [3e9, 8.11e9, 14e9, 27e9, 34e9, 40e9, 64e9]

#: `klt mom` over the ground plane is cheap enough to run at every sample.
#: Over the wafer the substrate kernel costs minutes per frequency at fine
#: cells, so it is solved at `ANCHOR_HZ` (`MOM_ANCHOR_RUNS`) and the model is
#: recomposed at each sample from its own reported parts: the series kernel
#: and the shunt susceptance at their own fine meshes, the substrate
#: correction and the shunt conductance interpolated (`composed_evaluator`),
#: the conductance from solves at the run's own panel size.
MOM_ANCHOR_RUNS: dict[str, dict[str, Any]] = {
    f"wafer/anchor_seg{segment:.0f}": {
        "segment_size_um": segment,
        "panel_size_um": 20.0,
        "frequencies_hz": frequencies,
    }
    for segment, frequencies in (
        (30.0, ANCHOR_HZ),
        (15.0, ANCHOR_FINE_HZ),
    )
}
# A `shunt_only` solve over the wafer: no series kernel, so it runs at the
# reference runs' own panel size.
for panel in (5.0, 2.5):
    MOM_ANCHOR_RUNS[_CONDUCTANCE_FROM[panel]] = {
        "segment_size_um": 60.0,
        "panel_size_um": panel,
        "shunt_only": True,
        "frequencies_hz": ANCHOR_FINE_HZ,
    }
MOM_ANCHOR_RUNS["wafer/between_seg30"] = {
    **MOM_ANCHOR_RUNS["wafer/anchor_seg30"],
    "frequencies_hz": BETWEEN_HZ,
}

# The 30 um mesh at the frequencies of the 15 um anchors that no other 30 um
# run has, so the two substrate meshes are compared on the same frequencies.
MOM_ANCHOR_RUNS["wafer/common_seg30"] = {
    **MOM_ANCHOR_RUNS["wafer/anchor_seg30"],
    "frequencies_hz": [
        f for f in ANCHOR_FINE_HZ if f not in ANCHOR_HZ and f not in BETWEEN_HZ
    ],
}

#: The direct solves of the 30 um mesh, which `cross_check` reads together.
SEG30_RUNS = ("wafer/anchor_seg30", "wafer/between_seg30", "wafer/common_seg30")

# A whole-model solve at the panel-refinement run's series and panel sizes.
# This also refines the substrate mesh from the composed run's 15 um to 7.5 um.
MOM_ANCHOR_RUNS["wafer/direct_panel_fine"] = {
    "segment_size_um": 7.5,
    "panel_size_um": 2.5,
    "frequencies_hz": [9e9],
}

MOM_RUNS: dict[str, dict[str, Any]] = {
    # The mesh of the recorded `klt mom` preset (`results.json`, `fine`).
    "grounded_oxide/preset_mesh": _direct(30.0, 20.0),
    "grounded_oxide/fine": _direct(3.75, 5.0),
    "grounded_oxide/segment_step": _direct(7.5, 5.0),
    "grounded_oxide/panel_fine": _direct(7.5, 2.5),
    "wafer/preset_mesh": _composed(30.0, "wafer/anchor_seg30", 20.0),
    "wafer/fine": _composed(3.75, "wafer/anchor_seg15", 5.0),
    "wafer/segment_step": _composed(7.5, "wafer/anchor_seg15", 5.0),
    "wafer/panel_fine": _composed(7.5, "wafer/anchor_seg15", 2.5),
}

#: A diagnostic, not the shipped model (#11946): the `fine` run's own `Zs`
#: and `Y` spread along the path as a transmission line shorted at port 2.
#: It enters no reference value or error estimate.
for _stack in STACKS:
    MOM_RUNS[f"{_stack}/line"] = {**MOM_RUNS[f"{_stack}/fine"], "line": True}

#: How `cross_check` reads them: the reference is `fine` plus the panel change
#: from `panel_base` to `panel_fine`; the error terms are the other steps.
#: `substrate_step` and `dense_anchors` are not solved: `cross_check` derives
#: them from the wafer's `fine` run (`wafer_anchor_runs`).
MOM_ROLES = {
    "grounded_oxide": {
        "fine": "fine",
        "segment_step": "segment_step",
        "panel_base": "segment_step",
        "panel_fine": "panel_fine",
    },
    "wafer": {
        "fine": "fine",
        "segment_step": "segment_step",
        "substrate_step": "substrate_step",
        "dense_anchors": "dense_anchors",
        "panel_base": "segment_step",
        "panel_fine": "panel_fine",
    },
}
