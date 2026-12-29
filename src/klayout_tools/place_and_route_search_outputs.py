"""What a density-frontier search (issue #11291) leaves on disk and reads back:
which raised trials are trial failures, what a run clears before starting, and
how the winner's artifacts and the search report are published together.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
from collections.abc import Sequence
from typing import Any

from ._openroad_io import stage_script_path
from .place_and_route_base import STAGE_ORDER, PdnCoreFitError, PlaceAndRouteError
from .place_and_route_macro_files import (
    corner_lib_dir,
    corner_lib_path,
    corner_lib_paths,
    view_paths,
)

#: Per-trial directories live under ``<stage root>/trials/<trial name>/``.
TRIALS_DIRNAME = "trials"

#: The search report, written under the stage root next to the winner.
REPORT_FILENAME = "density_search.json"

#: The last two are ``request.macro_views``' files (issue #11141). The
#: per-corner timing models (issue #11290) follow from the design's own
#: ``<hdl_toplevel>.timing_models/`` directory.
PUBLISHED_SUFFIXES = ("def", "gds", "v", "abstract.lef", "timing.lib")


def failed_stage(output_dir: str, hdl_toplevel: str) -> str:
    """The first stage whose ODB checkpoint is missing under ``output_dir``
    -- the floorplan or placement evidence for a hard-failure cutoff -- or
    ``"post_route"`` when every checkpoint exists (the failure came after)."""
    for stage in STAGE_ORDER:
        if not os.path.isfile(os.path.join(output_dir, f"{hdl_toplevel}_{stage}.odb")):
            return stage
    return "post_route"


def is_trial_failure(
    exc: PlaceAndRouteError, output_dir: str, hdl_toplevel: str
) -> bool:
    """Whether a raised trial says something about its *density*: the core was
    too small for the PDN, or the first stage was actually launched. Anything
    else (nothing ran; the engine or a file could not be opened) would fail
    every trial alike and is the request's error."""
    if isinstance(exc, PdnCoreFitError):
        return True
    if isinstance(exc.__cause__, OSError):
        return False
    return os.path.isfile(stage_script_path(output_dir, hdl_toplevel, STAGE_ORDER[0]))


def clear_previous_run(
    stage_root: str, hdl_toplevel: str, inputs: Sequence[str]
) -> None:
    """Remove an earlier run's trial directories, report and published files,
    so no checkpoint or artifact is inherited. Refuses when one of ``inputs``
    is among them."""
    trials = os.path.join(stage_root, TRIALS_DIRNAME)
    files = [
        os.path.join(stage_root, name)
        for name in (
            REPORT_FILENAME,
            *(f"{hdl_toplevel}.{suffix}" for suffix in PUBLISHED_SUFFIXES),
        )
    ]
    files += corner_lib_paths(stage_root, hdl_toplevel)
    doomed = {os.path.realpath(path) for path in files}
    prefix = os.path.realpath(trials) + os.sep
    for path in map(os.path.realpath, inputs):
        if path in doomed or path.startswith(prefix):
            raise PlaceAndRouteError(
                f"request input '{path}' is an artifact this search would "
                "overwrite; copy it elsewhere first"
            )
    try:
        for path in files:
            with contextlib.suppress(FileNotFoundError):
                os.remove(path)
        with contextlib.suppress(OSError):  # absent, or holds other files
            os.rmdir(corner_lib_dir(stage_root, hdl_toplevel))
        if os.path.islink(trials):
            os.remove(trials)
        elif os.path.isdir(trials):
            shutil.rmtree(trials)
    except OSError as exc:
        raise PlaceAndRouteError(
            f"could not clear the previous search under '{stage_root}': {exc}"
        ) from exc


def artifact_paths(
    stage_root: str, hdl_toplevel: str, trial_output_dir: str
) -> dict[str, tuple[str, str]]:
    """``key -> (source, target)`` for each artifact the winner produced: the
    suffix for a ``<hdl_toplevel>.<suffix>`` file, the path under the output
    directory for a per-corner timing model (issue #11290)."""
    paths = {}
    for suffix in PUBLISHED_SUFFIXES:
        name = f"{hdl_toplevel}.{suffix}"
        source = os.path.join(trial_output_dir, name)
        if os.path.isfile(source):
            paths[suffix] = (source, os.path.join(stage_root, name))
    for source in corner_lib_paths(trial_output_dir, hdl_toplevel):
        name = os.path.relpath(source, trial_output_dir)
        paths[name] = (source, os.path.join(stage_root, name))
    return paths


def published_macro_views(
    recorded: dict[str, Any], stage_root: str, hdl_toplevel: str
) -> dict[str, Any]:
    """The winner's ``macro_views`` block, pointing at the published copies --
    under the stage root, where ``--check`` re-hashes them."""
    moved: dict[str, Any] = {
        key: {**recorded[key], "path": path}
        for key, path in view_paths(stage_root, hdl_toplevel).items()
    }
    models = recorded.get("timing_models")
    if isinstance(models, list):
        moved["timing_models"] = [
            {
                **model,
                "lib": {
                    **model["lib"],
                    "path": corner_lib_path(stage_root, hdl_toplevel, model["corner"]),
                },
            }
            for model in models
        ]
    return {**recorded, **moved}


def publish(
    stage_root: str,
    artifacts: dict[str, tuple[str, str]],
    response: dict[str, Any],
) -> None:
    """Copy the winner's artifacts and write the finished report: all of them,
    or (on any failure) none. The report is serialized before the first copy."""
    report = os.path.join(stage_root, REPORT_FILENAME)
    text = json.dumps(response, indent=2) + "\n"
    written: list[str] = []
    try:
        os.makedirs(stage_root, exist_ok=True)
        for source, target in artifacts.values():
            os.makedirs(os.path.dirname(target), exist_ok=True)
            written.append(target)
            shutil.copy2(source, target)
        written.append(report)
        with open(report, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        for path in written:
            with contextlib.suppress(OSError):
                os.remove(path)
        raise PlaceAndRouteError(
            f"could not write utilization search report '{report}': {exc}"
        ) from exc
