"""Which runs of a two-port spiral comparison record may be combined
(klayout-tools issue #10061): each must match its preset, the fixture's
physical inputs, one solver build and the anchors it was computed from.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from spiral_runs import FEM_RUNS, GEODE_FEM_COMMIT, MOM_ANCHOR_RUNS, MOM_RUNS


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


def stack_of(preset: dict[str, Any]) -> str:
    """The stack a run is solved on; the wafer's anchor presets name none."""
    return preset.get("stack", "wafer")


def on_fixture_stackup(run: dict[str, Any]) -> bool:
    """Whether `run` records the physical inputs the fixture has now."""
    # Imported here: `spiral_mom` imports this module.
    from spiral_mom import physical_inputs

    return run.get("inputs") == physical_inputs(stack_of(run.get("preset", {})))


def check_fem_return(inputs: dict[str, Any]) -> None:
    """The FEM grounds its box floor whatever the stackup says, so the stackup
    must declare its ground plane there."""
    layers = [layer for layer in inputs["stackup"] if "conductor" not in layer]
    if not min(layers, key=lambda layer: layer["z0_um"]).get("ground_plane"):
        raise ValueError(
            "the FEM grounds the box floor, but the stackup has no ground plane there"
        )


def stale_runs(results: dict[str, Any]) -> list[str]:
    """The composed runs not computed from the anchor samples in `results`, or
    not by the solver build or on the stackup that made them."""
    out = []
    mom = results.get("mom", {})
    for name, run in mom.items():
        digests = anchor_digests(results, run.get("preset", {}))
        if digests and (
            run.get("anchors_sha256") != digests
            or "" in digests.values()
            or any(
                mom[a].get(key) != run.get(key)
                for a in digests
                for key in ("solver_fingerprint", "inputs")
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
    for name, run in runs.items():
        if run.get("port1_um") != [-30.0, -30.0]:
            raise ValueError(f"FEM run {name!r} must drive port 1 at (-30, -30) um")
        if not on_fixture_stackup(run):
            raise ValueError(f"FEM run {name!r} was solved on another stackup")
        check_fem_return(run["inputs"])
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
        if not on_fixture_stackup(run):
            raise ValueError(f"klt mom run {name!r} was solved on another stackup")
    builds = {run.get("solver_fingerprint") for run in runs.values()}
    if len(builds) > 1 or None in builds:
        raise ValueError("klt mom runs have mixed or unrecorded solver builds")
